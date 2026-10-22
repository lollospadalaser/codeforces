#!/usr/bin/env python3
"""Heavy benchmark: predicted rating delta vs the delta Codeforces actually gave.

For each contest it samples established participants (oldRating >= 1400, so the
displayed rating IS the internal one and the official delta IS exact ground
truth), predicts their delta with every configured pipeline variant, and reports
MAE / median error / bias per variant, per division and per era.

Usage:
    bench.py                        # his contests + 10 random Div1/Div2/Div3
    bench.py --contests his         # only the contests he virtually took part in
    bench.py --contests 1397 1305   # explicit contests
    bench.py --n-users 50
    bench.py --variants raw_pure fast_window exact_window
    bench.py --out out/bench        # -> out/bench.jsonl + out/bench_summary.json

Design notes
------------
* Ground truth needs no API call: for an established participant the official
  internal delta is newRating - oldRating (no promotion pending at k >= 6).
* Field modes: 'fast' (displayed), 'fast150' (displayed + 150 under 1400),
  'exact' (true internals from the contest's k-table; skipped when incomplete).
* Corrections estimate the residual r = d_true - d_model over ground-truth
  participants; VARIANTS is a registry, so a new idea is one entry.
"""
import argparse
import bisect
import json
import math
import os
import random
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cflib import api, eras, internals, rating, state  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, 'out')
SEED = 20261021
WINDOWS = (1, 5, 20, 50, 200, 1000)


# --------------------------------------------------------------------------- #
# contest selection
# --------------------------------------------------------------------------- #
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


def his_contests(handle='lollospadalaser'):
    try:
        with open(state.state_path(OUTDIR, handle)) as fh:
            st = json.load(fh)
    except OSError:
        return []
    return sorted({int(r['contestId']) for r in st['rows'].values()
                   if r.get('graded') and r.get('contestId')})


def pick_contests(args):
    if args.contests and args.contests[0] not in ('auto', 'his'):
        return [(int(c), 'explicit') for c in args.contests]
    if args.contests and args.contests[0] == 'his':
        return [(c, 'his') for c in his_contests()]
    chosen = [(c, 'his') for c in his_contests()]
    by_div = {}
    for c in api.contest_list() or []:
        if c.get('phase') != 'FINISHED' or c.get('id') is None:
            continue
        if '(Div.' not in (c.get('name') or ''):
            continue
        by_div.setdefault(division_of(c['name']), []).append(c)
    rng = random.Random(SEED)
    for div, want in (('div1', 10), ('div2', 10), ('div3', 10)):
        pool = [c for c in sorted(by_div.get(div, []), key=lambda c: c['id'])
                if (args.min_id is None or c['id'] >= args.min_id)
                and (args.max_id is None or c['id'] <= args.max_id)]
        chosen += [(c['id'], div) for c in rng.sample(pool, min(want, len(pool)))]
    seen, uniq = set(), []
    for cid, tag in chosen:
        if cid not in seen:
            seen.add(cid)
            uniq.append((cid, tag))
    return uniq


# --------------------------------------------------------------------------- #
# field construction + residual table
# --------------------------------------------------------------------------- #
def build_field(rc, mode, fa=0.0, ktable=None, era=None):
    """mode: 'fast' | 'fast50' | 'fast80' | 'fast150' | 'exact' | 'pre2016'.
    'fast'/'exact' follow the contest's own era (cflib.eras); 'pre2016' forces
    the self-inclusion variant for comparison."""
    era = era or dict(name='v2b', divisor=2, self_excluded=True, style='v2', supported=True)
    self_excluded = False if mode == 'pre2016' else era['self_excluded']
    divisor = era['divisor']
    style = era['style']
    if mode == 'exact':
        if ktable is None or not internals.ktable_complete(rc, ktable):
            return None
        rows, _ = internals.exact_rows(rc, ktable, fa)
    else:
        rows = rating.internals_from_ratingchanges(rc, field_add=fa)
    # the official pipeline ranks participants by the LAST member of each tie run
    # ([1,2,2,2,5] -> [1,4,4,4,5]); need_for() must be fed those ranks, not the
    # competition ranks from contest.ratingChanges.
    rows = rating.lastmember_ranks(rows)
    ctx = rating.build_ctx(rows)
    deltas, info = rating._pipeline(rows, ctx, self_excluded=self_excluded,
                                    divisor=divisor, style=style)
    return rows, deltas, info, ctx


class Mode:
    """One field mode: the delta model plus the residual table it implies."""

    def __init__(self, mode, built, rc, sc, ktable=None, era=None):
        rows, _deltas, info, ctx = built
        self.mode = mode
        self.ktable = ktable
        era = era or dict(divisor=2, self_excluded=True, style='v2')
        self.self_excluded = False if mode == 'pre2016' else era['self_excluded']
        self.divisor = era['divisor']
        self.style = era['style']
        self.info = info
        self.ctx = ctx
        self.inc = info['inc1'] + info['inc2']
        self.rank = {r['handle']: r['rank'] for r in rows}
        self.internal = {r['handle']: r['internal'] for r in rows}
        # residual table over established, scored participants (exact truth)
        self.res = {}
        self.res_all_peers = {}
        for e in rc:
            h, old = e['handle'], e['oldRating']
            if h not in self.rank or sc.get(h, (None,))[0] is None:
                continue
            d_true = e['newRating'] - old
            model = self._delta(self.internal[h], self.rank[h])
            if old >= 1400:
                self.res[h] = d_true - model          # ground truth, no API needed
            # production-style set: with a resolved k the INTERNAL truth is known
            # even for sub-1400 accounts (d_pub - promotion), so their residual
            # can be used for calibration too - this is what gather_same_score does
            if self.ktable is not None:
                k = internals.resolve_k(e, self.ktable)
                if k is not None:
                    self.res_all_peers[h] = d_true - rating.PROMO.get(k + 1, 0) - model
        self.res_all = sorted((sc[h][0], r) for h, r in self.res.items())
        self.res_every = sorted((sc[h][0], r) for h, r in self.res_all_peers.items())
        self.res_scores = [p[0] for p in self.res_all]
        self.res_rating = sorted((self.internal[h], r) for h, r in self.res.items())
        self.res_ratings = [p[0] for p in self.res_rating]
        self.res_places = sorted((self.rank[h], r) for h, r in self.res.items())
        self.res_place_keys = [p[0] for p in self.res_places]
        self.n_participants = max(self.rank.values()) if self.rank else 0
        self.global_median = statistics.median(list(self.res.values())) if self.res else 0.0

    def _delta(self, own, place):
        need = rating.need_for(self.ctx, own, place, self.self_excluded)
        return rating.trunc_div(int(round(need)) - int(round(own)), self.divisor) + self.inc


def window_residual(peers, scores, score, windows=WINDOWS, min_n=20):
    """Median residual of the closest same-score peers (first window with >= min_n)."""
    if score is None:
        return None, 0
    for w in windows:
        lo = bisect.bisect_left(scores, score - w)
        hi = bisect.bisect_right(scores, score + w)
        block = peers[lo:hi]
        if len(block) >= min_n:
            return statistics.median([b[1] for b in block]), len(block)
    return None, 0


# --------------------------------------------------------------------------- #
# estimators: name -> fn(mode, handle, score) -> offset
# --------------------------------------------------------------------------- #
def est_pure(m, h, score):
    return 0.0


def est_global(m, h, score):
    return m.global_median


def est_window(m, h, score):
    peers, scores = m.res_all, m.res_scores
    val, n = window_residual(peers, scores, score)
    return val if val is not None else m.global_median


def est_window_wide(m, h, score):
    peers, scores = m.res_all, m.res_scores
    val, n = window_residual(peers, scores, score, windows=(200, 1000))
    return val if val is not None else m.global_median


def est_window_all(m, h, score):
    """Same-score window over EVERY resolvable participant (established truth or
    k-resolved internal truth) - the production estimator."""
    peers = m.res_every or m.res_all
    scores = [p[0] for p in peers]
    val, n = window_residual(peers, scores, score, windows=WINDOWS, min_n=20)
    if val is not None:
        return val
    return statistics.median([p[1] for p in peers]) if peers else 0.0


def est_window_narrow(m, h, score):
    peers, scores = m.res_all, m.res_scores
    val, n = window_residual(peers, scores, score, windows=(1, 5, 20), min_n=10)
    return val if val is not None else m.global_median


def _rating_window(m, rating, window):
    lo = bisect.bisect_left(m.res_ratings, rating - window)
    hi = bisect.bisect_right(m.res_ratings, rating + window)
    return m.res_rating[lo:hi]


def est_rating_local(m, h, score):
    """Residual as a function of the target's own rating (the bias is smooth in
    rating, and 1400-1600 differs from 1800+ by several points)."""
    rating = m.internal[h]
    for w in (100, 200, 400):
        block = _rating_window(m, rating, w)
        if len(block) >= 30:
            return statistics.median([b[1] for b in block])
    return m.global_median


def est_2d(m, h, score):
    """Local median in (rating, place): the residual depends on both."""
    rating, place = m.internal[h], m.rank[h]
    for rw, pw in ((100, 0.05), (200, 0.10), (400, 0.25)):
        lo = bisect.bisect_left(m.res_ratings, rating - rw)
        hi = bisect.bisect_right(m.res_ratings, rating + rw)
        band = {ph for ph, _ in m.res_rating[lo:hi]}
        span = max(20.0, pw * m.n_participants)
        vals = [r for p, r in m.res.items() if p in band and abs(m.rank[p] - place) <= span]
        if len(vals) >= 30:
            return statistics.median(vals)
    return est_rating_local(m, h, score)


def _fit_regression(m):
    """Residual ~ a + b*ln(place) + c*(rating/1000), fitted on the whole
    ground-truth table. Captures the place/rating structure that a same-score
    window misses when peers are sparse (bottom of the standings)."""
    if getattr(m, '_reg', None) is not None:
        return m._reg
    xs = [(1.0, math.log(m.rank[h] + 1.0), m.internal[h] / 1000.0) for h in m.res]
    ys = [m.res[h] for h in m.res]
    n, k = len(ys), 3
    if n < 30:
        m._reg = None
        return None
    M = [[sum(x[a] * x[b] for x in xs) for b in range(k)] for a in range(k)]
    v = [sum(x[a] * y for x, y in zip(xs, ys)) for a in range(k)]
    # gaussian elimination with a small ridge term for stability
    for i in range(k):
        M[i][i] += 1e-9
    for i in range(k):
        piv = M[i][i]
        if abs(piv) < 1e-12:
            m._reg = None
            return None
        for j in range(i, k):
            M[i][j] /= piv
        v[i] /= piv
        for r in range(k):
            if r != i and M[r][i]:
                f = M[r][i]
                for j in range(i, k):
                    M[r][j] -= f * M[i][j]
                v[r] -= f * v[i]
    m._reg = v
    return v


def est_reg(m, h, score):
    coef = _fit_regression(m)
    if coef is None:
        return m.global_median
    a, b, c = coef
    return a + b * math.log(m.rank[h] + 1.0) + c * (m.internal[h] / 1000.0)


def est_window_fallback(m, h, score):
    """Same-score window; when it is too sparse, fall back to the rating-local
    median, then to the field-wide median."""
    peers, scores = m.res_all, m.res_scores
    val, n = window_residual(peers, scores, score, windows=WINDOWS, min_n=20)
    if val is not None:
        return val
    return est_rating_local(m, h, score)


def est_blend(m, h, score):
    """Average of the same-score window and the regression (they fail in
    different places: the window at sparse scores, the regression elsewhere)."""
    w = est_window_fallback(m, h, score)
    r = est_reg(m, h, score)
    return 0.5 * (w + r)


VARIANTS = {
    'raw_pure':        ('fast', est_pure),
    'fast_global':     ('fast', est_global),
    'fast_window':     ('fast', est_window),
    'fast_window_wide': ('fast', est_window_wide),
    'fast_window_narrow': ('fast', est_window_narrow),
    'fast_rating_local': ('fast', est_rating_local),
    'fast_2d':         ('fast', est_2d),
    'fast_reg':        ('fast', est_reg),
    'fast_window_fb':  ('fast', est_window_fallback),
    'fast_blend':      ('fast', est_blend),
    'fast50_pure':     ('fast50', est_pure),
    'fast80_pure':     ('fast80', est_pure),
    'fast150_pure':    ('fast150', est_pure),
    'fast150_window':  ('fast150', est_window),
    'exact_pure':      ('exact', est_pure),
    'exact_global':    ('exact', est_global),
    'exact_window':    ('exact', est_window),
    'exact_window_narrow': ('exact', est_window_narrow),
    'pre2016_pure':    ('pre2016', est_pure),
    'pre2016_window':  ('pre2016', est_window),
    'exact_reg':       ('exact', est_reg),
    'exact_window_fb': ('exact', est_window_fallback),
    'fast_window_all': ('fast', est_window_all),
    'exact_window_all': ('exact', est_window_all),
}


# --------------------------------------------------------------------------- #
def run_contest(cid, tag, n_users, variants, rng, verbose=True):
    rc = api.rating_changes(cid)
    if not rc:
        return None
    meta = api.contest_meta(cid) or {}
    standings = api.contest_standings(cid)
    sc = {}
    for row in (standings or {}).get('rows') or []:
        members = row['party'].get('members') or []
        if len(members) == 1:
            sc[members[0]['handle']] = (row.get('points'), row.get('penalty'))
    ktable = internals.load_ktable(cid)
    ts = meta.get('startTimeSeconds')
    era_str = time.strftime('%Y-%m', time.gmtime(ts)) if ts else '?'
    div = division_of(meta.get('name'))

    modes = {}
    plan = [('fast', 0.0), ('fast50', 50.0), ('fast80', 80.0),
            ('fast150', 150.0), ('exact', 0.0)]
    if era_str < '2016-04':  # the self-inclusion era (pre-April-2016 fix)
        plan.append(('pre2016', 0.0))
    era = eras.era_for(cid, ts)
    for need, fa in plan:
        built = build_field(rc, need, fa, ktable, era)
        if built is None:
            continue
        m = Mode(need, built, rc, sc, ktable, era)
        m.res_scores = [p[0] for p in m.res_all]
        modes[need] = m
    if 'fast' not in modes or not modes['fast'].res:
        return None

    base = modes['fast']
    targets = [e for e in rc
               if e['oldRating'] >= 1400 and e['handle'] in base.res
               and sc.get(e['handle'], (None,))[0] is not None]
    if len(targets) < 10:
        return None
    sample = rng.sample(targets, min(n_users, len(targets)))

    rows_out = []
    for e in sample:
        h = e['handle']
        rec = {'contest': cid, 'handle': h, 'rank': base.rank[h],
               'rating': e['oldRating'], 'score': sc[h][0], 'era': era_str,
               'div': div, 'tag': tag, 'd_true': e['newRating'] - e['oldRating']}
        for name in variants:
            mode, est = VARIANTS[name]
            m = modes.get(mode)
            if m is None or h not in m.internal:
                continue
            d_model = m._delta(m.internal[h], m.rank[h])
            off = est(m, h, rec['score'])
            rec[name] = d_model + int(round(off or 0.0))
        rows_out.append(rec)
    if verbose:
        bits = []
        for name in variants:
            errs = [abs(x[name] - x['d_true']) for x in rows_out if name in x]
            if errs:
                bits.append(f'{name}={statistics.mean(errs):.1f}')
        print(f'[{cid:>5}] {div:<9} {era_str} n={len(rows_out):>3} modes={"+".join(modes)} '
              + ' '.join(bits), flush=True)
    return rows_out


# --------------------------------------------------------------------------- #
def summarise(all_rows, variants, group=None):
    def rows_for(pred):
        return [x for x in all_rows if pred(x)]

    out = {}
    for name in variants:
        errs = [x[name] - x['d_true'] for x in all_rows if name in x]
        if not errs:
            continue
        a = [abs(e) for e in errs]
        out[name] = {'n': len(errs), 'mae': statistics.mean(a),
                     'median': statistics.median(errs),
                     'bias': statistics.mean(errs),
                     'p90': sorted(a)[int(0.9 * (len(a) - 1))]}
    return out


def print_table(stats, title):
    print(f'\n--- {title} ---')
    print(f'{"variant":<22} {"n":>6} {"MAE":>6} {"median":>7} {"bias":>7} {"p90":>5}')
    for name, s in sorted(stats.items(), key=lambda kv: kv[1]['mae']):
        print(f'{name:<22} {s["n"]:>6} {s["mae"]:>6.2f} {s["median"]:>+7.1f} '
              f'{s["bias"]:>+7.2f} {s["p90"]:>5}')


def print_paired(all_rows, variants, baseline='fast_window'):
    """Same-targets comparison: every variant vs the baseline, only on the rows
    where both exist (otherwise n differs and the MAE isn't comparable)."""
    base = [x for x in all_rows if baseline in x]
    if not base:
        return
    print(f'\n--- paired vs {baseline} (identical targets) ---')
    print(f'{"variant":<22} {"n":>6} {"its MAE":>9} {"base MAE":>9} {"winner":>8}')
    for name in variants:
        if name == baseline:
            continue
        sub = [x for x in base if name in x]
        if len(sub) < 20:
            continue
        a = statistics.mean(abs(x[name] - x['d_true']) for x in sub)
        b = statistics.mean(abs(x[baseline] - x['d_true']) for x in sub)
        print(f'{name:<22} {len(sub):>6} {a:>9.2f} {b:>9.2f} '
              f'{"this" if a < b else baseline:>8}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--contests', nargs='*', default=['auto'],
                    help="'auto' (his + random div1/2/3), 'his', or explicit ids")
    ap.add_argument('--n-users', type=int, default=50)
    ap.add_argument('--variants', nargs='*', default=list(VARIANTS))
    ap.add_argument('--min-id', type=int, default=1100)
    ap.add_argument('--max-id', type=int, default=None)
    ap.add_argument('--out', default=os.path.join(OUTDIR, 'bench'))
    args = ap.parse_args()

    unknown = [v for v in args.variants if v not in VARIANTS]
    if unknown:
        sys.exit(f'unknown variants: {unknown}\nknown: {list(VARIANTS)}')
    rng = random.Random(SEED)
    chosen = pick_contests(args)
    print(f'{len(chosen)} contests: ' + ', '.join(f'{c}({t})' for c, t in chosen), flush=True)

    all_rows, failed = [], []
    t0 = time.time()
    for cid, tag in chosen:
        try:
            rows = run_contest(cid, tag, args.n_users, args.variants, rng)
        except Exception as exc:  # noqa: BLE001 - keep the benchmark going
            print(f'[{cid}] FAILED: {type(exc).__name__}: {exc}', flush=True)
            failed.append({'contest': cid, 'error': f'{type(exc).__name__}: {exc}'})
            continue
        if rows:
            all_rows += rows
        else:
            failed.append({'contest': cid, 'error': 'no usable field/targets'})

    if not all_rows:
        sys.exit('no results')
    stats = summarise(all_rows, args.variants)
    print_table(stats, f'all contests ({len(all_rows)} targets, {time.time()-t0:.0f}s)')
    print_paired(all_rows, args.variants)
    # era split: the 2015/2016 regime change and the 2020 new-account change
    for label, pred in (('era >= 2020-06 (new-account scheme)', lambda x: x['era'] >= '2020-06'),
                        ('era 2016-05 .. 2020-05', lambda x: '2016-05' <= x['era'] < '2020-06'),
                        ('era < 2016-05 (old system)', lambda x: x['era'] < '2016-05')):
        sub = [x for x in all_rows if pred(x)]
        if sub:
            print_table(summarise(sub, args.variants), f'{label}  ({len(sub)} targets)')
    for div in ('div1', 'div2', 'div3', 'div4', 'edu', 'combined', 'other', 'explicit', 'his'):
        sub = [x for x in all_rows if x['div'] == div or x['tag'] == div]
        if sub:
            print_table(summarise(sub, args.variants), f'{div} ({len(sub)} targets)')

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out + '.jsonl', 'w') as fh:
        for r in all_rows:
            fh.write(json.dumps(r) + '\n')
    with open(args.out + '_summary.json', 'w') as fh:
        json.dump({'contests': chosen, 'n_targets': len(all_rows), 'seed': SEED,
                   'variants': stats, 'failed': failed}, fh, indent=1)
    print(f'\nrows -> {args.out}.jsonl   summary -> {args.out}_summary.json')
    if failed:
        print(f'{len(failed)} contest(s) skipped: ' + ', '.join(str(f["contest"]) for f in failed))


if __name__ == '__main__':
    main()
