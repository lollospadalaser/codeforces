"""Rated-range detection per contest ("this round is rated for ...").

Codeforces does not expose the range through the API, so it is derived from the
round's own rating changes: rated ratings pile up against the limit and stop (a
few sit above it because the range is checked at registration, hence the ~+40
drift).

That derivation needs a real sample. It used to run on whatever
`contest.ratingChanges` returned, so when Codeforces was degraded (5 rows for
Codeforces Round 961, a Div. 2) it invented "0..1400" - a Div. 4 range - and
declared the round unrated. Two guards now:

  * fewer than MIN_SAMPLE rating changes => the payload is not trustworthy, so
    the band comes from the contest NAME instead (source='name');
  * a name that cannot be parsed => (None, None) = UNKNOWN. Callers must treat
    unknown as "no information", never as "unrated".

Observed limits (2026 era): Div. 4 0..1400, Div. 3 0..1600, Div. 2 of a split
round 0..1900, standalone Div. 2 0..2100, Div. 1 1900..inf, Div. 1+2 and
Educational 0..inf.

Cached in cache/band_<cid>.json; OVERRIDES wins over everything.
"""
import json
import os
import re
import time

from . import api

STANDARD = [1400, 1600, 1900, 2100]  # the limits CF uses
DRIFT = 40        # ratings may sit this much above the limit (registration snapshot)
TAIL = 30         # use the 30th-highest rated rating (robust to drift outliers)
MIN_SAMPLE = 100  # below this the rating-changes payload is not believable
# A band derived from the NAME (or an unparseable name = UNKNOWN) is a fallback
# for missing data, not a conclusion: a pending rating update produces one, and
# the empirical derivation must take over as soon as the field exists.
PROVISIONAL_TTL = 1800

OVERRIDES = {}    # contestId -> [lo, hi] manual exceptions; hi None = no cap


def _cache_path(cid):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, 'cache', f'band_{cid}.json')


def band_from_name(cid):
    """(lo, hi, source) inferred from the round name; UNKNOWN when unparseable."""
    try:
        contests = api.contest_list() or []
    except Exception:
        return None, None, 'unknown'
    me = next((c for c in contests if c['id'] == cid), None)
    if me is None:
        return None, None, 'unknown'
    name = me.get('name') or ''
    if 'Div. 1 + Div. 2' in name or 'Educational' in name:
        return 0, None, 'name'
    divs = re.findall(r'Div\.\s*(\d)', name)
    if len(divs) >= 2:
        return 0, None, 'name'
    if not divs:
        return None, None, 'unknown'
    d = divs[0]
    if d == '1':
        return 1900, None, 'name'
    if d == '4':
        return 0, 1400, 'name'
    if d == '3':
        return 0, 1600, 'name'
    # Div. 2: 0..1900 when a real Div. 1 leg starts at the same moment, else 0..2100
    start = me.get('startTimeSeconds')
    sibling = any(c.get('startTimeSeconds') == start and c['id'] != cid
                  and re.search(r'Div\.\s*1\b', c.get('name') or '')
                  and 'Div. 1 +' not in (c.get('name') or '')
                  for c in contests)
    return 0, (1900 if sibling else 2100), 'name'


def band_info(cid, refresh=False):
    """{'lo','hi','source','n'}; source is empirical | name | unknown | override."""
    if cid in OVERRIDES:
        lo, hi = OVERRIDES[cid]
        return {'lo': lo, 'hi': hi, 'source': 'override', 'n': None}
    p = _cache_path(cid)
    if not refresh and os.path.exists(p):
        try:
            d = json.load(open(p))
            if d.get('source') in ('empirical', 'name', 'unknown', 'override'):
                provisional = d.get('source') in ('name', 'unknown')
                if not (provisional
                        and time.time() - os.path.getmtime(p) > PROVISIONAL_TTL):
                    return {'lo': d['lo'], 'hi': d['hi'], 'source': d['source'],
                            'n': d.get('n')}
        except Exception:
            pass

    try:
        rc = api.rating_changes(cid)
    except Exception:
        rc = []
    olds = sorted((e['oldRating'] for e in rc), reverse=True)
    if len(olds) < MIN_SAMPLE:
        lo, hi, source = band_from_name(cid)
        info = {'lo': lo, 'hi': hi, 'source': source, 'n': len(olds)}
        _save(p, cid, info, top=None, mn=None)
        return info

    n = len(olds)
    top = olds[min(TAIL - 1, n - 1)]
    hi = None
    for t in STANDARD:
        if top - DRIFT <= t:
            hi = t
            break
    if hi is None:
        # above all standard limits: truly unbounded (combined rounds reach
        # ~3500) or a suspicious 2100+ tail; treat near-2400 as capped
        hi = None if top >= 2400 else 2100
    lo = 1900 if (min(olds) + DRIFT >= 1900) else 0
    info = {'lo': lo, 'hi': hi, 'source': 'empirical', 'n': n}
    _save(p, cid, info, top=top, mn=min(olds))
    return info


def _save(path, cid, info, top, mn):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w') as fh:
            json.dump({'contestId': cid, 'lo': info['lo'], 'hi': info['hi'],
                       'source': info['source'], 'n': info['n'],
                       'top': top, 'min': mn}, fh)
        os.replace(tmp, path)
    except Exception:
        pass


def rated_band(cid, refresh=False):
    """(lo, hi): rated for lo <= rating < hi (hi None = no cap).

    (None, None) means UNKNOWN - unusable data and an unparseable name. Callers
    must not read that as "unrated".
    """
    info = band_info(cid, refresh=refresh)
    return info['lo'], info['hi']


def rated_for(cid, rating, refresh=False):
    """(ok, band); ok is None when the band is unknown."""
    lo, hi = rated_band(cid, refresh=refresh)
    if lo is None:
        return None, (lo, hi)
    if rating is None:
        return True, (lo, hi)
    return (rating >= lo) and (hi is None or rating < hi), (lo, hi)


def fmt_band(band):
    lo, hi = band
    if lo is None:
        return 'unknown (Codeforces data unavailable)'
    return f'{lo if lo is not None else 0}..{"inf" if hi is None else hi}'
