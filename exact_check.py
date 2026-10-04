#!/usr/bin/env python3
"""Validate the exact-internals pipeline on a contest: fetch the k-histories
of its whole field (unless already complete), rebuild the field with true
internal ratings, and check every participant's real internal change against
the algorithm's prediction.

A near-100% exact match proves, for that contest, that (a) the 2020 promotion
scheme reconstruction is exact, (b) the field + rank handling is exact and
(c) the algorithm port is exact - all at once.

Usage:
  exact_check.py --contest 2241 [--fetch]     # --fetch first fills the k-table
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api, internals, rating  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, 'out')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--contest', type=int, required=True)
    ap.add_argument('--fetch', action='store_true',
                    help='fetch missing k-histories first (long for big fields)')
    args = ap.parse_args()
    cid = args.contest

    rc = api.rating_changes(cid)
    if rc is None:
        print(f'contest {cid}: no rating data (unrated/gym)')
        sys.exit(2)
    t = internals.load_ktable(cid)
    missing = len(internals.missing_handles(rc, t))
    if args.fetch and missing:
        os.makedirs(OUTDIR, exist_ok=True)
        print(f'fetching {missing} k-histories (resumable, cached forever)...')
        res = internals.fetch_fields(
            [(cid, rc)], logfile=os.path.join(OUTDIR, 'fetch_internals.log'))
        print(f"fetched {res['fetched']} in {res['elapsed_s']:.0f}s")
        t = internals.load_ktable(cid)
    if not internals.ktable_complete(rc, t):
        missing = len(internals.missing_handles(rc, t))
        print(f'contest {cid}: k-table incomplete ({missing} missing) - '
              f'run again with --fetch or fetch_internals.py --contest {cid}')
        sys.exit(1)

    t0 = time.time()
    rows, unresolved = internals.exact_rows(rc, t)
    trows = rating.lastmember_ranks([dict(r) for r in rows])
    ctx = rating.build_ctx(trows)
    _deltas, info = rating._pipeline(rows)
    inc_total = info['inc1'] + info['inc2']
    samples = internals.validation_samples(rc, t)  # places are last-member
    val = rating.calibrate_offset(ctx, inc_total, samples)
    vals = val['values']
    n = len(vals)
    exact = sum(1 for v in vals if v == 0)
    w1 = sum(1 for v in vals if abs(v) <= 1)
    w5 = sum(1 for v in vals if abs(v) <= 5)
    print(f'contest {cid}: {len(rc)} participants, {n} validated, '
          f'{unresolved} unresolved (heuristic)')
    print(f'  exact match : {exact}/{n} = {100.0 * exact / n:.2f}%')
    print(f'  within +-1  : {100.0 * w1 / n:.2f}%   within +-5: {100.0 * w5 / n:.2f}%')
    print(f'  median error: {val["median"]:+.0f}   mean: {val["mean"]:+.2f}   '
          f'p10..p90: {val["p10"]:+.0f}..{val["p90"]:+.0f}')
    worst = sorted(vals, key=abs, reverse=True)[:10]
    print(f'  worst |errors|: {worst}')

    # ---- per-band breakdown: which participants deviate, and by how much
    per = []
    for s in samples:
        need = rating.need_for(ctx, s['internal'], s['rank'])
        d_model = rating.trunc_div(int(round(need)) - int(round(s['internal'])), 2) + inc_total
        per.append({'handle': s['handle'], 'err': s['d_true'] - d_model,
                    'internal': s['internal'], 'rank': s['rank'], 'k': s['k']})
    max_rank = max(p['rank'] for p in per)

    def band_stats(label, sel):
        sub = [p for p in per if sel(p)]
        m = len(sub)
        if m < 5:
            print(f'  {label:<22} n={m:<6} -')
            return
        errs = sorted(p['err'] for p in sub)
        exact_b = sum(1 for x in errs if x == 0)
        w5 = sum(1 for x in errs if abs(x) <= 5)
        med = errs[m // 2] if m % 2 else (errs[m // 2 - 1] + errs[m // 2]) / 2.0
        print(f'  {label:<22} n={m:<6} exact {100.0 * exact_b / m:5.1f}%   '
              f'+-5 {100.0 * w5 / m:5.1f}%   med {med:+.1f}')

    print('  --- by rated contests before (k) ---')
    band_stats('k=0 (first-timers)', lambda p: p['k'] == 0)
    band_stats('k=1..5 (ramping)', lambda p: 1 <= p['k'] <= 5)
    band_stats('k>=6 (stable)', lambda p: p['k'] >= 6)
    print('  --- by old internal rating ---')
    band_stats('<1000', lambda p: p['internal'] < 1000)
    band_stats('1000-1400', lambda p: 1000 <= p['internal'] < 1400)
    band_stats('1400-1900', lambda p: 1400 <= p['internal'] < 1900)
    band_stats('1900+', lambda p: p['internal'] >= 1900)
    print('  --- by rank tercile ---')
    band_stats('top third', lambda p: p['rank'] <= max_rank / 3)
    band_stats('mid third', lambda p: max_rank / 3 < p['rank'] <= 2 * max_rank / 3)
    band_stats('bottom third', lambda p: p['rank'] > 2 * max_rank / 3)
    worst_p = sorted(per, key=lambda p: abs(p['err']), reverse=True)[:8]
    print('  worst deviators: ' + '; '.join(
        f"{p['handle']} {p['err']:+d} (rating {p['internal']:.0f}, k={p['k']}, "
        f"rank {int(p['rank'])})" for p in worst_p))
    print(f'  (built in {time.time() - t0:.1f}s)')


if __name__ == '__main__':
    main()
