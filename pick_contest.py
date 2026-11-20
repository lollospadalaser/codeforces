#!/usr/bin/env python3
"""Pick a random Codeforces round to practice, from a date onward.

Rules:
  * only rounds starting on/after --since; the default window is exactly ONE
    YEAR before the day the script runs (rolling, no fixed date to maintain);
  * with --first the draw is replaced by the EARLIEST eligible round at/after
    --since (chronological catch-up), across EVERY selected division at once;
    --count N then takes the next N earliest;
  * only the requested division(s) (default: any); several are allowed, given
    comma-separated (--div div2,edu) or space-separated (--div div2 edu), and
    the pool is their union;
  * only rounds where you have solved ZERO problems (any verdict-OK submission
    counts, practice/virtual included);
  * a Div. 2 pick is never a round that was also used for a Div. 1 - split legs
    ("Codeforces Round NNN (Div. 1)" + "(Div. 2)") and "Div. 1 + Div. 2" rounds
    are excluded by matching the round name before the bracket;
  * Codeforces Global Rounds are their own series ('global'), so they are never
    mixed into 'combined' (Div. 1 + Div. 2) or 'div2' draws; 'any' includes them;
  * unrated rounds are skipped by default;
  * optionally bounded above with --until (inclusive), so a fixed window such
    as --since 2019-01-01 --until 2024-12-31 can be replayed;
  * optionally filtered by duration (e.g. --min-duration 150 for 2h30+); by
    default there is no duration filter.

Caching (out/pick_state.json): the solved-contest index is built with ONE
user.status pull the first time; afterwards a single 100-submission probe per
run detects new activity, and only if something new arrived is the index
rebuilt. contest.list / contest.ratingChanges are cached by cflib.api.

Examples
  pick_contest.py                          # random round of any division
  pick_contest.py --first                  # earliest round in the last year
  pick_contest.py --first --since 2022-01-01 --div div2   # first unsolved Div. 2
  pick_contest.py --div div2,edu --first   # first unsolved Div. 2 OR Educational
  pick_contest.py --div div2 --since 2020-01-01
  pick_contest.py --div div3 div4 --count 3   # spaces work too
  pick_contest.py --div div2,edu --since 2019-01-01 --until 2024-12-31 --first
  pick_contest.py --list                   # the whole eligible pool
  pick_contest.py --refresh                # rebuild the local index
  pick_contest.py --min-duration 150       # only rounds of 2h30 or longer
  pick_contest.py --max-duration 120       # only rounds of 2h or shorter
"""
import argparse
import datetime
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, 'out')
STATE_PATH = os.path.join(OUTDIR, 'pick_state.json')
STATE_VERSION = 1

# every value --div understands; 'any' is the umbrella over the rated series
DIVISIONS: tuple[str, ...] = ('div1', 'div2', 'div3', 'div4', 'edu',
                              'combined', 'global', 'other', 'any')
RATED_SERIES: tuple[str, ...] = ('div1', 'div2', 'div3', 'div4', 'edu',
                                 'combined', 'global')


def parse_divs(values):
    """'div2,edu' / 'div2 edu' / 'div2, edu' -> ['div2', 'edu'].

    Both separators are accepted so that the atcoder habit (apick.py --type
    abc,arc) and the original space-separated form keep working. Order is kept,
    duplicates are dropped."""
    out = []
    for token in values or []:
        for part in token.split(','):
            part = part.strip().lower()
            if part and part not in out:
                out.append(part)
    return out


def division_of(name):
    """Educational rounds say "(Rated for Div. 2)" but are their own series, so
    they are classified before the Div. 2 test. Global Rounds are likewise their
    own series, tested before 'Div. 1 + Div. 2': they rate everyone like a
    combined round, but they are a distinct, sponsored series."""
    n = name or ''
    if 'Educational' in n:
        return 'edu'
    if 'Global Round' in n:
        return 'global'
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


def virtual_url(cid):
    """Direct link that registers a VIRTUAL (out-of-contest) participation for
    this round - the contest page only offers the normal registration by hand,
    and the practice flow wants to open virtual registration straight away."""
    return f'https://codeforces.com/contestRegistration/{cid}/virtual/true'


def base_name(name):
    """'Codeforces Round 1114 (Div. 3)' -> 'codeforces round 1114'. The two legs
    of one split round share this base."""
    return (name or '').split('(')[0].strip().lower()


def fmt_duration(seconds):
    """7200 -> '2:00'; 9000 -> '2:30'; None -> '?'."""
    if not seconds:
        return '?'
    minutes = int(round(seconds / 60.0))
    return f'{minutes // 60}:{minutes % 60:02d}'


def parse_date(s):
    return datetime.datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=datetime.timezone.utc)


def default_since(now=None):
    """The default window: exactly one year before the day this runs, as a
    YYYY-MM-DD string. Rolling on purpose - a pinned date ages out of relevance
    and would need editing every season. Feb 29 has no counterpart in the
    previous year, so it falls back to Feb 28."""
    today = (now or datetime.datetime.now(datetime.timezone.utc)).date()
    try:
        return today.replace(year=today.year - 1).isoformat()
    except ValueError:          # Feb 29 -> Feb 28
        return today.replace(year=today.year - 1, day=28).isoformat()


# --------------------------------------------------------------------------- #
# cached solved-contest index
# --------------------------------------------------------------------------- #
_STATE = None


def state():
    """Lazily loaded, module-wide cache: solved contests + per-round rated flag."""
    global _STATE
    if _STATE is None:
        _STATE = _load_state() or {'version': STATE_VERSION, 'handle': None,
                                   'solved': [], 'rated': {},
                                   'max_submission_id': 0}
    _STATE.setdefault('rated', {})
    return _STATE


def rated_round(cid):
    """Is this round rated? Fetched once per contest and remembered forever -
    one API call per contest in the tool's lifetime, never again."""
    st = state()
    key = str(cid)
    if key in st['rated']:
        return st['rated'][key]
    try:
        val = bool(api.rating_changes(cid))
    except Exception:      # API unreachable: unknown, do not cache a verdict
        return None
    st['rated'][key] = val
    _save_state(st)
    return val


def _load_state():
    try:
        with open(STATE_PATH) as fh:
            st = json.load(fh)
        if st.get('version') == STATE_VERSION:
            return st
    except (OSError, ValueError):
        pass
    return None


def _save_state(st):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(st, fh, separators=(',', ':'))
    os.replace(tmp, STATE_PATH)


def _full_pull(handle):
    """All submissions (paged), reduced to the solved-contest index."""
    solved, max_id, n, from_ = set(), 0, 0, 1
    while True:
        chunk = api.user_status(handle, count=10000, from_=from_, ttl=7 * 24 * 3600)
        if not chunk:
            break
        n += len(chunk)
        for s in chunk:
            max_id = max(max_id, s.get('id') or 0)
            if s.get('verdict') == 'OK' and s.get('contestId'):
                solved.add(s['contestId'])
        if len(chunk) < 10000:
            break
        from_ += 10000
    return solved, max_id, n


def solved_index(handle, refresh=False, verbose=True):
    """Set of contest ids with at least one accepted submission.

    One full pull the first time; afterwards a 100-submission probe (the API
    returns newest first) says whether anything new happened. Only when a new
    submission exists is the index rebuilt."""
    st = None if refresh else state()
    if st and st.get('handle') == handle:
        probe = api.user_status(handle, count=100, from_=1, ttl=300)
        newest = max((s.get('id') or 0) for s in probe) if probe else 0
        if newest <= st.get('max_submission_id', 0):
            if verbose:
                print(f'local index: {len(st["solved"])} solved contests '
                      f'(built {st.get("built_at", "?")[:10]}, no new submissions)',
                      file=sys.stderr)
            return set(st['solved'])
        if verbose:
            print('new submissions found -> refreshing the solved index', file=sys.stderr)
    solved, max_id, n = _full_pull(handle)
    st = state()
    same_handle = st.get('handle') == handle
    # a solved contest is permanent (a submission history can come back
    # truncated from a degraded API; solving is not un-done), so this index only
    # ever grows
    merged = set(st.get('solved') or []) if same_handle else set()
    merged |= solved
    st.update({'version': STATE_VERSION, 'handle': handle,
               'solved': sorted(merged), 'max_submission_id': max_id,
               'n_submissions': n,
               'built_at': datetime.datetime.now(datetime.timezone.utc)
               .isoformat(timespec='seconds')})
    _save_state(st)
    if verbose:
        print(f'pulled {n} submissions once -> {len(solved)} solved contests '
              f'(cached in {os.path.relpath(STATE_PATH, HERE)})', file=sys.stderr)
    return solved


# --------------------------------------------------------------------------- #
# pool
# --------------------------------------------------------------------------- #
def candidates(divisions, since, handle, refresh=False, verbose=True,
               min_minutes=None, max_minutes=None, until=None):
    contests = [c for c in api.contest_list()
                if c.get('phase') == 'FINISHED' and c.get('startTimeSeconds')]
    contests.sort(key=lambda c: c['startTimeSeconds'])
    bases_with_div1 = {base_name(c['name']) for c in contests
                       if division_of(c['name']) in ('div1', 'combined', 'global')}
    solved = solved_index(handle, refresh=refresh, verbose=verbose)

    out, dropped = [], {'date': 0, 'until': 0, 'division': 0, 'solved': 0,
                        'shared': 0, 'duration': 0}
    for c in contests:
        if c['startTimeSeconds'] < since.timestamp():
            dropped['date'] += 1
            continue
        # inclusive upper bound: a contest starting exactly at midnight of
        # --until is inside the window
        if until is not None and c['startTimeSeconds'] > until.timestamp():
            dropped['until'] += 1
            continue
        div = division_of(c['name'])
        if divisions and div not in divisions:
            dropped['division'] += 1
            continue
        if min_minutes is not None or max_minutes is not None:
            minutes = (c.get('durationSeconds') or 0) / 60.0
            if min_minutes is not None and minutes < min_minutes:
                dropped['duration'] += 1
                continue
            if max_minutes is not None and minutes > max_minutes:
                dropped['duration'] += 1
                continue
        if c['id'] in solved:
            dropped['solved'] += 1
            continue
        # a Div. 2 draw must never be a round that also ran a Div. 1
        if div == 'div2' and base_name(c['name']) in bases_with_div1:
            dropped['shared'] += 1
            continue
        out.append(c)
    if verbose:
        print('excluded: {date} before date, {until} after until, '
              '{division} other division, '
              '{duration} by duration, {solved} already solved, {shared} shared '
              'with Div. 1'.format(**dropped), file=sys.stderr)
    return out


def describe(c):
    ts = c['startTimeSeconds']
    date = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%d')
    return (f"{c['id']:>5}  {date}  {division_of(c['name']):<8} "
            f"{fmt_duration(c.get('durationSeconds')):>5}  {c['name']}")


def pick_rated(ordered, count, rated_only, max_checks):
    """Walk rounds in the given order and keep the first `count` rated ones.

    "Is this round rated?" costs one cached API call per round, so it is asked
    only about the rounds actually walked - never about the whole pool."""
    picked, checks = [], 0
    for c in ordered:
        if rated_only:
            verdict = rated_round(c['id'])
            if verdict is False:
                checks += 1
                if checks > max_checks:
                    sys.exit(f'gave up after {max_checks} unrated rounds')
                continue
            # verdict None = could not ask Codeforces; keep the round rather
            # than dropping it silently
            if verdict is None and checks == 0:
                print('note: Codeforces unreachable - rated-ness not verified',
                      file=sys.stderr)
        picked.append(c)
        if len(picked) >= count:
            break
    return picked


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--div', nargs='+', default=['any'], metavar='DIV',
                    help='division(s) to draw from, comma or space separated '
                         '(e.g. --div div2,edu). Values: '
                         + ', '.join(DIVISIONS) + ' (default: any)')
    ap.add_argument('--since', default=None,
                    help='earliest date, YYYY-MM-DD (default: exactly one year '
                         'before today)')
    ap.add_argument('--until', default=None, metavar='YYYY-MM-DD',
                    help='--until bounds the window from above (inclusive); '
                         'default: no bound')
    ap.add_argument('--count', type=int, default=1, help='how many different rounds')
    ap.add_argument('--first', action='store_true',
                    help='take the EARLIEST eligible round at/after --since instead '
                         'of drawing at random (--count N = the N earliest)')
    ap.add_argument('--min-duration', type=int, default=None, metavar='MINUTES',
                    help='only rounds at least this long (default: no filter)')
    ap.add_argument('--max-duration', type=int, default=None, metavar='MINUTES',
                    help='only rounds at most this long (default: no filter)')
    ap.add_argument('--rated-only', default='on', choices=['on', 'off'],
                    help='skip rounds without rating changes (unrated)')
    ap.add_argument('--seed', type=int, default=None, help='reproducible draw')
    ap.add_argument('--refresh', action='store_true',
                    help='ignore the local solved-contest index and pull again')
    ap.add_argument('--max-checks', type=int, default=60,
                    help='how many drawn rounds to check for rated-ness before giving up')
    ap.add_argument('--list', action='store_true', help='show every eligible round, no draw')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    # --div accepts a comma- and/or space-separated list; validate by hand so
    # the error names the offending token instead of argparse's generic message.
    wanted = parse_divs(args.div)
    unknown = [d for d in wanted if d not in DIVISIONS]
    if unknown:
        ap.error('unknown --div value(s): ' + ', '.join(unknown)
                 + ' (choose from ' + ', '.join(DIVISIONS) + ')')
    if not wanted:
        ap.error('--div needs at least one value')

    # 'any' covers every real rated series; 'other' (ICPC finals, marathons,
    # special rounds) is ~40% unrated, so it must be asked for explicitly.
    if 'any' in wanted:
        divs = list(RATED_SERIES)
        if 'other' in wanted:
            divs.append('other')
    else:
        divs = wanted
    since = parse_date(args.since or default_since())
    # the whole --until DAY counts, not just its first instant: parse_date gives
    # midnight UTC, so a round starting at 14:35 that day must still be inside
    until = (parse_date(args.until) + datetime.timedelta(days=1)) if args.until else None
    if not args.since:
        print(f'window: rounds from {since:%Y-%m-%d} onward (default = one year '
              f'before today; --since to override)', file=sys.stderr)
    if until is not None:
        print(f'window: up to {until:%Y-%m-%d} inclusive (--until)', file=sys.stderr)
    pool = candidates(divs, since, args.handle, refresh=args.refresh,
                      min_minutes=args.min_duration, max_minutes=args.max_duration,
                      until=until)

    if not pool:
        sys.exit('no eligible round - loosen --since/--div or check the handle')
    rng = random.Random(args.seed)
    if args.list:
        picked = pool
    else:
        # 'first' = chronological catch-up: no shuffle, the pool is already
        # sorted by start time. Otherwise draw without replacement.
        order = pool[:]
        if not args.first:
            rng.shuffle(order)
        picked = pick_rated(order, args.count, args.rated_only == 'on',
                            args.max_checks)

    by_div = {}
    for c in pool:
        d = division_of(c['name'])
        by_div[d] = by_div.get(d, 0) + 1
    summary = ', '.join(f'{k} {v}' for k, v in sorted(by_div.items()))

    if args.json:
        print(json.dumps([{'id': c['id'], 'name': c['name'],
                           'date': datetime.datetime.fromtimestamp(
                               c['startTimeSeconds'], datetime.timezone.utc)
                           .strftime('%Y-%m-%d'),
                           'division': division_of(c['name']),
                           'durationSeconds': c.get('durationSeconds'),
                           'duration': fmt_duration(c.get('durationSeconds')),
                           'url': virtual_url(c['id'])}
                          for c in picked], indent=2))
        return
    print(f'\n{len(pool)} eligible round(s) [{summary}]; '
          f'{"first" if args.first else "drawing"} {len(picked)}:\n')
    for c in sorted(picked, key=lambda c: c['startTimeSeconds']):
        print('  ' + describe(c))
        print(f'         {virtual_url(c["id"])}')


if __name__ == '__main__':
    main()
