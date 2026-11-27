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
import time

from . import api, bands, engine, eras, internals, rating, scores

STATE_VERSION = 3
LUT_MAX = 8000
# rating changes vs standings rows for the RATED field: measured 0.97-1.92 on 21
# rounds (older rounds 1.0, modern rounds 1.35-1.92 because standings come back
# as a renumbered subset). Far below that the payload is partial, not the field.
MIN_FIELD_RATIO = 0.6


def _field_usable(rc, standings):
    """Is this contest's rating field real and complete?

    A finished round has hundreds+ rating changes and a standings list of
    comparable size. A rating update that is still running answers FAILED/empty;
    an outage serves stubs (5 rows once made a 15k-person round report a
    performance of 776 where the truth was 1680). Both must be refetched instead
    of being turned into a number."""
    if rc is None or len(rc) < api.MIN_PLAUSIBLE:
        return False
    rows = len((standings or {}).get('rows') or [])
    if rows >= 300 and len(rc) < MIN_FIELD_RATIO * rows:
        return False
    return True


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
        if st.get('version') in (2, 3) and isinstance(st.get('rows'), dict):
            st['version'] = STATE_VERSION  # v2 rows are forward-compatible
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


def field_quality(sim, rc, era):
    """Mean |official - model| delta over ESTABLISHED participants (oldRating
    >= 1400: their displayed rating IS the internal one, so this is exact
    ground truth and needs no k-table). Lower is a better field for this round.

    Measured on 14 contests with complete k-tables, the exact-internals field
    wins on 9 and loses badly on the 2020-2022 rounds (1397: 122.6 vs 24.4),
    so the field is chosen per contest by this number instead of by date."""
    by_h = {r['handle']: r for r in sim.rows}
    errs = []
    for e in rc:
        if e['oldRating'] < 1400:
            continue
        r = by_h.get(e['handle'])
        if r is None:
            continue
        need = rating.need_for(sim.ctx, r['internal'], r['rank'], era['self_excluded'])
        d_model = rating.trunc_div(int(round(need)) - int(round(r['internal'])),
                                   era['divisor']) + sim.inc_total
        errs.append(abs((e['newRating'] - e['oldRating']) - d_model))
    return (sum(errs) / len(errs)) if errs else None


def compute_record(cid, handle, field_add=0.0, do_calibrate=True, max_cal=120,
                   overrides=None):
    """Full computation for one contest -> record dict (JSON-friendly)."""
    meta = api.contest_meta(cid) or {}
    try:
        rc = api.rating_changes(cid)
        standings = api.contest_standings(cid)
    except Exception as exc:      # no cached copy and the API is unreachable
        return {'contestId': cid, 'name': meta.get('name', f'contest {cid}'),
                'type': meta.get('type'), 'graded': False, 'api_error': True,
                'computed_at': time.time(),
                'note': f'rating data unavailable: {type(exc).__name__}'}
    # A real Codeforces round always has hundreds/thousands of rating changes and
    # a field of comparable size. Anything less is either a rating update that is
    # STILL RUNNING (do a virtual minutes after a round ends and this is exactly
    # what Codeforces answers) or a degraded payload. One forced refetch, then
    # give up explicitly: never a cached verdict, never a number from that field.
    if not _field_usable(rc, standings) and int(cid) < 100000:   # not a gym
        rc = api.rating_changes(cid, refresh=True)
        standings = api.contest_standings(cid, refresh=True) or standings
    if rc is not None and not _field_usable(rc, standings):
        rows_n = len((standings or {}).get('rows') or [])
        return {'contestId': cid, 'name': meta.get('name', f'contest {cid}'),
                'type': meta.get('type'), 'graded': False, 'api_degraded': True,
                'computed_at': time.time(),
                'note': f'no usable rating field: {len(rc)} rating changes for '
                        f'{rows_n} standings rows - rating update still pending, '
                        f'round unrated, or Codeforces data degraded'}
    result = scores.virtual_result(cid, handle, standings)
    rec = {
        'contestId': cid,
        'name': meta.get('name', f'contest {cid}'),
        'type': meta.get('type'),
        # the round's own date: '--max-age' measures the run against it
        'contest_start_ts': meta.get('startTimeSeconds'),
        'graded': rc is not None,
        'computed_at': time.time(),
    }
    if result is None:
        rec['note'] = 'no virtual submissions found'
        return rec
    if result.get('pending'):
        # His own submissions are still being judged. Scoring them now would be a
        # half-result (the 1660 case: 3 of 7 ACs), so the round stays OUT of the
        # chain with an explicit reason and is recomputed by retry_pending.
        rec.update({
            'graded': False,
            'provisional': True,
            'n_virtual_submissions': result.get('n_virtual_submissions'),
            'note': f"{result['pending']} of {result.get('n_virtual_submissions')} virtual "
                    f"submission(s) still being judged by Codeforces - rerun later",
        })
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
        rec['note'] = ('rating data unavailable for this contest (rating update '
                       'pending, round unrated, or the API refused)')
        return rec
    place, pm, cov = scores.estimate_place(cid, result, rc, standings)
    rec['place'] = place
    rec['place_method'] = pm
    rec['coverage'] = round(cov, 4)
    if place is None:
        return rec
    era = eras.era_for(cid, meta.get('startTimeSeconds'))
    rec['era'] = {k: era[k] for k in ('name', 'divisor', 'self_excluded', 'style',
                                      'supported', 'note')}
    sim = engine.Sim(rc, place, 1500.0, field_add=field_add, overrides=overrides,
                     era=era)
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

    # exact pass: with a complete k-table the field is rebuilt with true
    # internal ratings (2020 scheme undone); the approximation is kept under
    # rec['fast'] so both calculations can be displayed side by side. Skipped
    # when the caller supplied explicit `overrides` (deep-field mode already
    # hands us an exact field).
    t = internals.load_ktable(cid)
    if overrides is None and rc and t.get('update_ts') is not None:
        if internals.ktable_complete(rc, t):
            rows, unresolved = internals.exact_rows(rc, t, field_add)
            ex_sim = engine.Sim(rc, place, 1500.0, field_add=field_add, rows=rows,
                                era=era)
            samples = internals.validation_samples(rc, t, field_add)
            val = ex_sim.calibrate(samples) if samples else None
            # The exact field still carries the modern-era residual (the hidden
            # adjustment layer: measured -5..-29 pts on 2022+ rounds), so the
            # same-score calibration must be applied here too. Measured delta
            # MAE with exact internals: 11.8 pts without it, 2.3 with it.
            cal_ex = (engine.calibrate_for(ex_sim, rc, standings, result, max_cal=max_cal)
                      if do_calibrate else None)
            offset_ex = cal_ex['median'] if cal_ex else 0.0
            rec['fast'] = {
                'performance': rec['performance'],
                'performance_raw': rec['performance_raw'],
                'inc1': rec['inc1'], 'inc2': rec['inc2'], 'offset': offset,
                'need_lut': rec['need_lut'],
                'cal_median': rec.get('cal_median'), 'cal_n': rec.get('cal_n'),
                'cal_p10': rec.get('cal_p10'), 'cal_p90': rec.get('cal_p90'),
                'mode': 'fast',
            }
            rec['performance'] = ex_sim.zero_move(offset_ex)
            rec['performance_raw'] = ex_sim.zero_move(0.0)
            rec['performance_need'] = ex_sim.need(1500.0)
            rec['inc1'] = ex_sim.info['inc1']
            rec['inc2'] = ex_sim.info['inc2']
            rec['offset'] = offset_ex
            for key in ('cal_median', 'cal_n', 'cal_p10', 'cal_p90'):
                rec.pop(key, None)
            if cal_ex:
                rec['cal_median'] = cal_ex['median']
                rec['cal_n'] = cal_ex['n']
                rec['cal_p10'] = cal_ex['p10']
                rec['cal_p90'] = cal_ex['p90']
            rec['need_lut'] = [ex_sim.need(r) for r in range(0, LUT_MAX + 1)]
            # Which field does this round actually reward? Keep the loser under
            # rec['other'] and make the better one canonical.
            q_fast = field_quality(sim, rc, era)
            q_exact = field_quality(ex_sim, rc, era)
            use_fast = (q_fast is not None and q_exact is not None and q_fast < q_exact)
            rec['field'] = {'chosen': 'fast' if use_fast else 'exact',
                            'mae_fast': q_fast, 'mae_exact': q_exact}
            if use_fast:
                other = {kk: rec.get(kk) for kk in
                         ('performance', 'performance_raw', 'performance_need',
                          'inc1', 'inc2', 'offset', 'need_lut', 'cal_median',
                          'cal_n', 'cal_p10', 'cal_p90')}
                other['mode'] = 'exact'
                for kk in ('performance', 'performance_raw', 'performance_need',
                           'offset', 'need_lut', 'cal_median', 'cal_n',
                           'cal_p10', 'cal_p90'):
                    rec[kk] = rec['fast'].get(kk)
                rec['inc1'], rec['inc2'] = rec['fast']['inc1'], rec['fast']['inc2']
                rec['fast'] = dict(other)
                rec['fast']['mode'] = 'exact'
            vstats = None
            if val and val.get('values'):
                vals = val['values']
                vstats = {
                    'n': val['n'],
                    'exact_pct': round(100.0 * sum(1 for v in vals if v == 0) / len(vals), 2),
                    'within1_pct': round(100.0 * sum(1 for v in vals if abs(v) <= 1) / len(vals), 2),
                    'median': val['median'],
                }
            rec['exact'] = {'state': 'complete', 'unresolved': unresolved,
                            'n_participants': len(rc), 'validation': vstats,
                            'fetched_at': time.time()}
        else:
            resolved = sum(1 for e in rc if internals.resolve_k(e, t) is not None)
            rec['exact'] = {'state': 'partial', 'resolved': resolved,
                            'n_participants': len(rc)}
    return rec


def delta_from_record(rec, r, source=None):
    """The simulated rating change for this contest if the user's internal
    rating going in were r (exactly mirrors engine.Sim.delta_at).
    source=None -> canonical fields (exact when available); 'fast' -> the
    approximation kept under rec['fast']."""
    base = rec if source is None else (rec.get(source) or {})
    lut = base.get('need_lut')
    if not lut or base.get('inc1') is None:
        return None
    ri = int(round(r))
    need = lut[max(1, min(LUT_MAX, ri))]
    divisor = (base.get('era') or {}).get('divisor') or (rec.get('era') or {}).get('divisor') or 2
    return (rating.trunc_div(need - ri, divisor) + base['inc1'] + base['inc2']
            + int(round(base.get('offset') or 0.0)))


def chain(rows, start=None, source=None):
    """Simulated rating career over the given records in date order: each
    contest's change is computed at the running rating (via delta_from_record).
    Contests the running rating is OUTSIDE the round's rated range contribute
    no change at all (`rated` False, delta_sim 0; the would-be change is kept
    as delta_would) - exactly like Codeforces, which leaves out-of-range
    participants unrated. Returns (start, chain_rows); chain_rows have
    delta_sim/rating_before/rating_after set. start defaults to the first
    contest's performance. Contests without a place or rating data are
    skipped."""
    chain_rows = sorted(
        (r for r in rows if r.get('need_lut') and r.get('performance') is not None),
        key=lambda r: r.get('date_ts', r.get('virtual_start_ts') or 0))
    if not chain_rows:
        return None, []
    st = (float(start) if start is not None
          else max(0.0, chain_rows[0]['performance']))
    cursor = st
    for r in chain_rows:
        d = delta_from_record(r, cursor, source=source)
        lo, hi = bands.rated_band(r['contestId']) if r.get('contestId') else (0, None)
        r['band'] = [lo, hi]
        if lo is None:
            # unknown range (degraded API, unparseable name): keep the contest
            # rated rather than silently deleting it from the career
            r['rated'] = True
            r['band_unknown'] = True
        else:
            r['rated'] = (lo <= cursor) and (hi is None or cursor < hi)
        r['delta_sim'] = d if r['rated'] else 0
        r['delta_would'] = None if r['rated'] else d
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
