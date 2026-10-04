#!/usr/bin/env python3
"""Backfill k-histories so contests can be computed with exact internal ratings.

The exact pass (see cflib/internals.py) needs each participant's number of
rated contests before the round ("k"): one user.rating call per handle, cached
permanently, and one fetch serves every contest containing that handle. For
whole Div.2/Div.3 fields this takes hours (~0.4 s per handle, tens of
thousands of handles) - runs are resumable (checkpoint every 250 fetches),
safe to stop with Ctrl-C, and never refetch a handle once cached.

Usage:
  fetch_internals.py --user lollospadalaser --since 2024-01-01   # all virtuals
  fetch_internals.py --contest 2247 2244 2248 2250 2241
  fetch_internals.py --user lollospadalaser --status             # coverage only
  fetch_internals.py --contest 2247 --limit 2000                 # chunked

After a contest's table is complete, predict.py / virtual_history.py switch
that contest to exact numbers automatically (re-run them; pass --force to
recompute cached rows immediately).
"""
import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api, internals  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, 'out')


def tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('Europe/Zurich')
    except Exception:
        return None


def contests_for_user(handle, since):
    vcs = api.virtual_contests(handle, ttl=0 if since else None)
    if since:
        cutoff = datetime.datetime.fromisoformat(since).replace(tzinfo=tz()).timestamp()
        vcs = [v for v in vcs if v['start_ts'] >= cutoff]
    out = []
    for v in vcs:
        rc = api.rating_changes(v['contestId'])
        if rc:
            out.append((v['contestId'], rc))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--contest', type=int, nargs='*', default=[],
                    help='contest IDs to fetch the field of')
    ap.add_argument('--user', default=None,
                    help='fetch the fields of all virtual contests of this handle')
    ap.add_argument('--since', default=None, help='YYYY-MM-DD (with --user)')
    ap.add_argument('--limit', type=int, default=None,
                    help='max fetches this run (resume by re-running)')
    ap.add_argument('--status', action='store_true',
                    help='only show k-coverage, do not fetch')
    args = ap.parse_args()

    contests = []
    if args.user:
        contests += contests_for_user(args.user, args.since)
    for cid in args.contest:
        rc = api.rating_changes(cid)
        if not rc:
            print(f'contest {cid}: no rating data (unrated/gym) - skipped')
            continue
        contests.append((cid, rc))
    if not contests:
        print('nothing to do: pass --contest IDs or --user [--since]')
        sys.exit(2)
    seen = set()
    contests = [c for c in contests if not (c[0] in seen or seen.add(c[0]))]

    if args.status:
        total_missing = 0
        for cid, rc in contests:
            t = internals.load_ktable(cid)
            resolved = sum(1 for e in rc if internals.resolve_k(e, t) is not None)
            missing = len(internals.missing_handles(rc, t))
            total_missing += missing
            print(f'{cid}: {resolved}/{len(rc)} resolved '
                  f'({100.0 * resolved / len(rc):.1f}%), missing {missing}, '
                  f"gone {len(t.get('gone') or [])}, "
                  f"complete={internals.ktable_complete(rc, t)}")
        print(f'total handles still to fetch: {total_missing}')
        return

    contests.sort(key=lambda cr: len(cr[1]))
    os.makedirs(OUTDIR, exist_ok=True)
    logfile = os.path.join(OUTDIR, 'fetch_internals.log')
    res = internals.fetch_fields(contests, limit=args.limit, logfile=logfile)
    print(f"\nfetched {res['fetched']} histories in {res['elapsed_s']:.0f}s "
          f"({res['gone']} gone/unresolvable); per contest:")
    for cid, s in res['per_contest'].items():
        state_s = ('COMPLETE -> exact mode available' if s['complete']
                   else 'incomplete -> re-run to continue')
        print(f"  {cid}: {s['resolved']}/{s['n']} resolved [{state_s}]")
    if res['aborted']:
        print('run aborted early (API throttling) - re-run to resume')
    print(f'log: {logfile}')
    print('re-run predict.py / virtual_history.py for these contests to use the '
          'exact numbers (they switch automatically when a table is complete)')


if __name__ == '__main__':
    main()
