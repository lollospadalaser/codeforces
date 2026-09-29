"""Per-user result state kept in <outdir>/users/<handle>.json.

Each computed contest keeps everything needed to redraw the outputs without
recomputing: the virtual result, would-be place, calibrated performance,
simulation internals (inc1/inc2/offset) and a lookup table of needRating(r)
for integer ratings r (the whole chain step `delta(r) = trunc((need(r)-r)/2)
+ inc1 + inc2 + offset` becomes O(1), so re-runs only need to compute NEW
contests and then rebuild the plots).
"""
import json
import os

from . import api, engine, rating, scores

STATE_VERSION = 2
LUT_MAX = 8000


def fmt_dt(ts):
    import datetime
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo('Europe/Zurich')
    except Exception:
        tz = None
    return datetime.datetime.fromtimestamp(ts, tz=tz).strftime('%Y-%m-%d %H:%M')


def state_path(outdir, handle):
    return os.path.join(outdir, 'users', handle + '.json')


def load_state(path):
    try:
        with open(path) as fh:
            st = json.load(fh)
        if st.get('version') == STATE_VERSION and isinstance(st.get('rows'), dict):
            return st
    except Exception:
        pass
    return {'version': STATE_VERSION, 'handle': None, 'rows': {}}


def save_state(path, st):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(st, fh, separators=(',', ':'))
    os.replace(tmp, path)


def compute_record(cid, handle, field_add=0.0, do_calibrate=True, max_cal=120):
    """Full computation for one contest -> record dict (JSON-friendly)."""
    meta = api.contest_meta(cid) or {}
    rc = api.rating_changes(cid)
    standings = api.contest_standings(cid)
    result = scores.virtual_result(cid, handle, standings)
    rec = {
        'contestId': cid,
        'name': meta.get('name', f'contest {cid}'),
        'type': meta.get('type'),
        'graded': rc is not None,
    }
    if result is None:
        rec['note'] = 'no virtual submissions found'
        return rec
    rec.update({
        'style': result['style'],
        'solved': len(result['solved']),
        'solved_list': result['solved'],
        'penalty': result.get('penalty'),
        'score': result.get('score'),
        'score_details': result.get('score_details'),
        'virtual_start_ts': result.get('virtual_start_ts'),
        'n_virtual_submissions': result.get('n_virtual_submissions'),
    })
    if rc is None or standings is None:
        return rec
    place, pm, cov = scores.estimate_place(cid, result, rc, standings)
    rec['place'] = place
    rec['place_method'] = pm
    rec['coverage'] = round(cov, 4)
    if place is None:
        return rec
    sim = engine.Sim(rc, place, 1500.0, field_add=field_add)
    cal = None
    offset = 0.0
    if do_calibrate:
        cal = engine.calibrate_for(sim, rc, standings, result, max_cal=max_cal)
        if cal:
            offset = cal['median']
    rec.update({
        'performance': sim.zero_move(offset),
        'performance_raw': sim.zero_move(0.0),
        'performance_need': sim.need(1500.0),
        'inc1': sim.info['inc1'],
        'inc2': sim.info['inc2'],
        'offset': offset,
    })
    if cal:
        rec['cal_median'] = cal['median']
        rec['cal_n'] = cal['n']
        rec['cal_p10'] = cal['p10']
        rec['cal_p90'] = cal['p90']
    rec['need_lut'] = [sim.need(r) for r in range(0, LUT_MAX + 1)]
    return rec


def delta_from_record(rec, r):
    """The simulated rating change for this contest if the user's internal
    rating going in were r (exactly mirrors engine.Sim.delta_at)."""
    lut = rec.get('need_lut')
    if not lut or rec.get('inc1') is None:
        return None
    ri = int(round(r))
    need = lut[max(1, min(LUT_MAX, ri))]
    return (rating.trunc_div(need - ri, 2) + rec['inc1'] + rec['inc2']
            + int(round(rec.get('offset') or 0.0)))


def chain(rows, start=None):
    """Simulated rating career over the given records in date order: each
    contest's change is computed at the running rating (via delta_from_record).
    Returns (start, chain_rows); chain_rows have delta_sim/rating_before/
    rating_after set. start defaults to the first contest's performance.
    Contests without a place or rating data are skipped."""
    chain_rows = sorted(
        (r for r in rows if r.get('need_lut') and r.get('performance') is not None),
        key=lambda r: r.get('date_ts', r.get('virtual_start_ts') or 0))
    if not chain_rows:
        return None, []
    st = (float(start) if start is not None
          else max(0.0, chain_rows[0]['performance']))
    cursor = st
    for r in chain_rows:
        r['delta_sim'] = delta_from_record(r, cursor)
        r['rating_before'] = cursor
        cursor += r['delta_sim']
        r['rating_after'] = cursor
    return st, chain_rows


def account_internal(handle, override=None, refresh=False):
    """The account's internal rating (the one the official calculation uses),
    with the 2020 new-account promotion scheme undone. Returns
    (internal, display, rated_contests, source_note). Accounts that never
    went rated have no displayed rating; internally they start at 1400."""
    ttl = 0 if refresh else 900
    info = api.user_info(handle, ttl=ttl)
    hist = api.user_rating(handle, ttl=ttl)
    k = len(hist)
    display = info.get('rating')  # absent for unrated accounts
    if override is not None:
        return float(override), (0 if display is None else display), k, 'override'
    if display is None:
        return (1400.0, 0, k,
                'auto (unrated account: internal start 1400, all promotions pending)')
    if k < 6:
        return (float(rating.internal_from_display(display, k)), display, k,
                'auto (display + pending promotion)')
    return (float(display), display, k,
            'auto (display = internal, 6+ rated contests)')
