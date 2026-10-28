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


def explain(key):
    """Full derivation of one problem's estimate."""
    import re
    m = re.match(r'^(\d+)\s*([A-Za-z]\d*)$', key.strip())
    if not m:
        sys.exit(f'cannot parse {key!r}: use the form 2276G')
    cid, idx = int(m.group(1)), m.group(2).upper()
    standings = api.contest_standings(cid)
    changes = api.rating_changes(cid)
    if not standings or not changes:
        sys.exit(f'no rating data for contest {cid}')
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
    w = max(0.0, min(1.0, (problem_ratings.FULL_SAMPLE - S) / problem_ratings.FULL_SAMPLE))
    est = None if fit is None else (1 - w) * published + w * fit
    print(f'{cid}{idx}  {prob.get("name")}')
    print(f'  contest      : {standings["contest"]["name"]}')
    print(f'  published    : {published}')
    print(f'  rated field  : {len(field)} participants')
    print(f'  in-contest   : {S} solvers'
          + (f' ({100.0*S/len(field):.2f}% of field)' if field else ''))
    if solvers:
        top = ', '.join(f'{h} ({r})' for r, h in solvers[:8])
        print(f'  solved by    : {top}' + (' ...' if S > 8 else ''))
    if fit is None:
        print('  fit          : n/a (everyone solved it, or nobody did)')
        print('  verdict      : keep the published rating')
        return
    hi = problem_ratings.fit_rating(field, S + 1) or fit
    lo = problem_ratings.fit_rating(field, S - 1) or fit
    sd = abs(hi - lo) / 2.0
    cat = 'suspect' if (S < problem_ratings.MIN_SOLVERS
                        or abs(est - published) >= problem_ratings.SUSPECT_DELTA) else 'normal'
    reasons = []
    if S < problem_ratings.MIN_SOLVERS:
        reasons.append(f'solvers {S} < {problem_ratings.MIN_SOLVERS}')
    if abs(est - published) >= problem_ratings.SUSPECT_DELTA:
        reasons.append(f'|est - published| = {est - published:+.0f} >= '
                       f'{problem_ratings.SUSPECT_DELTA}')
    print(f'  fit          : {fit:.0f}   (rating at which the model expects {S} solvers)')
    print(f'  blend        : w = {w:.2f} toward the fit '
          f'(full trust in Codeforces at {problem_ratings.FULL_SAMPLE:.0f} solvers)')
    print(f'  estimate     : {est:.0f} +- {sd:.0f}')
    print(f'  category     : {cat}' + (f'  ({"; ".join(reasons)})' if reasons else ''))
    print(f'  verdict      : window decisions use {est:.0f}, not {published}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--contests', default='his', help='"his" or a comma list of ids')
    ap.add_argument('--show', action='store_true')
    ap.add_argument('--suspects', action='store_true')
    ap.add_argument('--calibrate', action='store_true')
    ap.add_argument('--rebuild', action='store_true')
    ap.add_argument('--why', metavar='PROBLEM', default=None,
                    help='explain one problem, e.g. --why 2276G')
    args = ap.parse_args()

    if args.why:
        explain(args.why)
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
