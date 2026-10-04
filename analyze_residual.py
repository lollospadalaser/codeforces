"""Residual analyzer: official internal rating-changes vs our reproduction.

For a contest with a complete k-table, compares the official true internal
delta (displayed delta minus promotions, exact_delta) against models computed
on different field/own-rating conventions, and prints:

  - the residual curve by rank deciles (official - model),
  - residual medians per k (0, 1..5, 6, 7+),
  - the total extra deflation vs the total promotions paid in the round.

Modes:
  exact   - field value = exact internal, own value = exact internal (default)
  dfield  - field = displayed (young), own = exact internal
  display - both displayed (young), i.e. the carrot-style approximation

Usage: .venv/bin/python analyze_residual.py --contest 2247 [--mode exact]
"""
import argparse
import math
import statistics as st
import sys

sys.path.insert(0, '.')
from cflib import api, internals, rating  # noqa: E402

PROMO = rating.PROMO


def pipeline(rows):
    """Same steps as rating._pipeline with an optional separate 'own' value."""
    n = len(rows)
    rows = rating.lastmember_ranks([dict(r) for r in rows])
    ctx = rating.build_ctx(rows)
    per = []
    for r in rows:
        own = int(round(r.get('own', r['internal'])))
        need = rating.need_for(ctx, own, r['rank'])
        per.append([r['handle'], own, rating.trunc_div(need - own, 2), r['rank']])
    per.sort(key=lambda t: (-t[1], t[3]))
    total = sum(t[2] for t in per)
    inc1 = rating.trunc_div(-total, n) - 1
    for t in per:
        t[2] += inc1
    zsc = min(int(4 * math.floor(math.sqrt(n) + 0.5)), n)
    s2 = sum(t[2] for t in per[:zsc])
    inc2 = min(max(rating.trunc_div(-s2, zsc), -10), 0)
    for t in per:
        t[2] += inc2
    return {t[0]: t[2] for t in per}, {'n': n, 'inc1': inc1, 'inc2': inc2}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--contest', type=int, required=True)
    ap.add_argument('--mode', default='exact', choices=['exact', 'dfield', 'display'])
    ap.add_argument('--bins', type=int, default=10)
    args = ap.parse_args()

    cid = args.contest
    rc = api.rating_changes(cid)
    t = internals.load_ktable(cid)
    ready = internals.ktable_complete(rc, t)
    print(f'contest {cid}: n={len(rc)} k-table complete={ready}')
    if not ready:
        print('  (k-table incomplete - results approximate)')

    rows = []
    for e in rc:
        k = internals.resolve_k(e, t)
        old = e['oldRating']
        exact = internals.exact_internal(old, k) if k is not None else None
        disp = 1400.0 if old == 0 else float(old)
        fv = exact if (args.mode != 'display' and exact is not None) else disp
        ov = exact if (args.mode == 'exact' and exact is not None) else disp
        rows.append({'handle': e['handle'], 'rank': e['rank'],
                     'internal': fv, 'own': ov})

    deltas, info = pipeline(rows)
    truth = {s['handle']: s['d_true'] for s in internals.validation_samples(rc, t)}
    res = sorted(((e['rank'], truth[e['handle']] - deltas[e['handle']]))
                 for e in rc if e['handle'] in truth)
    n = len(res)
    curve = [st.median([x for _, x in res[int(n * i / args.bins):int(n * (i + 1) / args.bins)]])
             for i in range(args.bins)]
    print(f'inc1={info["inc1"]} inc2={info["inc2"]}  top_k={min(int(4 * math.floor(math.sqrt(len(rc)) + 0.5)), len(rc))}')
    print('residual by rank percentile (median):')
    for i, v in enumerate(curve):
        pct = int(100 * i / args.bins)
        print(f'  {pct:3d}-{int(100 * (i + 1) / args.bins):3d}%: {v:+6.1f}  ' + '#' * max(0, int(-v * 4)))

    byk = {}
    for e in rc:
        if e['handle'] in truth:
            k = internals.resolve_k(e, t)
            byk.setdefault(min(k, 7), []).append(truth[e['handle']] - deltas[e['handle']])
    print('residual by k: ' + '  '.join(
        f'k={a}:{st.median(v):+.1f}(n={len(v)})' for a, v in sorted(byk.items())))

    extra = sum(truth[e['handle']] - deltas[e['handle']] for e in rc if e['handle'] in truth)
    promos = sum(PROMO.get(internals.resolve_k(e, t) + 1, 0) for e in rc
                 if internals.resolve_k(e, t) is not None and internals.resolve_k(e, t) < 6)
    print(f'extra_total (official - model, internal units) = {extra:+,.0f}  ({extra / len(rc):+.2f}/head)')
    print(f'promotions paid this round = {promos:,}  ({promos / len(rc):+.2f}/head)')
    print(f'median residual overall = {st.median([x for _, x in res]):+.1f}   mean = {st.mean([x for _, x in res]):+.2f}')


if __name__ == '__main__':
    main()
