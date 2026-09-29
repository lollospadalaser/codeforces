#!/usr/bin/env python3
"""Suggest unsolved problems from the contests you participated in.

Usage:
  suggest_problems.py [--handle H] [--since YYYY-MM-DD] [--rating N]
                      [--threshold 400] [--min R] [--limit N] [--refresh] [--no-csv]

For every contest the user participated in VIRTUALLY since --since (detected
from his submissions, same as virtual_history.py), take the contest's full
problem list with difficulty ratings (from the standings API), drop the
problems he has NOT yet completed (completed = any OK verdict anywhere in his
whole submission history, including outside virtual contests), keep those
whose difficulty rating is at most (base + threshold), and print them sorted
by difficulty, easiest first, with clickable links. A CSV with the same data
is written to out/.

base rating = the final rating of the virtual-history simulation (the
rating-change chain built by virtual_history.py; run it first to create or
refresh the state). --rating N overrides it; if no simulation state exists
the account's internal rating is used with a note.
"""
import argparse
import csv
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api, state  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, 'out')


def tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('Europe/Zurich')
    except Exception:
        return None


def all_submissions(handle, refresh=False):
    """Full submission history (paginated)."""
    ttl = 0 if refresh else 600
    subs = []
    for page in range(10):
        chunk = api.user_status(handle, count=10000, ttl=ttl, from_=1 + page * 10000)
        subs.extend(chunk)
        if len(chunk) < 10000:
            break
    return subs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--since', default=None, help='YYYY-MM-DD (inclusive)')
    ap.add_argument('--rating', type=float, default=None,
                    help='base rating (default: final rating of the virtual-history simulation)')
    ap.add_argument('--start', type=float, default=None,
                    help='chain start for the simulation (default: the first performance)')
    ap.add_argument('--threshold', type=float, default=400.0,
                    help='suggest problems up to base + threshold (default 400)')
    ap.add_argument('--min', type=float, default=None,
                    help='optional lower difficulty bound')
    ap.add_argument('--limit', type=int, default=0,
                    help='max suggestions to print (0 = all)')
    ap.add_argument('--refresh', action='store_true')
    ap.add_argument('--no-csv', action='store_true')
    args = ap.parse_args()

    st = state.load_state(state.state_path(OUTDIR, args.handle))
    ch_start, ch_rows = state.chain(list(st['rows'].values()), start=args.start)
    if args.rating is not None:
        internal, display, k, _ = state.account_internal(args.handle, None, args.refresh)
        base, base_src = float(args.rating), (
            f'override; account internal {internal:.0f}, displayed {display}')
    elif ch_rows:
        base = ch_rows[-1]['rating_after']
        base_src = (f'virtual-history simulation: {len(ch_rows)} graded virtuals, '
                    f'start {ch_start:.0f} -> latest {ch_rows[-1].get("date", "?")}'
                    f' (run virtual_history.py to update)')
    else:
        internal, display, k, how = state.account_internal(args.handle, None, args.refresh)
        base, base_src = internal, (
            f'no virtual-history state yet -> internal rating {internal:.0f} '
            f'(displayed {display}, {k} rated); run virtual_history.py first')

    subs = all_submissions(args.handle, args.refresh)
    if not subs:
        print(f'no submissions found for {args.handle}')
        return
    solved = {(s['contestId'], s['problem']['index'])
              for s in subs if s['verdict'] == 'OK'}

    vcs = api.virtual_contests(args.handle, ttl=0 if args.refresh else 600)
    cutoff = None
    if args.since:
        cutoff = datetime.datetime.fromisoformat(args.since).replace(tzinfo=tz()).timestamp()
    virtuals = [v for v in vcs if cutoff is None or v['start_ts'] >= cutoff]
    scanned = [v['contestId'] for v in virtuals]

    # authoritative per-contest problem list (contest.standings includes the
    # difficulty rating of every problem; gym rounds have no standings here)
    problems = {}
    for cid in scanned:
        st = api.contest_standings(cid)
        problems[cid] = (st or {}).get('problems') or []
    # fallback rating lookup for anything the standings don't rate
    ps_index = {}
    if any(p.get('rating') is None for cid in scanned for p in problems[cid]):
        ps = api.problemset_problems() or {}
        ps_index = {(p.get('contestId'), p.get('index')): p.get('rating')
                    for p in ps.get('problems', [])}

    upper = base + args.threshold
    n_listed = sum(1 for cid in scanned if problems[cid])
    total_candidates = 0
    solved_excluded = 0
    unrated_skipped = 0
    window_skipped = 0
    sugg = []
    for cid in scanned:
        for p in problems[cid]:
            total_candidates += 1
            idx = p.get('index')
            if (cid, idx) in solved:
                solved_excluded += 1
                continue
            r = p.get('rating')
            if r is None:
                r = ps_index.get((cid, idx))
            if r is None:
                unrated_skipped += 1
                continue
            if r > upper or (args.min is not None and r < args.min):
                window_skipped += 1
                continue
            sugg.append((int(r), cid, idx, p.get('name') or '', p.get('tags') or []))

    sugg.sort(key=lambda t: (t[0], t[1], t[2]))
    shown = sugg[:args.limit] if args.limit and args.limit > 0 else sugg

    scope = (f'virtual participations since {args.since}' if args.since
             else 'all virtual participations')
    print(f'== problem suggestions for {args.handle} ({scope}) ==')
    print(f'base rating        : {base:.0f}  ({base_src})')
    print(f'difficulty window  : up to {upper:.0f}  (base + {args.threshold:.0f})'
          + (f', from {args.min:.0f}' if args.min is not None else ''))
    print(f'virtual contests   : {len(scanned)}  ({n_listed} with a problem list, '
          f'{len(scanned) - n_listed} gym/unavailable)')
    print(f'candidate problems : {total_candidates}  '
          f'({solved_excluded} already solved, {unrated_skipped} without difficulty rating, '
          f'{window_skipped} outside the window)')
    print(f'suggestions        : {len(sugg)} problems, sorted by difficulty')
    print()
    if not shown:
        print('  (nothing left — nice, everything in range is done!)')
    for r, cid, idx, name, tags in shown:
        t = ('  # ' + ', '.join(tags)) if tags else ''
        url = f'https://codeforces.com/contest/{cid}/problem/{idx}'
        print(f'  {r:>4}  {cid}{idx:<3s} {name[:50]:50s}{t}  {url}')
    if len(shown) < len(sugg):
        print(f'  ... and {len(sugg) - len(shown)} more (use --limit 0 to print all)')

    if not args.no_csv:
        os.makedirs(OUTDIR, exist_ok=True)
        csv_path = os.path.join(OUTDIR, 'suggested_problems.csv')
        with open(csv_path, 'w', newline='') as fh:
            wr = csv.writer(fh)
            wr.writerow(['rating', 'contestId', 'index', 'name', 'tags', 'url'])
            for r, cid, idx, name, tags in sugg:
                wr.writerow([r, cid, idx, name, '; '.join(tags),
                             f'https://codeforces.com/contest/{cid}/problem/{idx}'])
        print()
        print(f'csv: {csv_path}')


if __name__ == '__main__':
    main()
