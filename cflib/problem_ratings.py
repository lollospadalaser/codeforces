"""Difficulty estimates for Codeforces problems that don't trust small samples.

Codeforces publishes one number per problem, computed from who solved it. When
almost nobody does, that number collapses toward the handful of solvers and can
come out far too low: Educational Round 195 problem G is published at 2100 while
5 of 7,805 participants solved it (problem F, 2400, had 112).

The estimate here comes from the in-contest data only:

    fit R* such that  sum_i 1/(1 + 10^((R* - r_i)/400)) = S

over the rated participants `r_i` of that round and the number of in-contest
solvers S. Calibrated against published ratings on problems with a real sample:
MAE 55 when S >= 150 (91% within 100), 68 at 50-149, and only small samples
disagree - which is the point.

    blend  w = clamp((150 - S)/150, 0, 1);  est = (1-w)*published + w*fit

so a well-solved problem keeps Codeforces' number (they see more data) and a
barely-solved one is decided by the fit. `sd` is the fit's sensitivity to one
solver more or less, shown but never used as a gate.

Categories (thresholds fixed by Lollo 2026-10-23):
    suspect  S < 20 or |est - published| >= 300   -> filter on `est`, not published
    normal   everything else
Problems with zero in-contest solvers get est = None (unratable, never suggested).

A problem Codeforces has not rated yet (a fresh round: the API omits `rating`
until its rating update runs) falls back to the FIT alone: category
'unpublished', published None, est == fit. A missing published value is only a
fallback, never a replacement - every run asks for it again.

Cache: out/problem_ratings.json, per contest, refreshed after REFRESH_DAYS or on
--refresh (Codeforces does revise published ratings over time). A contest with
any 'unpublished' problem is provisional and re-derived after
UNPUBLISHED_TTL_HOURS instead, so the published numbers are picked up soon after
Codeforces publishes them.
"""
import datetime as dt
import json
import os

from . import api

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(HERE, 'out', 'problem_ratings.json')
VERSION = 1
REFRESH_DAYS = 30
UNPUBLISHED_TTL_HOURS = 12   # fit-only records stay provisional: poll for the real number
FULL_SAMPLE = 150.0     # at/above this, published wins
MIN_SOLVERS = 20        # below this, the published rating cannot be trusted
SUSPECT_DELTA = 300     # |est - published| beyond this = suspect
FLOOR, CEIL = 400.0, 4200.0


def _load():
    try:
        with open(CACHE) as fh:
            data = json.load(fh)
        if data.get('version') == VERSION:
            return data
    except (OSError, ValueError):
        pass
    return {'version': VERSION, 'contests': {}}


def _save(data):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    tmp = CACHE + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(data, fh, separators=(',', ':'))
    os.replace(tmp, CACHE)


def solvers_by_problem(standings):
    """Accepted in-contest solutions per problem (practice/virtual excluded)."""
    counts = [0] * len(standings.get('problems') or [])
    for row in standings.get('rows') or []:
        results = row.get('problemResults') or []
        for i in range(min(len(counts), len(results))):
            r = results[i]
            if r.get('type') == 'FINAL' and (r.get('points') or 0) > 0:
                counts[i] += 1
    return counts


def fit_rating(field_ratings, solvers):
    """R* with sum 1/(1+10^((R*-r)/400)) == solvers. None when unusable."""
    if not field_ratings or solvers is None or solvers <= 0:
        return None
    if solvers >= len(field_ratings):        # everyone solved it: no information
        return None
    lo, hi = FLOOR, CEIL
    for _ in range(70):
        mid = (lo + hi) / 2
        expected = sum(1.0 / (1.0 + 10 ** ((mid - r) / 400.0)) for r in field_ratings)
        if expected > solvers:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def estimate_contest(cid):
    """-> list of per-problem dicts, or None when the round has no usable data."""
    try:
        standings = api.contest_standings(cid)
        changes = api.rating_changes(cid)
    except Exception:
        return None
    if not standings or not changes:
        return None
    field = [e['oldRating'] for e in changes if e.get('oldRating')]
    if not field:
        return None
    counts = solvers_by_problem(standings)
    out = []
    for i, p in enumerate(standings.get('problems') or []):
        published = p.get('rating')
        S = counts[i] if i < len(counts) else 0
        fit = fit_rating(field, S)
        if published is None:
            # Codeforces has not published a rating yet: there is nothing to
            # blend toward, so the fit IS the answer (and stays a fallback - the
            # next build() asks for the published number again).
            if fit is None:
                continue                 # S <= 0 or everyone solved it: unratable
            hi_fit = fit_rating(field, S + 1) or fit
            lo_fit = fit_rating(field, S - 1) or fit
            out.append({'index': p.get('index'), 'published': None,
                        'fit': round(fit, 1), 'est': round(fit, 1),
                        'sd': round(abs(hi_fit - lo_fit) / 2.0, 1),
                        'solvers': S, 'category': 'unpublished'})
            continue
        if fit is None:
            est = float(published)
            sd = None
            cat = 'normal'
        else:
            w = max(0.0, min(1.0, (FULL_SAMPLE - S) / FULL_SAMPLE))
            est = (1.0 - w) * published + w * fit
            # sensitivity: one solver more or less
            hi_fit = fit_rating(field, S + 1) or fit
            lo_fit = fit_rating(field, S - 1) or fit
            sd = abs(hi_fit - lo_fit) / 2.0
            cat = 'suspect' if (S < MIN_SOLVERS or abs(est - published) >= SUSPECT_DELTA) \
                else 'normal'
        out.append({'index': p.get('index'), 'published': published,
                    'fit': None if fit is None else round(fit, 1),
                    'est': round(est, 1), 'sd': None if sd is None else round(sd, 1),
                    'solvers': S, 'category': cat})
    return out


def build(cids, refresh=False, verbose=True):
    """Ensure every contest in `cids` is rated and cached. Returns the cache dict."""
    data = _load()
    contests = data['contests']
    now = dt.datetime.now(dt.timezone.utc)
    todo = []
    for cid in cids:
        rec = contests.get(str(cid))
        if rec and not refresh:
            age = now - dt.datetime.fromisoformat(rec['built_at'])
            # a record holding a fit-only problem is PROVISIONAL: Codeforces
            # publishes the real number later, so it is re-derived on the short
            # TTL instead of the normal freshness window.
            if any(p.get('category') == 'unpublished'
                   for p in rec.get('problems') or []):
                stale = age >= dt.timedelta(hours=UNPUBLISHED_TTL_HOURS)
            else:
                stale = age >= dt.timedelta(days=REFRESH_DAYS)
            if not stale:
                continue
        todo.append(cid)
    for n, cid in enumerate(todo, 1):
        problems = estimate_contest(cid)
        if problems is None:
            contests[str(cid)] = {'built_at': now.isoformat(timespec='seconds'),
                                  'problems': [], 'note': 'no rating data'}
        else:
            contests[str(cid)] = {'built_at': now.isoformat(timespec='seconds'),
                                  'problems': problems}
        if verbose and (n % 10 == 0 or n == len(todo)):
            print(f'  rated {n}/{len(todo)} contests', flush=True)
        if n % 5 == 0:
            _save(data)
    _save(data)
    return data


def for_contests(cids, data=None):
    """problem key '2276G' -> record, for the given contests."""
    data = data or _load()
    out = {}
    for cid in cids:
        rec = data['contests'].get(str(cid))
        if not rec:
            continue
        for p in rec.get('problems') or []:
            out[f'{cid}{p["index"]}'] = dict(p, contest=int(cid))
    return out
