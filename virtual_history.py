#!/usr/bin/env python3
"""All virtual contests of a handle since a date -> performance / rating series + plots.

Usage:
  virtual_history.py [--handle H] [--since YYYY-MM-DD] [--start N]
                     [--max-age 1y] [--refresh] [--force] [--exact [--exact-limit N]]
                     [--outdir out] [--no-plots]

Series:
  * performance: for every graded virtual, the rating at which the official
    formula would leave the participant unchanged ("zero-move performance").
  * rating-change chain: simulate a rated career over the virtuals in order of
    date; the starting rating defaults to the first contest's performance
    (override with --start). Each next rating = previous + the change the
    official algorithm would give for that virtual result in that field.
    A virtual whose simulated rating is outside the round's rated range
    (division limits, e.g. Div. 3 rounds rate below 1600) is NOT rated: the
    rating stays unchanged, the entry leaves the rating plot (its delta shows
    as "unrated"), while its performance is still computed and plotted.

Default = fast: the same-score calibration on the displayed field, which is the
best-measuring variant (MAE 1.08 on 2100 targets). No downloads.

--max-age (default 1y) decides which virtuals count: a run is valid only if the
round was HELD at most that long before you ran it, so a 2020 round done today
cannot move the simulated rating or feed the suggestion pool (it is listed as
"not counted" with its age instead). Accepts 1y / 6m / 12w / 90d or a bare
number of days; --max-age off restores the old "every virtual counts" career.

--exact (opt-in) additionally fetches the k-histories of each graded contest's
field and recomputes with true internal ratings - hours on a 15k-participant
field, resumable and permanently cached. It is NOT the default because the
measurement says exact internals win on a minority of rounds and are
catastrophic on 2020-2022; whenever a contest's k-table is already cached its
exact numbers are used automatically (the per-contest field choice).

Per-user results are cached in <outdir>/users/<handle>.json: re-running only
adds NEW contests and rebuilds the outputs. --refresh re-reads your account
data; --force recomputes every contest. Unrated/gym virtuals have no rating
data and are listed but excluded from the series.
"""
import argparse
import csv
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import age, api, bands, internals, plotting, state  # noqa: E402


def tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('Europe/Zurich')
    except Exception:
        return None


def fmt_dt(ts):
    return datetime.datetime.fromtimestamp(ts, tz=tz()).strftime('%Y-%m-%d %H:%M')


def fmt_day(ts):
    return datetime.datetime.fromtimestamp(ts, tz=tz()).strftime('%Y-%m-%d')


def report_row(rec):
    return {kk: vv for kk, vv in rec.items() if kk != 'need_lut'}


PENDING_RETRY_S = 900          # retry an ungraded round at most this often
PENDING_WINDOW_S = 7 * 86400   # a rating update is never pending longer than this


def contest_end_ts(cid):
    """epoch of the round's END, or None when the contest is unknown."""
    meta = api.contest_meta(cid) or {}
    start = meta.get('startTimeSeconds')
    if start is None:
        return None
    return start + (meta.get('durationSeconds') or 0)


def retry_pending(rec, cid, now):
    """Does this cached UNGRADED round deserve another attempt?

    Running a virtual minutes after a round ends is normal, and at that moment
    Codeforces has not published the round's ratingChanges yet: no field, no
    performance, round out of the chain. The verdict is cached in the state file,
    so without this the round would stay excluded for ever even after the rating
    update lands. Retry while the update can still be pending (a week), throttled,
    and never for rounds that are genuinely unrated/gym or from long ago."""
    if rec is None or rec.get('graded'):
        return False
    if rec.get('provisional'):
        # HIS submissions were still being judged, not the round's rating update:
        # the age rule below must not apply (an old round virtualed today would
        # never be retried), only the throttle does.
        return (now - (rec.get('computed_at') or 0)) > PENDING_RETRY_S
    if rec.get('api_error'):      # network blip: retry, it is not a verdict
        return (now - (rec.get('computed_at') or 0)) > PENDING_RETRY_S
    end = contest_end_ts(cid)
    if end is None or end + PENDING_WINDOW_S < now:
        return False
    return (now - (rec.get('computed_at') or 0)) > PENDING_RETRY_S


def finalize(rows, args, outdir):
    """Render table/CSV/JSON/plots for the current row contents.

    Called once per run, or twice with --exact: a fast preview before the long
    fetch and the final pass (exact where available) after it.
    """
    max_age = age.parse_max_age(args.max_age)
    kept, too_old, unknown_age = age.split_rows(rows, max_age,
                                                meta_fn=api.contest_meta)
    for r in too_old:          # out of the career: no chain value at all
        r['delta_sim'] = r['delta_would'] = None
        r['rating_before'] = r['rating_after'] = None
        r['rated'] = None
    start, chain_rows = state.chain(kept, start=args.start)
    chain_ids = {id(r) for r in chain_rows}
    ungraded = [r for r in kept if id(r) not in chain_ids]
    if max_age:
        print(f'max round age: {age.fmt_age(max_age)} - a virtual counts only if the '
              f'round was held at most {age.fmt_age(max_age)} before you ran it '
              f'({len(too_old)} run(s) outside the window; --max-age off = no limit)')
    else:
        print(f'max round age: no limit - every virtual counts ({len(rows)} run(s))')

    # One series only: every record already holds the field that was measured
    # to be the better one for its contest (state.compute_record), so there is
    # no second "approx vs exact" curve to draw any more.

    # outputs
    csv_path = os.path.join(outdir, 'virtual_history.csv')
    with open(csv_path, 'w', newline='') as fh:
        wr = csv.writer(fh)
        wr.writerow(['contestId', 'date', 'name', 'type', 'graded', 'style', 'solved',
                     'penalty', 'score', 'place', 'place_method', 'coverage',
                     'performance_zero_move', 'performance_raw', 'perf_need',
                     'cal_median', 'cal_n', 'inc1', 'inc2',
                     'rated', 'rated_band', 'delta_if_rated',
                     'rating_before', 'delta_sim', 'rating_after',
                     'round_age_days', 'counted'])
        for r in rows:
            wr.writerow([r.get('contestId'), r.get('date'), r.get('name'), r.get('type'),
                         r.get('graded'), r.get('style'), r.get('solved'), r.get('penalty'),
                         r.get('score'), r.get('place'), r.get('place_method'), r.get('coverage'),
                         r.get('performance'), r.get('performance_raw'), r.get('performance_need'),
                         r.get('cal_median'), r.get('cal_n'), r.get('inc1'), r.get('inc2'),
                         (r.get('rated') if r.get('delta_sim') is not None else ''),
                         (bands.fmt_band(r['band']) if r.get('band') else
                          ('' if r.get('delta_sim') is None else '0..inf')),
                         (r.get('delta_would') if r.get('delta_would') is not None else ''),
                         r.get('rating_before'), r.get('delta_sim'), r.get('rating_after'),
                         r.get('age_days'),
                         ('no (round too old)' if r.get('age_excluded') else 'yes')])
    json_path = os.path.join(outdir, 'virtual_history.json')
    with open(json_path, 'w') as fh:
        json.dump({'handle': args.handle, 'since': args.since,
                   'max_age': args.max_age, 'max_age_seconds': max_age,
                   'rows': [report_row(r) for r in rows], 'start': start},
                  fh, indent=2, default=str)

    def series_of(chrows, st):
        perf = [{'date': r['date_ts'], 'value': r['performance'],
                 'label': str(r['contestId'])} for r in chrows]
        rating = []
        if chrows:
            rating.append({'date': chrows[0]['date_ts'] - 1, 'value': st, 'label': 'start'})
            for r in chrows:
                if not r.get('rated', True):
                    continue  # outside the round's rated range: no rating point
                rating.append({'date': r['date_ts'], 'value': r['rating_after'],
                               'label': str(r['contestId'])})
        return perf, rating

    perf_series, rating_series = series_of(chain_rows, start)

    # BOTH views are always produced: the windowed career (above) and the old
    # "every virtual counts" career, so the effect of --max-age is visible at a
    # glance instead of having to re-run the tool with 'off'. The second chain
    # walks COPIES - state.chain writes into the rows it visits.
    all_rows = [dict(r) for r in rows
                if r.get('need_lut') and r.get('performance') is not None]
    start_all, chain_all = state.chain(all_rows, start=args.start)
    perf_all, rating_all = series_of(chain_all, start_all)
    win_label = (f'rounds held within {age.fmt_age(max_age)}' if max_age
                 else 'no age limit (window off)')
    all_label = 'every virtual'

    if not args.no_plots:
        plots = (
            (os.path.join(outdir, 'history_performance.png'), perf_series,
             f'Virtual-contest performance ({args.handle}) - {win_label}',
             'zero-move performance rating'),
            (os.path.join(outdir, 'history_rating.png'), rating_series,
             f'Simulated rating trajectory ({args.handle}) - {win_label}', 'rating'),
            (os.path.join(outdir, 'history_performance_all.png'), perf_all,
             f'Virtual-contest performance ({args.handle}) - {all_label}', 
             'zero-move performance rating'),
            (os.path.join(outdir, 'history_rating_all.png'), rating_all,
             f'Simulated rating trajectory ({args.handle}) - {all_label}', 'rating'),
        )
        for path, series, title, ylabel in plots:
            print(f'png : {path} ({plotting.series_png(series, path, title, ylabel)})')
    html_path = plotting.report_html(
        [(f'Performance (zero-move rating) per virtual contest - {win_label}',
          perf_series),
         (f'Simulated rating trajectory (start = '
          f'{f"{start:.0f}" if start is not None else "n/a"}) - {win_label}',
          rating_series),
         (f'Performance (zero-move rating) - {all_label}, no age limit'
          + ('' if max_age else ' (identical: the window is off)'), perf_all),
         (f'Simulated rating trajectory (start = '
          f'{f"{start_all:.0f}" if start_all is not None else "n/a"}) - {all_label}, '
          f'no age limit'
          + ('' if max_age else ' (identical: the window is off)'), rating_all)],
        os.path.join(outdir, 'history.html'),
        f'Codeforces virtual contests - {args.handle}')
    if chain_all:
        print(f'png/html: both views written - {win_label} and every virtual')
    print(f'csv : {csv_path}')
    print(f'json: {json_path}')
    print(f'html: {html_path}')

    print()
    print(f'{"date":16s} {"contest":26s} {"res":>10s} {"place":>7s} {"perf":>6s} '
          f'{"delta":>7s} {"rating":>7s}')
    for r in rows:
        res = ''
        if r.get('solved') is not None:
            res = f"{r['solved']}sol" + (f"/{r['penalty']}p" if r.get('penalty') is not None else
                                         (f"/{r['score']}pt" if r.get('score') is not None else ''))
        perf = f"{r['performance']:.0f}" if r.get('performance') is not None else '-'
        if r.get('age_excluded'):
            delta = 'skipped'
        elif r.get('delta_sim') is None:
            delta = '-'
        elif r.get('rated', True):
            delta = f"{r['delta_sim']:+d}"
        else:
            delta = 'unrated'
        rat = f"{r['rating_after']:.0f}" if r.get('rating_after') is not None else '-'
        place = f"{int(round(r['place']))}" if r.get('place') is not None else '-'
        print(f"{r['date'][:16]:16s} {str(r['contestId']) + ' ' + r['name'][:20]:26s} "
              f"{res:>10s} {str(place):>7s} {perf:>6s} {delta:>7s} {rat:>7s}   "
              f"{'[no rating]' if not r.get('graded') else ''}")
    unrated_band = [r for r in chain_rows if not r.get('rated', True)]
    if unrated_band:
        print()
        print('not rated for you: rating outside the round\'s range (rating unchanged, '
              'performance still shown):')
        for r in unrated_band:
            lo, hi = r['band']
            would = (f", would have been {r['delta_would']:+d}"
                     if r.get('delta_would') is not None else '')
            unknown = r.get('band_unknown')
            what = ('range unknown - Codeforces data unavailable'
                    if unknown else f'rated range {bands.fmt_band((lo, hi))}')
            print(f"  {r['contestId']}: {what}, "
                  f"your simulated rating {r['rating_before']:.0f}{would}")
    if too_old:
        print()
        print(f'not counted (the round was older than {age.fmt_age(max_age)} when you ran it: '
              f'no rating contribution, not in the suggestion pool):')
        for r in sorted(too_old, key=lambda x: -(x.get('age_days') or 0)):
            print(f"  {r['contestId']} {r['name'][:44]:44s} held "
                  f"{fmt_day(r['contest_start_ts'])}  ran {fmt_day(r['date_ts'])}  "
                  f"age {r['age_days']:.0f}d")
        print('  include them with --max-age off')
    if unknown_age:
        print(f'note: {unknown_age} run(s) kept with an unknown date - age check skipped')
    if chain_rows:
        print()
        print(f"simulated rating after the last virtual: {chain_rows[-1]['rating_after']:.0f}"
              f"  (chain start {start:.0f}; this is the base used by suggest_problems.py)" + (
                  f"  |  every virtual (no age limit): {chain_all[-1]['rating_after']:.0f}"
                  if max_age and chain_all else
                  "  |  no age limit: the same, the window is off" if not max_age else ""))
    chosen = [(r['contestId'], (r.get('field') or {}).get('chosen'))
              for r in chain_rows if (r.get('field') or {}).get('chosen')]
    if chosen:
        n_exact = sum(1 for _, f in chosen if f == 'exact')
        print()
        print(f'field used: exact internal ratings for {n_exact}/{len(chosen)} rounds, '
              f'displayed ratings for the rest (chosen per contest by which one '
              f'reproduces that round\'s official deltas)')
    partial = [r for r in rows if (r.get('exact') or {}).get('state') == 'partial']
    if partial:
        print()
        print('internals available for a possible upgrade (not fetched by default):')
        for r in partial:
            e = r['exact']
            pct = 100.0 * e['resolved'] / max(1, e['n_participants'])
            print(f"  {r['contestId']}: {e['resolved']}/{e['n_participants']} resolved "
                  f"({pct:.1f}%) - only if you want it: virtual_history.py --exact "
                  f"(or fetch_internals.py --contest {r['contestId']})")
    if ungraded:
        print()
        print('excluded from the series (unrated/gym, no rating data):')
        for r in ungraded:
            why = r.get('note') or ('Codeforces data unavailable'
                                    if r.get('api_error') else 'unrated/gym')
            print(f"  {r['contestId']} {r['name']} ({r['date'][:10]}) - {why}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--since', default=None, help='YYYY-MM-DD (inclusive)')
    ap.add_argument('--max-age', default='1y',
                    help="how old a round may be when you run it: a virtual counts "
                         "only if the round was held at most this long before your run "
                         "(default 1y; 6m/12w/90d or a bare number of days; 'off' = "
                         "no limit, the old behaviour)")
    ap.add_argument('--start', type=float, default=None,
                    help='starting rating for the chain (default: the first performance)')
    ap.add_argument('--field-add', type=float, default=0.0,
                    help='heuristic internal bump for unknown sub-1400 accounts')
    ap.add_argument('--no-calibrate', action='store_true')
    ap.add_argument('--max-cal', type=int, default=80)
    ap.add_argument('--refresh', action='store_true',
                    help='re-read your account data (new virtuals, rating state)')
    ap.add_argument('--force', action='store_true',
                    help='recompute every contest (ignore the per-user cache)')
    ap.add_argument('--outdir', default=None)
    ap.add_argument('--no-plots', action='store_true')
    ap.add_argument('--fast', action='store_true',
                    help='(now the default) skip the internals fetch')
    ap.add_argument('--exact', action='store_true',
                    help='fetch exact internals for graded contests that are not '
                         'complete - SLOW (a 15k-participant field is hours); the '
                         'per-contest field choice already uses internals whenever '
                         'they are cached')
    ap.add_argument('--exact-limit', type=int, default=None,
                    help='cap k-history fetches per run (re-run to continue)')
    args = ap.parse_args()
    try:                       # fail on a bad --max-age before doing any work
        age.parse_max_age(args.max_age)
    except ValueError as exc:
        sys.exit(str(exc))

    outdir = args.outdir or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
    os.makedirs(outdir, exist_ok=True)

    vcs = api.virtual_contests(args.handle, ttl=0 if args.refresh else 600)
    if args.since:
        cutoff = datetime.datetime.fromisoformat(args.since).replace(tzinfo=tz())
        vcs = [v for v in vcs if v['start_ts'] >= cutoff.timestamp()]
    if not vcs:
        print('no virtual contests found in range')
        return

    st_path = state.state_path(outdir, args.handle)
    st = state.load_state(st_path)
    st['handle'] = args.handle

    now = time.time()
    # the cached state knows every round already computed; api.virtual_contests
    # can miss some when the submission history is truncated or very old, so
    # union the two instead of silently dropping rounds from the career chain
    known = {cid: rec for cid, rec in st['rows'].items() if rec.get('performance') is not None}
    have = {v['contestId'] for v in vcs}
    for cid, rec in known.items():
        if int(cid) not in have:
            vcs.append({'contestId': int(cid), 'start_ts': rec.get('date_ts') or 0, 'n_subs': rec.get('n_subs')})
    vcs.sort(key=lambda v: v['start_ts'])
    rows = []
    n_new = 0
    for v in vcs:
        cid = v['contestId']
        rec = st['rows'].get(str(cid))
        # recompute if missing, forced, a round whose rating update is still
        # pending or that failed on a network blip (retried for a while, then
        # given up), or a cached approx whose k-table has since completed
        # (auto-upgrade to exact)
        pending_retry = retry_pending(rec, cid, now)
        need_upgrade = False
        if (rec is not None and rec.get('graded')
                and (rec.get('exact') or {}).get('state') != 'complete'):
            ready, _, _ = internals.exact_ready(cid)
            need_upgrade = ready
        stale_cal = bool(args.no_calibrate and rec is not None
                         and (rec.get('offset') or rec.get('cal_n')))
        if rec is None or args.force or pending_retry or need_upgrade or stale_cal:
            rec = state.compute_record(cid, args.handle, field_add=args.field_add,
                                       do_calibrate=not args.no_calibrate,
                                       max_cal=args.max_cal)
            n_new += 1
            tag = 'computed'
        else:
            tag = 'cached'
        if (rec.get('exact') or {}).get('state') == 'complete':
            tag += ' [exact]'
        rec['date_ts'] = v['start_ts']
        rec['date'] = fmt_dt(v['start_ts'])
        rec['n_subs'] = v['n_subs']
        st['rows'][str(cid)] = rec
        perf = rec.get('performance')
        extra = ''
        if tag.startswith('computed') and perf is not None:
            extra = (f"  perf={perf} raw={rec.get('performance_raw')}"
                     + (f"  calibration={rec.get('offset'):+.0f} (n={rec.get('cal_n')})"
                        if rec.get('cal_n') else ''))
        print(f"[{rec['date']}] {cid} {rec['name'][:52]}  graded={rec.get('graded')} "
              f"[{tag}]{extra}")
        rows.append(rec)
    state.save_state(st_path, st)
    print(f'state: {n_new} computed, {len(rows) - n_new} from cache -> {st_path}')

    # Default is the measured-best fast path (same-score calibration). The
    # internals fetch is OPT-IN: it costs hours on a big field and the
    # measurement says exact wins only on a minority of rounds, so the default
    # must never start a 15k-handle download on its own.
    if args.exact and not args.fast:
        todo = []
        for r in rows:
            if (r.get('graded') and r.get('place') is not None
                    and (r.get('exact') or {}).get('state') != 'complete'):
                ready, _, rc = internals.exact_ready(r['contestId'])
                if not ready and rc:
                    todo.append((r['contestId'], rc))
        if not todo:
            print('exact mode: nothing to fetch (every graded contest is complete)')
            finalize(rows, args, outdir)
        else:
            todo.sort(key=lambda cr: len(cr[1]))
            print()
            print('---- fast pass: current approximation (plots/CSV written now; the '
                  'exact numbers land after the fetch, below) ----')
            finalize(rows, args, outdir)
            print()
            print(f'exact mode: fetching k-histories for {len(todo)} contests '
                  f'(largest field {len(todo[-1][1])} participants) - the long part; '
                  f'resumable, cached forever')
            res = internals.fetch_fields(
                todo, limit=args.exact_limit,
                logfile=os.path.join(outdir, 'fetch_internals.log'))
            print(f"fetched {res['fetched']} histories in {res['elapsed_s']:.0f}s "
                  f"({res['gone']} gone/unresolvable)")
            for cid, s in res['per_contest'].items():
                print(f"  {cid}: {s['resolved']}/{s['n']} resolved"
                      + ('  COMPLETE' if s['complete'] else '  incomplete (re-run to continue)'))
            for i, r in enumerate(rows):
                if (r.get('graded') and r.get('place') is not None
                        and (r.get('exact') or {}).get('state') != 'complete'):
                    ready, _, _ = internals.exact_ready(r['contestId'])
                    if ready:
                        rec = state.compute_record(r['contestId'], args.handle,
                                                   field_add=args.field_add,
                                                   do_calibrate=not args.no_calibrate,
                                                   max_cal=args.max_cal)
                        rec['date_ts'] = r['date_ts']
                        rec['date'] = r['date']
                        rec['n_subs'] = r['n_subs']
                        rows[i] = rec
                        st['rows'][str(r['contestId'])] = rec
                        v = (rec.get('exact') or {}).get('validation') or {}
                        print(f"  contest {r['contestId']}: upgraded to exact"
                              + (f" (validation: {v.get('exact_pct')}% exact of {v.get('n')})"
                                 if v else ''))
            state.save_state(st_path, st)
            print()
            print('---- final pass: exact where available ----')
            finalize(rows, args, outdir)
    else:
        finalize(rows, args, outdir)


if __name__ == '__main__':
    main()
