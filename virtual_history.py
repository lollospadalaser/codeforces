#!/usr/bin/env python3
"""All virtual contests of a handle since a date -> performance / rating series + plots.

Usage:
  virtual_history.py [--handle H] [--since YYYY-MM-DD] [--start N]
                     [--refresh] [--force] [--exact [--exact-limit N]]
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

--exact: everything happens in one command. First the fast pass runs and the
fast rating + plots are printed/written immediately. Then the missing
k-histories of every graded contest's field are fetched (the long part: hours
for big fields, resumable, permanently cached). Contests whose k-table
completed are recomputed with true internal ratings, the plots/CSV are
rewritten with the exact values (the fast curve stays as a dashed overlay)
and the fast-vs-exact difference is printed. Without --exact the run stays
fully fast; exact numbers appear automatically once a contest's k-table is
complete (fetch_internals.py builds them in the background).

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
from cflib import api, bands, internals, plotting, state  # noqa: E402


def tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('Europe/Zurich')
    except Exception:
        return None


def fmt_dt(ts):
    return datetime.datetime.fromtimestamp(ts, tz=tz()).strftime('%Y-%m-%d %H:%M')


def report_row(rec):
    return {kk: vv for kk, vv in rec.items() if kk != 'need_lut'}


def finalize(rows, args, outdir):
    """Render table/CSV/JSON/plots for the current row contents.

    Called once per run, or twice with --exact: a fast preview before the long
    fetch and the final pass (exact where available) after it.
    """
    start, chain_rows = state.chain(rows, start=args.start)
    chain_ids = {id(r) for r in chain_rows}
    ungraded = [r for r in rows if id(r) not in chain_ids]

    # parallel chain over the fast approximations (for the diff display)
    start_f = None
    fast_by_cid = {}
    chain_f = []
    if any(r.get('fast') for r in rows):
        def _fast_view(r):
            m = dict(r)  # ALWAYS a copy: chains mutate the rows they walk
            f = r.get('fast')
            if f:
                m.update({'performance': f['performance'], 'need_lut': f['need_lut'],
                          'inc1': f['inc1'], 'inc2': f['inc2'],
                          'offset': f.get('offset') or 0.0})
            return m
        start_f, chain_f = state.chain([_fast_view(r) for r in rows], start=args.start)
        fast_by_cid = {r['contestId']: r for r in chain_f}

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
                     'performance_fast', 'delta_fast', 'rating_after_fast'])
        for r in rows:
            fr = fast_by_cid.get(r.get('contestId'))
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
                         (fr.get('performance') if fr else ''),
                         (fr.get('delta_sim') if fr else ''),
                         (fr.get('rating_after') if fr else '')])
    json_path = os.path.join(outdir, 'virtual_history.json')
    with open(json_path, 'w') as fh:
        json.dump({'handle': args.handle, 'since': args.since,
                   'rows': [report_row(r) for r in rows], 'start': start},
                  fh, indent=2, default=str)

    perf_series = [{'date': r['date_ts'], 'value': r['performance'],
                    'label': str(r['contestId'])} for r in chain_rows]
    rating_series = []
    if chain_rows:
        rating_series.append({'date': chain_rows[0]['date_ts'] - 1, 'value': start,
                              'label': 'start'})
        for r in chain_rows:
            if not r.get('rated', True):
                continue  # outside the round's rated range: no rating point
            rating_series.append({'date': r['date_ts'], 'value': r['rating_after'],
                                  'label': str(r['contestId'])})

    # dashed "approx (fast)" overlays: the full fast-only chain over all points
    perf_extra = rating_extra = None
    if chain_f and chain_rows:
        perf_extra = [{'date': r['date_ts'], 'value': r['performance']}
                      for r in chain_f]
        rating_extra = ([{'date': chain_f[0]['date_ts'] - 1, 'value': start_f}]
                        if start_f is not None else [])
        rating_extra += [{'date': r['date_ts'], 'value': r['rating_after']}
                         for r in chain_f
                         if r.get('rated', True) and r.get('rating_after') is not None]

    if not args.no_plots:
        p1 = os.path.join(outdir, 'history_performance.png')
        ok1 = plotting.series_png(perf_series, p1, f'Virtual-contest performance '
                                  f'({args.handle})', 'zero-move performance rating',
                                  extra=perf_extra)
        p2 = os.path.join(outdir, 'history_rating.png')
        ok2 = plotting.series_png(rating_series, p2, f'Simulated rating trajectory '
                                  f'({args.handle})', 'rating (internal scale)',
                                  extra=rating_extra)
        print(f'png: {p1} ({ok1}) ; {p2} ({ok2})')
    html_path = plotting.report_html(
        [('Performance (zero-move rating) per virtual contest', perf_series, perf_extra),
         ('Simulated rating trajectory (start = %s)' %
          (f'{start:.0f}' if start is not None else 'n/a'), rating_series, rating_extra)],
        os.path.join(outdir, 'history.html'),
        f'Codeforces virtual contests - {args.handle}')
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
        if r.get('delta_sim') is None:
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
            print(f"  {r['contestId']}: rated range {bands.fmt_band((lo, hi))}, "
                  f"your simulated rating {r['rating_before']:.0f}{would}")
    if chain_rows:
        print()
        print(f"simulated rating after the last virtual: {chain_rows[-1]['rating_after']:.0f}"
              f"  (chain start {start:.0f}; this is the base used by suggest_problems.py)")
    if fast_by_cid:
        n_exact = sum(1 for r in chain_rows
                      if (r.get('exact') or {}).get('state') == 'complete')
        print()
        print(f'fast (approx field + calibration) vs exact (real internal ratings) '
              f'- {n_exact}/{len(chain_rows)} graded contests exact:')
        for r in chain_rows:
            if not r.get('fast'):
                continue
            fr = fast_by_cid.get(r['contestId'])
            if not fr or fr.get('delta_sim') is None:
                continue
            fd = f"{fr['delta_sim']:+d}" if fr.get('rated', True) else 'unrated'
            ed = f"{r['delta_sim']:+d}" if r.get('rated', True) else 'unrated'
            print(f"  {r['contestId']}: perf {r['fast']['performance']} -> {r['performance']}"
                  f" | delta {fd} -> {ed}"
                  f" | rating {fr['rating_after']:.0f} -> {r['rating_after']:.0f}")
        if chain_f:
            print(f"  final rating: fast {chain_f[-1]['rating_after']:.0f} -> "
                  f"exact {chain_rows[-1]['rating_after']:.0f}")
    partial = [r for r in rows if (r.get('exact') or {}).get('state') == 'partial']
    if partial:
        print()
        print('exact mode in progress (k-histories fetched so far):')
        for r in partial:
            e = r['exact']
            pct = 100.0 * e['resolved'] / max(1, e['n_participants'])
            print(f"  {r['contestId']}: {e['resolved']}/{e['n_participants']} resolved "
                  f"({pct:.1f}%) - run virtual_history.py --exact (or fetch_internals.py "
                  f"--contest {r['contestId']}) to continue")
    if ungraded:
        print()
        print('excluded from the series (unrated/gym, no rating data):')
        for r in ungraded:
            print(f"  {r['contestId']} {r['name']} ({r['date'][:10]})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--since', default=None, help='YYYY-MM-DD (inclusive)')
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
                    help='fast pass only: skip the exact k-history fetch '
                         '(no long downloads; results stay approximate)')
    ap.add_argument('--exact', action='store_true',
                    help='(kept for compatibility; the exact flow is the default)')
    ap.add_argument('--exact-limit', type=int, default=None,
                    help='cap k-history fetches per run (re-run to continue)')
    args = ap.parse_args()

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
        # recompute if missing, forced, a recent contest that had no rating
        # data yet (published later), or a cached approx whose k-table has
        # since completed (auto-upgrade to exact)
        recent_pending = (rec is not None and not rec.get('graded')
                          and v['start_ts'] + 86400 > now)
        need_upgrade = False
        if (rec is not None and rec.get('graded')
                and (rec.get('exact') or {}).get('state') != 'complete'):
            ready, _, _ = internals.exact_ready(cid)
            need_upgrade = ready
        stale_cal = bool(args.no_calibrate and rec is not None
                         and (rec.get('offset') or rec.get('cal_n')))
        if rec is None or args.force or recent_pending or need_upgrade or stale_cal:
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

    # exact mode (default): fast preview first, then fetch the k-histories of
    # graded contests still approximated, upgrade whatever became complete,
    # and let the final finalize() pass write the exact outputs + difference.
    if not args.fast:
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
