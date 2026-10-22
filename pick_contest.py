#!/usr/bin/env python3
"""Pick a random Codeforces round to practice, from a date onward.

Rules (as asked):
  * only rounds starting on/after --since (default 2019-01-01);
  * only the requested division;
  * only rounds where you have solved ZERO problems (any submission with
    verdict OK counts, including virtual/practice ones);
  * a Div. 2 pick is never a round that was also used for a Div. 1 - i.e. a
    split round ("Codeforces Round NNN (Div. 1)" + "(Div. 2)") or a combined
    "Div. 1 + Div. 2" round. Matching is by the round name before the bracket;
  * unrated rounds (no contest.ratingChanges) are skipped by default.

Examples
  pick_contest.py                          # a random Div. 2 since 2019-01-01
  pick_contest.py --div div3 --since 2023-01-01
  pick_contest.py --div any --count 3
  pick_contest.py --div div2 --since 2020-06-01 --rated-only off
"""
import argparse
import datetime
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api  # noqa: E402

DIV_TOKENS = {
    'div1': 'Div. 1',
    'div2': 'Div. 2',
    'div3': 'Div. 3',
    'div4': 'Div. 4',
    'edu': 'Educational',
}


def division_of(name):
    """Educational rounds say "(Rated for Div. 2)" but are their own series, so
    they are classified before the Div. 2 test."""
    n = name or ''
    if 'Educational' in n:
        return 'edu'
    if 'Div. 1 + Div. 2' in n or 'Div.1 + Div.2' in n:
        return 'combined'
    if 'Div. 4' in n:
        return 'div4'
    if 'Div. 3' in n:
        return 'div3'
    if 'Div. 2' in n and 'Div. 1' not in n:
        return 'div2'
    if 'Div. 1' in n and 'Div. 2' not in n:
        return 'div1'
    return 'other'


def base_name(name):
    """'Codeforces Round 1114 (Div. 3)' -> 'Codeforces Round 1114'.
    Two legs of one split round share this base."""
    return (name or '').split('(')[0].strip().lower()


def parse_date(s):
    return datetime.datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=datetime.timezone.utc)


def solved_contests(handle):
    """contest ids where the handle has at least one accepted submission."""
    done, from_ = set(), 1
    while True:
        chunk = api.user_status(handle, count=10000, from_=from_, ttl=24 * 3600)
        if not chunk:
            break
        for s in chunk:
            if s.get('verdict') == 'OK' and s.get('contestId'):
                done.add(s['contestId'])
        if len(chunk) < 10000:
            break
        from_ += 10000
    return done


def candidates(divisions, since, handle, verbose=True):
    """All finished rounds on/after `since` in the wanted divisions where the
    handle has no accepted submission. The (slow, per-contest) rated check is
    done later, only on the rounds actually drawn."""
    contests = [c for c in api.contest_list()
                if c.get('phase') == 'FINISHED' and c.get('startTimeSeconds')]
    contests.sort(key=lambda c: c['startTimeSeconds'])

    bases_with_div1 = {base_name(c['name']) for c in contests
                       if division_of(c['name']) in ('div1', 'combined')}
    solved = solved_contests(handle)
    if verbose:
        print(f'{len(contests)} finished contests; you have accepted solutions in '
              f'{len(solved)} of them', file=sys.stderr)

    out, dropped = [], {'date': 0, 'division': 0, 'solved': 0, 'shared': 0}
    for c in contests:
        if c['startTimeSeconds'] < since.timestamp():
            dropped['date'] += 1
            continue
        div = division_of(c['name'])
        if divisions and div not in divisions:
            dropped['division'] += 1
            continue
        if c['id'] in solved:
            dropped['solved'] += 1
            continue
        # "a random div2 must not be a round that was also used for a div1"
        if div == 'div2' and base_name(c['name']) in bases_with_div1:
            dropped['shared'] += 1
            continue
        out.append(c)
    if verbose:
        print('excluded: {date} before date, {division} other division, '
              '{solved} already solved, {shared} shared with Div. 1'.format(**dropped),
              file=sys.stderr)
    return out


def describe(c):
    ts = c['startTimeSeconds']
    date = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%d')
    return f"{c['id']:>5}  {date}  {division_of(c['name']):<8} {c['name']}"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--div', nargs='+', default=['div2'],
                    choices=['div1', 'div2', 'div3', 'div4', 'edu', 'combined', 'any'],
                    help='division(s) to draw from (default div2)')
    ap.add_argument('--since', default='2019-01-01', help='earliest date, YYYY-MM-DD')
    ap.add_argument('--count', type=int, default=1, help='how many different rounds')
    ap.add_argument('--rated-only', default='on', choices=['on', 'off'],
                    help='skip rounds without rating changes (unrated)')
    ap.add_argument('--seed', type=int, default=None, help='reproducible draw')
    ap.add_argument('--max-checks', type=int, default=60,
                    help='how many drawn rounds to check for rated-ness before giving up')
    ap.add_argument('--list', action='store_true', help='show every eligible round, no draw')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    divs = [] if 'any' in args.div else args.div
    since = parse_date(args.since)
    pool = candidates(divs, since, args.handle)

    if not pool:
        sys.exit('no eligible round - loosen --since/--div or check the handle')
    rng = random.Random(args.seed)
    if args.list:
        picked = pool
    else:
        # draw without replacement, checking "is this round rated?" only on the
        # drawn candidates (one cached API call each) instead of on all ~200
        order = pool[:]
        rng.shuffle(order)
        picked, unchecked = [], 0
        for c in order:
            if args.rated_only == 'on':
                unchecked += 1
                if not api.rating_changes(c['id']):
                    continue
                if unchecked > args.max_checks:
                    sys.exit(f'gave up after checking {args.max_checks} rounds - too many unrated')
            picked.append(c)
            if len(picked) >= args.count:
                break

    if args.json:
        print(json.dumps([{'id': c['id'], 'name': c['name'],
                           'date': datetime.datetime.fromtimestamp(
                               c['startTimeSeconds'], datetime.timezone.utc).strftime('%Y-%m-%d'),
                           'division': division_of(c['name']),
                           'url': f'https://codeforces.com/contest/{c["id"]}'} for c in picked],
                         indent=2))
        return
    print(f'\n{len(pool)} eligible round(s); drawing {len(picked)}:\n')
    for c in sorted(picked, key=lambda c: c['startTimeSeconds']):
        print('  ' + describe(c))
        print(f'         https://codeforces.com/contest/{c["id"]}')


if __name__ == '__main__':
    main()
