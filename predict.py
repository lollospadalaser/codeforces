#!/usr/bin/env python3
"""Predict the rating change / performance of a virtual contest participation
with the official Codeforces rating algorithm.

Usage:
  predict.py CONTEST_ID [--handle H] [--rating N] [--refresh] [--json]

How it works: the virtual result (solved/penalty or score) is extracted from
contest.status (virtual rows never appear in the standings), placed at the
would-be rank inside the official rated field, and the published algorithm is
executed (cflib.rating — a faithful port validated at 100% against official
ratingChanges data). A small calibration against real same-score participants
of the same contest corrects the residual bias caused by data the public API
does not expose (the 2020 new-account promotion scheme).

Results are kept per user in out/users/<handle>.json: re-running a known
contest is instant; --refresh recomputes.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import bands, internals, rating, state  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, 'out')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('contest_id', type=int)
    ap.add_argument('--handle', default='lollospadalaser')
    ap.add_argument('--rating', type=float, default=None,
                    help='internal rating to use (default: derived from your account)')
    ap.add_argument('--field-add', type=float, default=0.0,
                    help='heuristic internal-rating bump for unknown sub-1400 accounts')
    ap.add_argument('--no-calibrate', action='store_true',
                    help='skip the same-score ground-truth calibration')
    ap.add_argument('--max-cal', type=int, default=120,
                    help='max same-score participants sampled for calibration')
    ap.add_argument('--refresh', action='store_true',
                    help='ignore cached user data and recompute this contest')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    cid = args.contest_id
    st_path = state.state_path(OUTDIR, args.handle)
    st = state.load_state(st_path)
    rec = st['rows'].get(str(cid))
    fresh = False
    # --no-calibrate must also invalidate a cached record computed WITH the
    # calibration, otherwise the flag silently does nothing on cached contests.
    stale_cal = bool(args.no_calibrate and rec is not None
                     and (rec.get('offset') or rec.get('cal_n')))
    if rec is None or args.refresh or stale_cal:
        rec = state.compute_record(cid, args.handle, field_add=args.field_add,
                                   do_calibrate=not args.no_calibrate,
                                   max_cal=args.max_cal)
        st['rows'][str(cid)] = rec
        st['handle'] = args.handle
        state.save_state(st_path, st)
        fresh = True
    # auto-upgrade: if the k-table of this contest has since been completed
    # (fetch_internals.py / virtual_history.py --exact), recompute with the
    # exact field without being asked
    if (rec is not None and rec.get('graded')
            and rec.get('place') is not None
            and (rec.get('exact') or {}).get('state') != 'complete'):
        ready, _, _ = internals.exact_ready(cid)
        if ready:
            rec = state.compute_record(cid, args.handle, field_add=args.field_add,
                                       do_calibrate=not args.no_calibrate,
                                       max_cal=args.max_cal)
            st['rows'][str(cid)] = rec
            st['handle'] = args.handle
            state.save_state(st_path, st)
            fresh = True

    name = rec.get('name', f'contest {cid}')
    if not rec.get('graded'):
        if rec.get('api_error'):
            print(f'"{name}" ({cid}): Codeforces unreachable and nothing cached for this '
                  f'contest — retry when the API is back.')
            sys.exit(3)
        print(f'"{name}" ({cid}): no rating data — this contest is unrated (gym/mirror).')
        print('A rating-change simulation is impossible for unrated contests.')
        if rec.get('solved') is not None:
            extra = (f', penalty {rec["penalty"]}' if rec.get('penalty') is not None
                     else (f', score {rec["score"]}' if rec.get('score') is not None else ''))
            print(f'Your virtual result: solved {rec["solved"]}{extra}')
        sys.exit(0)
    if rec.get('solved') is None:
        print(f'"{name}" ({cid}): no VIRTUAL participation found for {args.handle}.')
        sys.exit(2)

    internal, display, k, how = state.account_internal(args.handle, args.rating, args.refresh)
    if args.rating is None and display == 0 and k == 0:
        # never-rated account: no real rating exists; use the virtual-history
        # simulation value when available
        _, ch_rows = state.chain(list(st['rows'].values()))
        if ch_rows:
            internal = ch_rows[-1]['rating_after']
            how = ('auto (never-rated account -> virtual-history simulation; '
                   'run virtual_history.py to update)')
    perf = rec.get('performance')
    perf_raw = rec.get('performance_raw')
    delta_cal = state.delta_from_record(rec, internal)
    raw_delta = delta_cal - int(round(rec.get('offset') or 0.0))

    out = {
        'contestId': cid, 'contestName': name, 'handle': args.handle,
        'internal_rating': internal, 'display_rating': display,
        'rated_contests': k, 'rating_source': how, 'cached': not fresh,
        'record': {kk: vv for kk, vv in rec.items() if kk != 'need_lut'},
        'prediction': {
            'performance': perf, 'performance_raw': perf_raw,
            'delta_at_internal': delta_cal, 'delta_raw': raw_delta,
        },
    }
    if args.json:
        print(json.dumps(out, indent=2, default=str))
        return

    if rec['style'] == 'ICPC':
        res_line = (f"solved {rec['solved']} ({','.join(rec.get('solved_list') or [])}), "
                    f"penalty {rec['penalty']}")
    else:
        res_line = f"score {rec['score']}"
        if rec.get('score_details'):
            per = ', '.join(f"{d['problem']}:{d['points']}" for d in rec['score_details']
                            if d.get('points'))
            res_line += f"  [{per}]"
    date_s = state.fmt_dt(rec['virtual_start_ts']) if rec.get('virtual_start_ts') else '?'
    print(f"== {name} (contest {cid}) =={'' if fresh else '   [cached result]'}")
    print(f"your virtual result : {res_line}   (virtual run start {date_s})")
    if rec.get('place') is not None:
        print(f"would-be place       : #{int(round(rec['place']))} among rated participants "
              f"({rec['place_method']}; standings coverage {rec['coverage']:.0%})")
    print(f"rating used          : {internal:.0f} (displayed {display}, {k} rated contest(s); {how})")
    era = rec.get('era') or {}
    if era:
        print(f"rating formula era   : {era['name']} (/{era['divisor']}, self "
              f"{'excluded' if era['self_excluded'] else 'included'}, {era['style']})")
        if not era.get('supported'):
            print(f"  !! {era.get('note')} -- numbers below are the closest era's, "
                  f"not what Codeforces actually did")
    _lo, _hi = bands.rated_band(cid)
    if _lo or _hi is not None:
        _ok = (internal >= (_lo or 0)) and (_hi is None or internal < _hi)
        print(f"rated for you        : {'yes' if _ok else 'NO'}  "
              f"(round range {bands.fmt_band((_lo, _hi))})")
    print()
    print("OFFICIAL-FORMULA PREDICTION:")
    print(f"  performance (rating with ~0 change) : {perf}"
          + (f"   [raw {perf_raw}]" if perf != perf_raw else ""))
    print(f"  rating change at {internal:.0f}            : {delta_cal:+d}"
          + (f"   [raw {raw_delta:+d}]" if delta_cal != raw_delta else "")
          + f"   (inc1={rec['inc1']}, inc2={rec['inc2']})")
    ex = rec.get('exact') or {}
    if ex.get('state') == 'complete':
        v = ex.get('validation') or {}
        vtxt = ''
        if v:
            med = v.get('median') or 0
            vtxt = (f"; validation on {v['n']} participants: {v['exact_pct']}% exact, "
                    f"{v['within1_pct']}% within +-1, median {med:+.0f}")
        print(f"  field                : exact internal ratings "
              f"({ex['n_participants']} participants resolved{vtxt})")
        f_ = rec.get('fast')
        fl = rec.get('field') or {}
        if fl:
            qf, qe = fl.get('mae_fast'), fl.get('mae_exact')
            qtxt = (f" (established-user MAE: exact {qe:.1f} vs approx {qf:.1f})"
                    if qf is not None and qe is not None else '')
            print(f"  field chosen         : {fl.get('chosen')}{qtxt}")
        if f_:
            d_alt = state.delta_from_record(rec, internal, source='fast')
            dtxt = (f" | delta {d_alt:+d} -> {delta_cal:+d}") if d_alt is not None else ''
            print(f"  other field          : perf {f_['performance']} -> {perf}{dtxt}")
    elif ex.get('state') == 'partial':
        print(f"  field                : approx for now (exact k-fetch at "
              f"{ex['resolved']}/{ex['n_participants']}; run fetch_internals.py "
              f"--contest {cid} to continue)")
    if not (rec.get('era') or {}).get('supported', True):
        print("  caveat               : this round predates the published algorithm; the "
              "estimate is indicative only")
    if rec.get('cal_n'):
        band = ''
        if rec.get('cal_p10') is not None and rec.get('cal_p90') is not None:
            band = f"; p10 {rec['cal_p10']:+d} .. p90 {rec['cal_p90']:+d}"
        print(f"  calibration          : {rec['offset']:+.0f} pts from {rec['cal_n']} same-score "
              f"participants (median{band})")
    if k < 6:
        nxt = rating.display_after_round(display, k, delta_cal)
        print(f"  displayed rating would go {display} -> {nxt}"
              f" (includes a +{rating.PROMO.get(k + 1, 0)} promotion)")
    print()
    print("note: performance = the rating at which the official formula would leave you")
    print("      unchanged for this exact result + field. Result cached under out/users/ —")
    print("      re-running is instant, --refresh recomputes.")


if __name__ == '__main__':
    main()
