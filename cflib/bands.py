"""Rated-range detection per contest ("this round is rated for ...").

Codeforces rates each round only within a rating range, which is NOT exposed
through the API. It is derived here empirically from the round's own rating
changes: the ratings of the rated participants pile up against the limit and
stop (a handful sit above it, because the range is checked at registration
time, before their latest gains - the observed "drift" is up to ~+40).

Observed limits (2026 era, validated against Div. 1/2/3/4 and combined
rounds): Div. 4 -> 0..1400, Div. 3 -> 0..1600, Div. 2 of a split round ->
0..1900 (the Div. 1 leg takes 1900+), standalone Div. 2 -> 0..2100, Div. 1 ->
1900..inf, Div. 1 + Div. 2 combined -> everyone. The empirical derivation
reproduces all of these automatically, so no name parsing is needed.

The result is cached in cache/band_<cid>.json; exceptional rounds can be
listed in OVERRIDES.
"""
import json
import os

from . import api

STANDARD = [1400, 1600, 1900, 2100]  # the limits CF uses
DRIFT = 40        # ratings may sit this much above the limit (registration snapshot)
TAIL = 30         # use the 30th-highest rated rating (robust to drift outliers)

OVERRIDES = {}    # contestId -> [lo, hi] manual exceptions; hi None = no cap


def _cache_path(cid):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, 'cache', f'band_{cid}.json')


def rated_band(cid, refresh=False):
    """(lo, hi): the round is rated for lo <= rating < hi (hi None = no cap).
    (0, None) means rated for everyone. Cached under cache/band_<cid>.json."""
    if cid in OVERRIDES:
        lo, hi = OVERRIDES[cid]
        return lo, hi
    p = _cache_path(cid)
    if not refresh and os.path.exists(p):
        try:
            with open(p) as fh:
                d = json.load(fh)
            return d['lo'], d['hi']
        except Exception:
            pass
    try:
        rc = api.rating_changes(cid)
    except Exception:      # offline: the rated range is cosmetic, don't break the chain
        return 0, None
    olds = sorted((e['oldRating'] for e in rc), reverse=True) if rc else []
    if not olds:
        return 0, None
    n = len(olds)
    top = olds[min(TAIL - 1, n - 1)]
    hi = None
    for t in STANDARD:
        if top - DRIFT <= t:
            hi = t
            break
    if hi is None:
        # above all standard limits: either truly unbounded (combined rounds
        # reach ~3500+) or a suspicious 2100+ tail; treat near-2400 as capped
        hi = None if top >= 2400 else 2100
    lo = 1900 if (min(olds) + DRIFT >= 1900) else 0
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w') as fh:
            json.dump({'contestId': cid, 'lo': lo, 'hi': hi, 'top': top,
                       'min': min(olds), 'n': n}, fh)
        os.replace(tmp, p)
    except Exception:
        pass
    return lo, hi


def rated_for(cid, rating, refresh=False):
    """(bool, band) — would this rating be rated in the round."""
    lo, hi = rated_band(cid, refresh=refresh)
    if rating is None:
        return True, (lo, hi)
    ok = (rating >= lo) and (hi is None or rating < hi)
    return ok, (lo, hi)


def fmt_band(band):
    lo, hi = band
    return f'{lo if lo is not None else 0}..{"inf" if hi is None else hi}'
