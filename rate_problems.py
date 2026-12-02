#!/usr/bin/env python3
"""Rate the problems of your rounds with a sample-aware estimator.

Codeforces' published rating is a statistical estimate from who solved the
problem; with a handful of solvers it collapses (Round 961 G: published 2100,
5 solvers vs 112 on F at 2400). This builds a second opinion per problem and
labels the ones where the published number cannot be trusted.

    rate_problems.py                  # rate the rounds you took part in
    rate_problems.py --show           # table: CF vs estimated, categories
    rate_problems.py --suspects       # only the untrustworthy ones
    rate_problems.py --calibrate      # reproduction check on big samples
    rate_problems.py --rebuild        # ignore the cache and recompute

Thresholds (set by Lollo): suspect if solvers < 20 or |est - published| >= 300.
The estimate blends toward Codeforces as the sample grows (full trust at 150
solvers), and the point estimate - not the published rating - decides whether a
problem is inside your practice window.
"""
import argparse
import json
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cflib import api, problem_ratings  # noqa: E402


def my_contests(handle):
    path = os.path.join(HERE, 'out', 'users', f'{handle}.json')
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = None
    if not data:
        sys.exit(f'missing {path}: run virtual_history.py --handle {handle} first')
    rows = data.get('rows') or {}
    cids = [int(k) for k, v in rows.items() if v.get('graded') and v.get('place') is not None]
    return sorted(cids)


def _bucket_of(solvers):
    return ('150+' if solvers >= 150 else '50-149' if solvers >= 50
            else '20-49' if solvers >= 20 else '<20')


def bucket_table():
    """{bucket: (n, mae, within100)} of fit vs published on his own cached rounds -
    the honest error bar for a fit (`sd` collapses to 0 once the sample is large:
    one solver more or less moves nothing, which is not the same as being right)."""
    data = problem_ratings._load()
    buckets = {}
    for rec in (data.get('contests') or {}).values():
        for p in rec.get('problems') or []:
            s, pub, fit = p.get('solvers'), p.get('published'), p.get('fit')
            if fit is None or pub is None:
                continue
            buckets.setdefault(_bucket_of(s), []).append(abs(fit - pub))
    out = {}
    for b, v in buckets.items():
        out[b] = (len(v), sum(v) / len(v),
                  100.0 * sum(1 for x in v if x <= 100) / len(v))
    return out


def bucket_accuracy(solvers):
    return bucket_table().get(_bucket_of(solvers))


def parse_key(raw):
    """'2283E', '2283/E', '2283 E' or a contest URL -> (2283, 'E')."""
    s = raw.strip()
    m = re.search(r'/contest/(\d+)/problem/([A-Za-z]\d*)', s)
    if m:
        return int(m.group(1)), m.group(2).upper()
    m = re.match(r'^(\d+)\s*[/\s]?\s*([A-Za-z]\d*)$', s)
    if m:
        return int(m.group(1)), m.group(2).upper()
    sys.exit(f'cannot parse {raw!r}: use 2276G, 2276/G or a contest URL '
             f'(.../contest/2276/problem/G)')


def explain(raw):
    """Full derivation of one problem's estimate.

    This is the "I want a number for THIS problem" mode. It matters most exactly
    when Codeforces has no rating yet: the published value appears days-to-weeks
    after a round (it is derived from who solved the problem), so an unpublished
    problem is predicted from the pure fit, with no blend toward a number that
    does not exist. Accepts 2283E, 2283/E, "2283 E" or a problem URL."""
    cid, idx = parse_key(raw)
    standings = api.contest_standings(cid)
    changes = api.rating_changes(cid)
    if not standings:
        sys.exit(f'standings unavailable for contest {cid} (Codeforces degraded?)')
    if not changes:
        sys.exit(f'contest {cid} has no rating changes yet, and the fit needs the '
                 f'rated field (who is rated is exactly what it weighs). Re-run '
                 f'after the round\'s rating update is published - virtual_history.py '
                 f'retries that automatically for a week.')
    field = [e['oldRating'] for e in changes if e.get('oldRating')]
    names = {e['handle']: e['oldRating'] for e in changes}
    pi = next((i for i, p in enumerate(standings['problems'])
               if p.get('index') == idx), None)
    if pi is None:
        sys.exit(f'contest {cid} has no problem {idx}')
    prob = standings['problems'][pi]
    solvers = []
    for row in standings['rows']:
        res = (row.get('problemResults') or [])
        if pi < len(res) and res[pi].get('type') == 'FINAL' and (res[pi].get('points') or 0) > 0:
            handle = row['party']['members'][0]['handle']
            solvers.append((names.get(handle) or 0, handle))
    solvers.sort(key=lambda t: -t[0])
    published = prob.get('rating')
    S = len(solvers)
    fit = problem_ratings.fit_rating(field, S)
    # no published rating yet -> the fit IS the answer (there is nothing to blend
    # toward). Otherwise blend toward Codeforces as the sample grows.
    if published is None:
        w = 1.0
    else:
        w = max(0.0, min(1.0,
                          (problem_ratings.FULL_SAMPLE - S) / problem_ratings.FULL_SAMPLE))
    est = None if fit is None else ((fit if published is None
                                     else (1 - w) * published + w * fit))
    print(f'{cid}{idx}  {prob.get("name")}')
    print(f'  contest      : {standings["contest"]["name"]}')
    print(f'  published    : {published if published is not None else "not yet (CF publishes it after the round)"}')
    print(f'  rated field  : {len(field)} participants')
    print(f'  in-contest   : {S} solvers'
          + (f' ({100.0*S/len(field):.2f}% of field)' if field else ''))
    if solvers:
        top = ', '.join(f'{h} ({r})' for r, h in solvers[:8])
        print(f'  solved by    : {top}' + (' ...' if S > 8 else ''))
    # neighbours: the published numbers of the other problems in the same round,
    # the sanity check that catches an inversion
    nb = []
    for i, p in enumerate(standings['problems']):
        s_i = 0
        for row in standings['rows']:
            res = (row.get('problemResults') or [])
            if i < len(res) and res[i].get('type') == 'FINAL' and (res[i].get('points') or 0) > 0:
                s_i += 1
        nb.append((p.get('index'), p.get('rating'), s_i))
    if len(nb) > 1:
        print('  this round   : ' + ', '.join(
            f'{k}={v if v is not None else "?"} ({s} sol)' for k, v, s in nb))
    if fit is None:
        print('  fit          : n/a (everyone solved it, or nobody did)')
        print('  verdict      : ' + ('no published rating to fall back on - unratable'
                                    if published is None else 'keep the published rating'))
        return
    hi = problem_ratings.fit_rating(field, S + 1) or fit
    lo = problem_ratings.fit_rating(field, S - 1) or fit
    sd = abs(hi - lo) / 2.0
    reasons = []
    if S < problem_ratings.MIN_SOLVERS:
        reasons.append(f'solvers {S} < {problem_ratings.MIN_SOLVERS}')
    if published is None:
        cat = 'unpublished'
        reasons.append('Codeforces has no rating for it yet')
        reasons.append(f'pure fit, no blend (blend needs a published value); '
                       f'CF trust is full at {problem_ratings.FULL_SAMPLE:.0f} solvers')
    elif abs(est - published) >= problem_ratings.SUSPECT_DELTA:
        cat = 'suspect'
        reasons.append(f'|est - published| = {est - published:+.0f} >= '
                       f'{problem_ratings.SUSPECT_DELTA}')
    else:
        cat = 'suspect' if S < problem_ratings.MIN_SOLVERS else 'normal'
    print(f'  fit          : {fit:.0f}   (rating at which the model expects {S} solvers)')
    print(f'  blend        : w = {w:.2f} toward the fit '
          f'(full trust in Codeforces at {problem_ratings.FULL_SAMPLE:.0f} solvers)')
    print(f'  estimate     : {est:.0f} +- {sd:.0f}'
          + ('   <- prediction' if published is None else ''))
    acc = bucket_accuracy(S)
    if acc:
        n, mae, w100 = acc
        print(f'  accuracy     : the fit reproduces published ratings at MAE {mae:.0f} '
              f'({w100:.0f}% within 100) on the {n} problems of his rounds with '
              f'{S if S < 150 else ">=150"} solvers')
    print(f'  category     : {cat}' + (f'  ({" ; ".join(reasons)})' if reasons else ''))
    if published is None:
        print(f'  verdict      : prediction ~{est:.0f}; Codeforces publishes its own '
              f'number a few days after the round - re-run then to compare')
    else:
        print(f'  verdict      : window decisions use {est:.0f}, not {published}')


def parse_contest(raw):
    """'2283' or a contest URL -> 2283."""
    m = re.search(r'/contest/(\d+)', raw) or re.match(r'^\s*(\d+)\s*$', raw)
    if not m:
        sys.exit(f'cannot parse {raw!r}: use a contest id (2283) or its URL')
    return int(m.group(1))


def contest_table(raw):
    """Every problem of ONE contest, including the ones CF has not rated yet.

    A fresh round is exactly the case where the whole field is unpublished: the
    fit is the only information there is, so those problems are shown as
    predictions (the batch path in cflib.problem_ratings rates them the same
    way, category 'unpublished')."""
    cid = parse_contest(raw)
    standings = api.contest_standings(cid)
    changes = api.rating_changes(cid)
    if not standings:
        sys.exit(f'standings unavailable for contest {cid} (Codeforces degraded?)')
    if not changes:
        sys.exit(f'contest {cid} has no rating changes yet, and the fit needs the '
                 f'rated field. Re-run after the round\'s rating update is published.')
    field = [e['oldRating'] for e in changes if e.get('oldRating')]
    counts = problem_ratings.solvers_by_problem(standings)
    probs = standings['problems']
    pub_n = sum(1 for p in probs if p.get('rating') is not None)
    fits = [problem_ratings.fit_rating(field, counts[i] if i < len(counts) else 0)
            for i in range(len(probs))]
    n_pred = sum(1 for p, f in zip(probs, fits)
                 if p.get('rating') is None and f is not None)
    print(f'{cid}  {standings["contest"]["name"]}')
    print(f'  rated field : {len(field)} participants')
    print(f'  published   : {pub_n}/{len(probs)} problems have a CF rating'
          + ('  (this round\'s numbers are not out yet, so every estimate is the '
             'pure fit)' if pub_n == 0 else ''))
    if n_pred:
        print(f'  predictions : {n_pred}/{len(probs)} problems -> pure solver fit '
              f'(no CF rating yet)')
    acc = bucket_table()
    if acc:
        print('  error bar (fit vs published on his rounds, by in-contest solvers):')
        for b in ('150+', '50-149', '20-49', '<20'):
            if b in acc:
                n, mae, w100 = acc[b]
                print(f'    {b:<7} n={n:>3}  MAE {mae:>4.0f}  within100 {w100:>3.0f}%')
    print()
    print(f'{"prob":<6}{"CF":>6}{"fit":>6}{"est":>6}{"+-":>5}{"solvers":>9}{"share":>8}'
          f'{"w":>6}  category')
    for i, p in enumerate(probs):
        S = counts[i] if i < len(counts) else 0
        published = p.get('rating')
        fit = fits[i]
        if fit is None:
            est = float(published) if published is not None else None
            sd = None
            w = None
            cat = 'n/a (no information)' if published is None else 'normal'
        elif published is None:
            est, sd, w, cat = fit, None, 1.0, 'unpublished'
            hi = problem_ratings.fit_rating(field, S + 1) or fit
            lo = problem_ratings.fit_rating(field, S - 1) or fit
            sd = abs(hi - lo) / 2.0
        else:
            w = max(0.0, min(1.0, (problem_ratings.FULL_SAMPLE - S)
                           / problem_ratings.FULL_SAMPLE))
            est = (1 - w) * published + w * fit
            hi = problem_ratings.fit_rating(field, S + 1) or fit
            lo = problem_ratings.fit_rating(field, S - 1) or fit
            sd = abs(hi - lo) / 2.0
            cat = ('suspect' if (S < problem_ratings.MIN_SOLVERS
                                 or abs(est - published) >= problem_ratings.SUSPECT_DELTA)
                   else 'normal')
        share = f'{100.0 * S / len(field):.1f}%' if field else '-'
        print(f'{p.get("index", "?"):<6}'
              f'{(f"{published}" if published is not None else "-"):>6}'
              f'{(f"{fit:.0f}" if fit is not None else "-"):>6}'
              f'{(f"{est:.0f}" if est is not None else "-"):>6}'
              f'{(f"{sd:.0f}" if sd is not None else "-"):>5}'
              f'{S:>9}{share:>8}'
              f'{(f"{w:.2f}" if w is not None else "-"):>6}  {cat}')
    got = [(p.get('index'), f) for p, f in zip(probs, fits) if f is not None]
    if len(got) >= 2:
        print()
        print('  spread: ' + ', '.join(f'{k}={v:.0f}' for k, v in got))
        inv = [(a, b) for (a, ra), (b, rb) in zip(got, got[1:]) if rb < ra - 100]
        if inv:
            print('  inversions (a later problem fits well BELOW an earlier one): '
                  + ', '.join(f'{a}>{b}' for a, b in inv))
    if pub_n == 0:
        print()
        print('  every number above is the pure fit: Codeforces has not published its own')
        print('  ratings for this round yet. Re-run --contest later to compare column CF.')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--contests', default='his', help='"his" or a comma list of ids')
    ap.add_argument('--show', action='store_true')
    ap.add_argument('--suspects', action='store_true')
    ap.add_argument('--calibrate', action='store_true')
    ap.add_argument('--rebuild', action='store_true')
    ap.add_argument('--why', '--problem', '--predict', dest='why', metavar='PROBLEM',
                    default=None,
                    help='estimate ONE problem: 2276G, 2276/G or a problem URL '
                         '(works for problems Codeforces has not rated yet)')
    ap.add_argument('--contest', metavar='ID', default=None,
                    help='estimate EVERY problem of one contest (2283 or its URL), '
                         'including problems Codeforces has not rated yet')
    args = ap.parse_args()

    if args.why:
        explain(args.why)
        return
    if args.contest:
        contest_table(args.contest)
        return

    if args.contests == 'his':
        cids = my_contests(args.handle)
    else:
        cids = [int(x) for x in args.contests.split(',') if x.strip()]
    print(f'{len(cids)} contests, {len(cids) * 7} problem slots', flush=True)
    data = problem_ratings.build(cids, refresh=args.rebuild)

    table = problem_ratings.for_contests(cids, data)
    if not table:
        sys.exit('nothing rated')

    if args.calibrate:
        buckets = {'150+': [], '50-149': [], '20-49': [], '<20': []}
        for rec in table.values():
            s, pub, est = rec['solvers'], rec['published'], rec['est']
            if rec['fit'] is None or pub is None:
                continue        # an unpublished problem has no number to reproduce
            key = '150+' if s >= 150 else ('50-149' if s >= 50 else ('20-49' if s >= 20 else '<20'))
            buckets[key].append(rec['fit'] - pub)
        print(f'\nreproduction of the published rating (fit - published):')
        for k, v in buckets.items():
            if v:
                a = sorted(abs(x) for x in v)
                print(f'  {k:<7} n={len(v):>3}  MAE {statistics.mean(a):5.0f}  '
                      f'median {statistics.median(v):+5.0f}  within100 '
                      f'{100*sum(1 for x in a if x <= 100)/len(a):4.0f}%')
        return

    suspects = [r for r in table.values() if r['category'] == 'suspect']
    n_pred = sum(1 for r in table.values() if r['category'] == 'unpublished')
    print(f'\n{len(table)} problems rated, {len(suspects)} suspect '
          f'(solvers < {problem_ratings.MIN_SOLVERS} or |est-published| >= '
          f'{problem_ratings.SUSPECT_DELTA})'
          + (f', {n_pred} predictions (no published rating yet)' if n_pred else ''))

    if args.show or args.suspects:
        items = sorted(table.items(),
                       key=lambda kv: (kv[1]['category'] != 'suspect',
                                       kv[1]['contest'], kv[1]['index']))
        if args.suspects:
            items = [kv for kv in items if kv[1]['category'] == 'suspect']
        print(f"\n{'problem':<10}{'CF':>6}{'fit':>6}{'est':>6}{'+-':>5}{'solv':>6}  category")
        for key, r in items:
            fit = '-' if r['fit'] is None else f"{r['fit']:.0f}"
            sd = '-' if r['sd'] is None else f"{r['sd']:.0f}"
            pub = '-' if r['published'] is None else f"{r['published']:>6}"
            print(f"{key:<10}{pub:>6}{fit:>6}{r['est']:>6.0f}{sd:>5}"
                  f"{r['solvers']:>6}  {r['category']}")


if __name__ == '__main__':
    main()
