#!/usr/bin/env python3
"""Suggest unsolved problems from the contests you participated in.

Usage:
  suggest_problems.py [--handle H] [--since YYYY-MM-DD] [--rating N]
                      [--threshold 400] [--min R] [--limit N] [--refresh] [--no-csv]
                      [--max-age 1y]

For every contest the user participated in VIRTUALLY since --since (detected
from his submissions, same as virtual_history.py), take the contest's full
problem list, drop what he already completed (any OK verdict anywhere in his
history) and what he removed by hand (out/removed_problems.json), keep what
fits the window, and print it sorted by difficulty with links. A CSV with the
same data is written to out/.

--max-age (default 1y) drops a virtual whose round was HELD more than that long
before he ran it - the same rule virtual_history.py applies to the rating chain,
so the base rating here and the simulated rating there always come from the same
set of rounds. 6m / 12w / 90d or a bare number of days; 'off' = no limit.

Difficulty uses `cflib.problem_ratings`, a second opinion on Codeforces'
published rating: a fit over the round's rated field and its in-contest solve
count, blended toward the published value as the sample grows. Problems whose
published rating cannot be trusted (solvers < 20, or the estimate differs by
>= 300) are *suspect*: they are filtered and sorted by the ESTIMATE, suggested
with a "[CF 2100 but ~2792 (5 solvers)]" note, and listed separately when the
estimate puts them outside the window - Round 961 problem G is published 2100,
really ~2790.

A problem Codeforces has not rated yet (a fresh round: every `rating` is
absent) is suggested from the fit alone, marked "[fit 1740, no CF rating]" and
never counted as suspect - there is no published value to distrust. Those are
predictions: the published number wins as soon as Codeforces publishes it.

base rating = the final rating of the virtual-history simulation (the
rating-change chain built by virtual_history.py; run it first to create or
refresh the state). --rating N overrides it; if no simulation state exists
the account's internal rating is used with a note.
"""
import argparse
import csv
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import age, api, problem_ratings, state  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REMOVED_PATH = os.path.join(HERE, 'out', 'removed_problems.json')


def load_removed():
    """Your manual mute list: '2276G' -> {reason, at}. Category 1."""
    try:
        with open(REMOVED_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_removed(data):
    os.makedirs(os.path.dirname(REMOVED_PATH), exist_ok=True)
    tmp = REMOVED_PATH + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
    os.replace(tmp, REMOVED_PATH)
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
    ap.add_argument('--max-age', default='1y',
                    help="how old a round may be when you ran it virtually: older "
                         "rounds are left out of the pool and of the simulation "
                         "(default 1y; 6m/12w/90d or a bare number of days; "
                         "'off' = no limit)")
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
    ap.add_argument('--by', default='est', choices=['est', 'published'],
                    help='filter and sort by the estimated difficulty (default) or '
                         'by Codeforces\' published rating')
    ap.add_argument('--strict', action='store_true',
                    help='drop suspect problems instead of suggesting them flagged')
    ap.add_argument('--remove', metavar='PROBLEM', default=None,
                    help='never suggest this problem again, e.g. --remove 2276G')
    ap.add_argument('--reason', default='', help='why it is removed (stored with it)')
    ap.add_argument('--unremove', metavar='PROBLEM', default=None)
    ap.add_argument('--list-removed', action='store_true')
    ap.add_argument('--refresh', action='store_true')
    ap.add_argument('--no-csv', action='store_true')
    args = ap.parse_args()

    removed = load_removed()
    if args.remove:
        removed[args.remove] = {'reason': args.reason,
                                'at': datetime.datetime.now(datetime.timezone.utc)
                                .isoformat(timespec='seconds')}
        save_removed(removed)
        print(f'removed {args.remove}'
              + (f' ({args.reason})' if args.reason else ''))
    if args.unremove:
        if removed.pop(args.unremove, None):
            save_removed(removed)
            print(f'restored {args.unremove}')
    if args.list_removed:
        if not removed:
            print('removed list is empty')
        else:
            for key, meta in sorted(removed.items()):
                print(f'  {key:<10} {meta.get("reason", "")}')
        return

    st = state.load_state(state.state_path(OUTDIR, args.handle))
    try:
        max_age = age.parse_max_age(args.max_age)
    except ValueError as exc:
        sys.exit(str(exc))
    # the base comes from the SAME set of rounds the pool is built from: a round
    # too old to suggest problems for must not move the rating either
    ch_start, ch_rows = state.chain(
        age.split_rows(list(st['rows'].values()), max_age,
                       meta_fn=api.contest_meta)[0], start=args.start)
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
              for s in subs if s.get('verdict') == 'OK'}

    vcs = api.virtual_contests(args.handle, ttl=0 if args.refresh else 600)
    dropped_old = []
    if max_age:
        fresh = []
        for v in vcs:
            org = (api.contest_meta(v['contestId']) or {}).get('startTimeSeconds')
            if org is not None and v['start_ts'] - org > max_age:
                dropped_old.append((v, (v['start_ts'] - org) / 86400.0))
            else:
                fresh.append(v)
        vcs = fresh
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

    # second opinion on every problem's difficulty (cached; small samples are
    # the ones where the published rating lies)
    pr_data = problem_ratings.build(scanned, refresh=args.refresh, verbose=False)
    ratings = problem_ratings.for_contests(scanned, pr_data)

    upper = base + args.threshold
    n_listed = sum(1 for cid in scanned if problems[cid])
    total_candidates = 0
    solved_excluded = 0
    unrated_skipped = 0
    window_skipped = 0
    sugg = []
    suspect_outside = []      # published inside the window, estimate outside
    removed_hits = 0
    for cid in scanned:
        for p in problems[cid]:
            total_candidates += 1
            idx = p.get('index')
            key = f'{cid}{idx}'
            if key in removed:
                removed_hits += 1
                continue
            if (cid, idx) in solved:
                solved_excluded += 1
                continue
            published = p.get('rating')
            if published is None:
                published = ps_index.get((cid, idx))
            rec = ratings.get(key) or {}
            est = rec.get('est')
            category = rec.get('category', 'normal')
            if published is None:
                # Codeforces has no rating yet: the solver fit is the only
                # number there is, so it decides eligibility (category
                # 'unpublished' in the cache). Still not suspect - nothing to
                # distrust - and out of reach of --by published.
                if category != 'unpublished' or est is None:
                    unrated_skipped += 1
                    continue
            if category == 'suspect' and args.strict:
                if published <= upper and est is not None and est > upper:
                    suspect_outside.append((est, published, cid, idx, p.get('name') or '',
                                            rec.get('solvers')))
                window_skipped += 1
                continue
            # the estimate decides eligibility unless --by published
            if category == 'unpublished':
                rate = est
            else:
                rate = est if (args.by == 'est' and est is not None) else published
            if rate > upper or (args.min is not None and rate < args.min):
                if category == 'suspect' and published <= upper and est and est > upper:
                    suspect_outside.append((est, published, cid, idx, p.get('name') or '',
                                            rec.get('solvers')))
                window_skipped += 1
                continue
            sugg.append({'rate': rate, 'published': published, 'est': est,
                         'category': category, 'solvers': rec.get('solvers'),
                         'cid': cid, 'idx': idx, 'name': p.get('name') or ''})

    sugg.sort(key=lambda s: (s['rate'], s['cid'], s['idx']))
    shown = sugg[:args.limit] if args.limit and args.limit > 0 else sugg

    scope = (f'virtual participations since {args.since}' if args.since
             else 'all virtual participations')
    print(f'== problem suggestions for {args.handle} ({scope}) ==')
    print(f'max round age      : '
          + (f'{age.fmt_age(max_age)}'
             + (f'  ({len(dropped_old)} virtual(s) dropped: the round was older than '
                f'that when you ran it)' if dropped_old else '  (nothing dropped)')
             + '  [--max-age off = no limit]' if max_age else 'no limit'))
    for v, days in sorted(dropped_old, key=lambda x: -x[1]):
        print(f'  dropped {v["contestId"]}: round was {days:.0f}d old when you ran it')
    print(f'base rating        : {base:.0f}  ({base_src})')
    print(f'difficulty window  : up to {upper:.0f}  (base + {args.threshold:.0f})'
          + (f', from {args.min:.0f}' if args.min is not None else ''))
    print(f'virtual contests   : {len(scanned)}  ({n_listed} with a problem list, '
          f'{len(scanned) - n_listed} gym/unavailable)')
    print(f'candidate problems : {total_candidates}  '
          f'({solved_excluded} already solved, {unrated_skipped} without difficulty rating, '
          f'{window_skipped} outside the window)')
    n_suspect = sum(1 for s in sugg if s['category'] == 'suspect')
    n_unpub = sum(1 for s in sugg if s['category'] == 'unpublished')
    print(f'suggestions        : {len(sugg)} problems sorted by '
          f'{("estimated" if args.by == "est" else "published")} difficulty'
          + (f' ({n_suspect} flagged as unreliable published rating)' if n_suspect else ''))
    if n_unpub:
        print(f'{n_unpub} problem(s) have no published rating yet — '
              f'rated by the solver fit')
    if removed_hits:
        print(f'removed by you     : {removed_hits} problems hidden (--list-removed)')
    print()
    if not shown:
        print('  (nothing left — nice, everything in range is done!)')
    n_moved = 0
    n_fit = 0
    for s in shown:
        url = f'https://codeforces.com/contest/{s["cid"]}/problem/{s["idx"]}'
        note = ''
        est, pub = s.get('est'), s['published']
        if s['category'] == 'unpublished':
            note = f'  [fit {est:.0f}, no CF rating]'
            n_fit += 1
        elif s['category'] == 'suspect':
            note = (f'  [CF {pub} but ~{est:.0f} ({s["solvers"]} solvers)]')
            n_moved += 1
        elif est is not None and abs(est - pub) >= 1:
            note = f'  [CF {pub}]'
            n_moved += 1
        print(f'  {round(s["rate"]):>4}  {s["cid"]}{s["idx"]:<3s} {s["name"][:46]:46s}'
              f'  {url}{note}')
    if len(shown) < len(sugg):
        print(f'  ... and {len(sugg) - len(shown)} more (use --limit 0 to print all)')
    if shown:
        print()
        print('  how to read the number:')
        print(f'    no bracket        = Codeforces\' published rating: '
              f'{len(shown) - n_moved - n_fit} '
              f'problems, either {int(problem_ratings.FULL_SAMPLE)}+ solvers (the fit agrees '
              f'with CF there) or no field to fit')
        print(f'    [CF x]            = our estimate moved it: {n_moved} problems '
              f'(between {problem_ratings.MIN_SOLVERS} and '
              f'{int(problem_ratings.FULL_SAMPLE)} solvers)')
        print('    [CF x but ~y (...)] = published rating untrustworthy (suspect)')
        if n_fit:
            print(f'    [fit x, no CF rating] = Codeforces has not published one yet: '
                  f'{n_fit} problems, the fit is the number')

    if suspect_outside:
        suspect_outside.sort(key=lambda t: -t[0])
        print()
        print(f'left out because the published rating is misleading '
              f'({len(suspect_outside)}):')
        for est, published, cid, idx, name, solv in suspect_outside:
            print(f'  ~{est:>4}  {cid}{idx:<3s} {name[:42]:42s}  '
                  f'[CF {published}, {solv} solvers]')

    if not args.no_csv:
        os.makedirs(OUTDIR, exist_ok=True)
        csv_path = os.path.join(OUTDIR, 'suggested_problems.csv')
        with open(csv_path, 'w', newline='') as fh:
            wr = csv.writer(fh)
            wr.writerow(['est', 'published', 'solvers', 'category', 'contestId',
                         'index', 'name', 'url'])
            for s in sugg:
                wr.writerow([round(s['rate']), s['published'], s['solvers'],
                             s['category'], s['cid'], s['idx'], s['name'],
                             f'https://codeforces.com/contest/{s["cid"]}/problem/{s["idx"]}'])
        print()
        print(f'csv: {csv_path}')


if __name__ == '__main__':
    main()
