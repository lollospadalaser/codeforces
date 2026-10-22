"""Ground-truth sampling for calibrating the formula simulation.

`gather_same_score` collects real participants who scored ~the same as the
user in the same contest, with promotion-corrected truth deltas: since
June 2020 the *displayed* rating of accounts with fewer than 6 rated contests
lags behind the *internal* rating used by the calculation (promotions
500/350/250/150/100/50 are paid out over the first rounds), so for sub-1400
displayed accounts their rating history is fetched (cached) to recover the
internal rating and the promotion shift of that round.

`rating.calibrate_offset` then measures the residual bias of the simulation
against these people - a few points in practice - and the result is applied
as a small calibration offset to the predicted delta/performance.
"""
from . import api, internals
from .rating import PENDING, PROMO, internal_from_display


def _mine_key(result):
    if result['style'] == 'ICPC':
        return (float(len(result['solved'])), float(result['penalty']))
    return (float(result['score']), 0.0)


def _rated_before(handle, update_ts):
    try:
        hist = api.user_rating_cached(handle, require_fresh_after=update_ts)
    except Exception:
        return None
    if hist is None:
        return None
    return sum(1 for e in hist if e['ratingUpdateTimeSeconds'] < update_ts)


def gather_same_score(result, rc_entries, standings_result, handle='lollospadalaser',
                      pen_windows=(15, 30, 60, 120), score_windows=(1, 5, 20, 50),
                      max_n=120, update_ts=None):
    """Collect real participants who scored ~the same, with promotion-corrected
    truth deltas: [{'internal','rank','d_true','k','handle'}] for calibration,
    plus the window that was used."""
    rows = (standings_result or {}).get('rows') or []
    known = {}
    for row in rows:
        for m in (row['party'].get('members') or []):
            known[m['handle']] = (row.get('points'), row.get('penalty'))
    by_h = {e['handle']: e for e in rc_entries}
    # the contest's k-table already holds every participant's rating-contest
    # count, so peer internals can be recovered offline: no per-handle
    # user.rating pull during calibration (that cache is 0.8 GB of files).
    table = None
    if rc_entries:
        t = internals.load_ktable(rc_entries[0]['contestId'])
        if t.get('update_ts') is not None:
            table = t
    mine = _mine_key(result)
    if update_ts is None and rc_entries:
        update_ts = rc_entries[0].get('ratingUpdateTimeSeconds')

    def windows():
        if result['style'] == 'ICPC':
            return [('penalty', w) for w in pen_windows]
        return [('score', w) for w in score_windows]

    chosen = None
    fallback = None
    for kind, w in windows():
        cands_all, cands_est = [], []
        for h, entry in by_h.items():
            if h == handle or h not in known:
                continue
            pts, pen = known[h]
            if pts is None:
                continue
            if result['style'] == 'ICPC':
                if float(pts) != mine[0] or abs(float(pen) - mine[1]) > w:
                    continue
                closeness = abs(float(pen) - mine[1])
            else:
                if abs(float(pts) - mine[0]) > w:
                    continue
                closeness = abs(float(pts) - mine[0])
            d_pub = entry['newRating'] - entry['oldRating']
            cands_all.append((closeness, h, entry, d_pub))
            # established accounts have displayed == internal, so their residual
            # is exact ground truth; measured MAE 1.6 vs 2.0/3.2 when ramping
            # accounts (whose internal needs a reconstruction) are mixed in.
            if entry['oldRating'] >= 1400:
                cands_est.append((closeness, h, entry, d_pub))
        cands_all.sort(key=lambda c: c[0])
        cands_est.sort(key=lambda c: c[0])
        if cands_all:
            fallback = (kind, w, cands_all)   # last resort: closest window had peers
        if len(cands_est) >= 15:
            chosen = (kind, w, cands_est)
            break
        if len(cands_all) >= 30:
            chosen = (kind, w, cands_all)
            break
    chosen = chosen or fallback
    if chosen is None or not chosen[2]:
        return None
    kind, w, cands = chosen
    samples = []
    for closeness, h, entry, d_pub in cands[:max_n]:
        old = entry['oldRating']
        if old == 0:
            k = 0                      # first rated contest, known for free
            internal = 1400.0
            shift = PROMO.get(1, 0)
        elif old < 1400:
            k = internals.resolve_k(entry, table) if table is not None else None
            if k is not None:
                # PENDING[] is indexed by the adjusted slot, the promotion paid
                # in the round by the raw count (see RESEARCH_hidden_layer.md)
                internal = float(old) + PENDING.get(min(internals.slot_for(entry, table), 6), 0)
                shift = PROMO.get(k + 1, 0)
            else:
                k = _rated_before(h, update_ts)
                if k is None:
                    continue
                internal = float(internal_from_display(old, k))
                shift = PROMO.get(min(k + 1, 99), 0)
        else:
            internal = float(old)
            shift = 0
        samples.append({'handle': h, 'internal': internal, 'rank': entry['rank'],
                        'd_true': d_pub - shift, 'k': k if old < 1400 else None})
    if not samples:
        return None
    return {'samples': samples, 'window': {kind: w}}
