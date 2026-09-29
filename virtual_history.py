#!/usr/bin/env python3
"""All virtual contests of a handle since a date -> performance / rating series + plots.

Usage:
  virtual_history.py [--handle H] [--since YYYY-MM-DD] [--start N]
                     [--refresh] [--force] [--outdir out] [--no-plots]

Series:
  * performance: for every graded virtual, the rating at which the official
    formula would leave the participant unchanged ("zero-move performance").
  * rating-change chain: simulate a rated career over the virtuals in order of
    date; the starting rating defaults to the first contest's performance
    (override with --start). Each next rating = previous + the change the
    official algorithm would give for that virtual result in that field.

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
from cflib import api, plotting, state  # noqa: E402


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
    rows = []
    n_new = 0
    for v in vcs:
        cid = v['contestId']
        rec = st['rows'].get(str(cid))
        # recompute if missing, forced, or a recent contest that had no rating
        # data yet (rating changes may not have been published on the first run)
        recent_pending = (rec is not None and not rec.get('graded')
                          and v['start_ts'] + 86400 > now)
        if rec is None or args.force or recent_pending:
            rec = state.compute_record(cid, args.handle, field_add=args.field_add,
                                       do_calibrate=not args.no_calibrate,
                                       max_cal=args.max_cal)
            n_new += 1
            tag = 'computed'
        else:
            tag = 'cached'
        rec['date_ts'] = v['start_ts']
        rec['date'] = fmt_dt(v['start_ts'])
        rec['n_subs'] = v['n_subs']
        st['rows'][str(cid)] = rec
        perf = rec.get('performance')
        extra = ''
        if tag == 'computed' and perf is not None:
            extra = (f"  perf={perf} raw={rec.get('performance_raw')}"
                     + (f"  calibration={rec.get('offset'):+.0f} (n={rec.get('cal_n')})"
                        if rec.get('cal_n') else ''))
        print(f"[{rec['date']}] {cid} {rec['name'][:52]}  graded={rec.get('graded')} "
              f"[{tag}]{extra}")
        rows.append(rec)
    state.save_state(st_path, st)
    print(f'state: {n_new} computed, {len(rows) - n_new} from cache -> {st_path}')

    start, chain_rows = state.chain(rows, start=args.start)
    chain_ids = {id(r) for r in chain_rows}
    ungraded = [r for r in rows if id(r) not in chain_ids]

    # outputs
    csv_path = os.path.join(outdir, 'virtual_history.csv')
    with open(csv_path, 'w', newline='') as fh:
        wr = csv.writer(fh)
        wr.writerow(['contestId', 'date', 'name', 'type', 'graded', 'style', 'solved',
                     'penalty', 'score', 'place', 'place_method', 'coverage',
                     'performance_zero_move', 'performance_raw', 'perf_need',
                     'cal_median', 'cal_n', 'inc1', 'inc2',
                     'rating_before', 'delta_sim', 'rating_after'])
        for r in rows:
            wr.writerow([r.get('contestId'), r.get('date'), r.get('name'), r.get('type'),
                         r.get('graded'), r.get('style'), r.get('solved'), r.get('penalty'),
                         r.get('score'), r.get('place'), r.get('place_method'), r.get('coverage'),
                         r.get('performance'), r.get('performance_raw'), r.get('performance_need'),
                         r.get('cal_median'), r.get('cal_n'), r.get('inc1'), r.get('inc2'),
                         r.get('rating_before'), r.get('delta_sim'), r.get('rating_after')])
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
            rating_series.append({'date': r['date_ts'], 'value': r['rating_after'],
                                  'label': str(r['contestId'])})

    if not args.no_plots:
        p1 = os.path.join(outdir, 'history_performance.png')
        ok1 = plotting.series_png(perf_series, p1, f'Virtual-contest performance '
                                  f'({args.handle})', 'zero-move performance rating')
        p2 = os.path.join(outdir, 'history_rating.png')
        ok2 = plotting.series_png(rating_series, p2, f'Simulated rating trajectory '
                                  f'({args.handle})', 'rating (internal scale)')
        print(f'png: {p1} ({ok1}) ; {p2} ({ok2})')
    html_path = plotting.report_html(
        [('Performance (zero-move rating) per virtual contest', perf_series),
         ('Simulated rating trajectory (start = %s)' %
          (f'{start:.0f}' if start is not None else 'n/a'), rating_series)],
        os.path.join(outdir, 'history.html'),
        f'Codeforces virtual contests - {args.handle}')
    print(f'csv : {csv_path}')
    print(f'json: {json_path}')
    print(f'html: {html_path}')

    print()
    print(f'{"date":16s} {"contest":26s} {"res":>10s} {"place":>7s} {"perf":>6s} '
          f'{"delta":>6s} {"rating":>7s}')
    for r in rows:
        res = ''
        if r.get('solved') is not None:
            res = f"{r['solved']}sol" + (f"/{r['penalty']}p" if r.get('penalty') is not None else
                                         (f"/{r['score']}pt" if r.get('score') is not None else ''))
        perf = f"{r['performance']:.0f}" if r.get('performance') is not None else '-'
        delta = f"{r['delta_sim']:+d}" if r.get('delta_sim') is not None else '-'
        rat = f"{r['rating_after']:.0f}" if r.get('rating_after') is not None else '-'
        place = f"{int(round(r['place']))}" if r.get('place') is not None else '-'
        print(f"{r['date'][:16]:16s} {str(r['contestId']) + ' ' + r['name'][:20]:26s} "
              f"{res:>10s} {str(place):>7s} {perf:>6s} {delta:>6s} {rat:>7s}   "
              f"{'[unrated]' if not r.get('graded') else ''}")
    if chain_rows:
        print()
        print(f"simulated rating after the last virtual: {chain_rows[-1]['rating_after']:.0f}"
              f"  (chain start {start:.0f}; this is the base used by suggest_problems.py)")
    if ungraded:
        print()
        print('excluded from the series (unrated/gym, no rating data):')
        for r in ungraded:
            print(f"  {r['contestId']} {r['name']} ({r['date'][:10]})")


if __name__ == '__main__':
    main()
