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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--contests', default='his', help='"his" or a comma list of ids')
    ap.add_argument('--show', action='store_true')
    ap.add_argument('--suspects', action='store_true')
    ap.add_argument('--calibrate', action='store_true')
    ap.add_argument('--rebuild', action='store_true')
    args = ap.parse_args()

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
            if rec['fit'] is None:
                continue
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
    print(f'\n{len(table)} problems rated, {len(suspects)} suspect '
          f'(solvers < {problem_ratings.MIN_SOLVERS} or |est-published| >= '
          f'{problem_ratings.SUSPECT_DELTA})')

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
            print(f"{key:<10}{r['published']:>6}{fit:>6}{r['est']:>6.0f}{sd:>5}"
                  f"{r['solvers']:>6}  {r['category']}")


if __name__ == '__main__':
    main()
