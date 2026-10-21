#!/usr/bin/env python3
"""Validation harness for the rating algorithm implementation (cflib.rating).

Reproduces official contest.ratingChanges with the faithful pipeline and
reports exact-match statistics.

Usage:
  verify.py [--contests 1229 1151 908 1119 1305 1749 2266]

Notes on expected results (see README):
  * pre-June-2020 contests reproduce at ~100% exact (a tiny cluster of +-1
    differences can remain from floating-point boundary effects);
  * modern contests carry the 2020 new-account promotion scheme and the era's
    hidden adjustment layer; the plain display-level prediction here is not
    sufficient for them - use exact_check.py (true internal ratings) instead.
"""
import argparse
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api, eras, rating  # noqa: E402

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
    meta = api.contest_meta(cid) or {}
    era = eras.era_for(cid, meta.get('startTimeSeconds'))
    rows = rating.internals_from_ratingchanges(entries, field_add=field_add)
    deltas, info = rating.compute_deltas(rows, self_excluded=era['self_excluded'],
                                         divisor=era['divisor'], style=era['style'])
    if not era['supported']:
        print(f'[{cid}] WARNING: {era["note"]}')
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
    print(f'[{cid}] {eras.describe(era)} | n={len(entries)} inc1={info["inc1"]} inc2={info["inc2"]} | '
          f'exact={exact}/{len(entries)} ({100.0 * exact / len(entries):.1f}%) '
          f'regulars={ex_reg}/{len(reg)} ({100.0 * ex_reg / max(1, len(reg)):.1f}%)')
    print(f'       +-5: {w5:.1f}%  +-20: {w20:.1f}%  median: {statistics.median(errs):+.0f}  '
          f'mean: {statistics.mean(errs):+.1f}')
    print(f'       top diffs (most frequent, NOT the mean): {top}')
    if cid >= 1900:
        print('       (display-level prediction; modern rounds need the internal-rating '
              'reconstruction - see exact_check.py)')
    return exact, len(entries), diffs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--contests', type=int, nargs='*', default=DEFAULT_CONTESTS)
    ap.add_argument('--field-add', type=float, default=0.0)
    args = ap.parse_args()
    print('== rating algorithm reproduction vs official contest.ratingChanges ==')
    for cid in args.contests:
        run_plain(cid, field_add=args.field_add)


if __name__ == '__main__':
    main()
