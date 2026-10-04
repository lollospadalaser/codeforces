#!/usr/bin/env python3
"""Validation harness for the rating algorithm implementation (cflib.rating).

Reproduces official contest.ratingChanges with the faithful pipeline and
reports exact-match statistics.

Usage:
  verify.py [--contests 1229 1151 908 1119 1305 1749 2266] [--field-add 0]
  verify.py --deep 1749 --samples 40        # internal-rating correction test

Notes on expected results (see README):
  * pre-June-2020 contests reproduce at ~97.5-100% exact (a small cluster of
    +-1 differences remains from floating-point boundary effects);
  * modern contests additionally carry the 2020 new-account promotion scheme
    (displayed ratings lag behind internal ones) and skipped-participant row
    rewrites; --deep shows how the internal-rating correction removes the
    systematic part of that error.
"""
import argparse
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api, rating  # noqa: E402

DEFAULT_CONTESTS = [1229, 1151, 908, 1119, 1305, 1749, 2266, 2260]


def load(cid):
    rc = api.rating_changes(cid)
    if rc is None:
        return None
    return [{'handle': e['handle'], 'rank': e['rank'], 'oldRating': e['oldRating'],
             'newRating': e['newRating']} for e in rc]


def lm_predict(rc_entries, deltas):
    """Predicted displayed newRating: newcomer display = 500 + d1 (promotion);
    everyone else display = old + delta (approximate when promotions vest)."""
    out = {}
    for e in rc_entries:
        d = deltas[e['handle']]
        out[e['handle']] = (500 + d) if e['oldRating'] == 0 else (e['oldRating'] + d)
    return out


def run_plain(cid, field_add=0.0):
    entries = load(cid)
    if entries is None:
        print(f'[{cid}] no ratingChanges (unrated/gym)')
        return None
    rows = rating.internals_from_ratingchanges(entries, field_add=field_add)
    deltas, info = rating.compute_deltas(rows)
    pred = lm_predict(entries, deltas)
    exact = 0
    diffs = {}
    errs = []
    for e in entries:
        d = pred[e['handle']] - e['newRating']
        diffs[d] = diffs.get(d, 0) + 1
        errs.append(d)
        if d == 0:
            exact += 1
    reg = [e for e in entries if e['oldRating'] > 0]
    ex_reg = sum(1 for e in reg if pred[e['handle']] == e['newRating'])
    top = sorted(diffs.items(), key=lambda kv: -kv[1])[:6]
    m = len(errs)
    w5 = 100.0 * sum(1 for x in errs if abs(x) <= 5) / m
    w20 = 100.0 * sum(1 for x in errs if abs(x) <= 20) / m
    print(f'[{cid}] n={len(entries)} inc1={info["inc1"]} inc2={info["inc2"]} | '
          f'exact={exact}/{len(entries)} ({100.0 * exact / len(entries):.1f}%) '
          f'regulars={ex_reg}/{len(reg)} ({100.0 * ex_reg / max(1, len(reg)):.1f}%)')
    print(f'       +-5: {w5:.1f}%  +-20: {w20:.1f}%  median: {statistics.median(errs):+.0f}  '
          f'mean: {statistics.mean(errs):+.1f}')
    print(f'       top diffs (most frequent, NOT the mean): {top}')
    if cid >= 1900:
        print('       (display-level prediction; modern rounds need the internal-rating '
              'reconstruction - see exact_check.py)')
    return exact, len(entries), diffs


def run_deep(cid, n_samples=40, seed=7):
    """Sample participants, fetch their rating histories (cached), correct the
    internal ratings, and compare model accuracy before vs after."""
    entries = load(cid)
    if entries is None:
        print(f'[{cid}] no ratingChanges (unrated/gym)')
        return
    update_ts = api.rating_changes(cid)[0]['ratingUpdateTimeSeconds']
    rng = random.Random(seed)
    lows = [e for e in entries if 0 < e['oldRating'] < 700]
    mids = [e for e in entries if 700 <= e['oldRating'] < 1100]
    news = [e for e in entries if e['oldRating'] == 0]
    sample = (rng.sample(lows, min(len(lows), n_samples // 2))
              + rng.sample(mids, min(len(mids), n_samples // 5))
              + rng.sample(news, min(len(news), n_samples // 3)))
    print(f'[{cid}] deep test: {len(sample)} sampled participants '
          f'(lows={len(lows)}, mids={len(mids)}, newcomers={len(news)})')
    k_of, shift_of = {}, {}
    for e in sample:
        h = e['handle']
        if e['oldRating'] == 0:
            k, shift = 0, rating.PROMO.get(1, 0)
        else:
            hist = api.user_rating(h)
            k = sum(1 for x in hist if x['ratingUpdateTimeSeconds'] < update_ts)
            shift = rating.PROMO.get(k + 1, 0)
        k_of[h] = k
        shift_of[h] = shift
    overrides = {}
    for e in sample:
        h = e['handle']
        if k_of[h] is not None:
            overrides[h] = float(rating.internal_from_display(e['oldRating'], k_of[h]))
    for field_add in (0.0, 150.0):
        rows = rating.internals_from_ratingchanges(entries, field_add=field_add,
                                                   overrides=overrides)
        deltas, info = rating.compute_deltas(rows)
        res = []
        for e in sample:
            h = e['handle']
            d = deltas[h]
            pred = (500 + d) if e['oldRating'] == 0 else (e['oldRating'] + d + shift_of[h])
            res.append(pred - e['newRating'])
        res.sort()
        n = len(res)
        print(f'  field_add={field_add:5.0f}  incs=({info["inc1"]},{info["inc2"]})  '
              f'diff: mean={statistics.mean(res):+7.2f} median={res[n // 2]:+4d} '
              f'p10={res[n // 10]:+4d} p90={res[9 * n // 10]:+4d}  '
              f'exact={sum(1 for x in res if x == 0)}/{n}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--contests', type=int, nargs='*', default=DEFAULT_CONTESTS)
    ap.add_argument('--field-add', type=float, default=0.0)
    ap.add_argument('--deep', type=int, default=None, metavar='CONTEST_ID')
    ap.add_argument('--samples', type=int, default=40)
    args = ap.parse_args()
    if args.deep:
        run_deep(args.deep, n_samples=args.samples)
        return
    print('== rating algorithm reproduction vs official contest.ratingChanges ==')
    for cid in args.contests:
        run_plain(cid, field_add=args.field_add)


if __name__ == '__main__':
    main()
