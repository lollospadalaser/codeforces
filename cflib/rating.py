"""Faithful reimplementation of the Codeforces rating algorithm.

Validated against official contest.ratingChanges data:
  - contests from Dec 2017 to Mar 2020 reproduce at ~97.5-100% exact;
  - post-June-2020 builds differ by a few points for part of the field because
    the official inputs include *internal* ratings that the public API does not
    expose for participants with fewer than 6 rated contests (the "new-account"
    promotion scheme; see account helpers below). The empirical field_add=150
    correction compensates on average.

Algorithm (blog/entry/20762 + submission 13861109 + April-2016 self-exclusion
fix, all reproduced with Java integer semantics):
    seed_i   = 1 + sum_{j!=i} P(j beats i), P(a,b) = 1/(1+10^((r_b-r_a)/400))
    rank     = competition ranks -> "last member of the tie run" transform
               ([1,2,2,2,5] -> [1,4,4,4,5]; tail block -> n)
    m_i      = sqrt(rank_i * seed_i)
    need_i   = integer binary search in [1, 8000] for R with seed_excl_self(R) = m_i
    delta_i  = trunc((need_i - r_i) / 2)      (Java int division)
    inc1     = trunc(-sum(delta)/n) - 1       (global)
    inc2     = min(max(trunc(-sum(top_k delta)/k), -10), 0); k = min(4*round(sqrt(n)), n)
    final    = delta_i + inc1 + inc2
"""
import math

MAX_RATING = 8000


def trunc_div(a, b):
    """Java integer division: truncation toward zero."""
    q = abs(int(a)) // abs(int(b))
    return q if (int(a) < 0) == (int(b) < 0) else -q


def lastmember_ranks(rows):
    n = len(rows)
    rows.sort(key=lambda r: r['rank'])
    last_idx, last_rank = 0, rows[0]['rank']
    for i in range(1, n):
        if rows[i]['rank'] > last_rank:
            for j in range(last_idx, i):
                rows[j]['rank'] = i
            last_idx, last_rank = i, rows[i]['rank']
    for j in range(last_idx, n):
        rows[j]['rank'] = n
    return rows


class FieldCtx:
    __slots__ = ('st', 'g', 'n', 'items')

    def __init__(self, st, g, n, items):
        self.st = st
        self.g = g
        self.n = n
        self.items = items


def build_ctx(rows):
    """rows: [{'handle','rank','internal'}]; builds the seed table over the field."""
    items_d = {}
    for r in rows:
        v = int(round(r['internal']))
        items_d[v] = items_d.get(v, 0) + 1
    items = list(items_d.items())
    gc = {}

    def g(d):
        v = gc.get(d)
        if v is None:
            v = 1.0 / (1.0 + 10.0 ** (d / 400.0))
            gc[d] = v
        return v

    st = [0.0] * (MAX_RATING + 1)
    for x in range(1, MAX_RATING + 1):
        s = 1.0
        for v, c in items:
            s += c * g(x - v)
        st[x] = s
    return FieldCtx(st, g, len(rows), items)


def need_for(ctx, own_rating, place, self_excluded=True):
    """Integer needRating for a participant with `own_rating` at `place`.

    `self_excluded=True` is the April-2016-and-later official behaviour: the
    participant's own term is removed from the seed. Contests before that fix
    (and the whole pre-Oct-2015 system) counted the participant against
    themselves, which shifts needRating by a fraction of a point per rating
    step - measurable on 2010-2015 rounds."""
    own = int(round(own_rating))
    if 1 <= own <= MAX_RATING:
        seed = ctx.st[own] - (0.5 if self_excluded else 0.0)
    else:
        seed = 1.0 + sum(c * ctx.g(own - v) for v, c in ctx.items)
        if self_excluded:
            seed -= ctx.g(0.0)
    m = math.sqrt(place * seed)
    left, right = 1, MAX_RATING
    while right - left > 1:
        mid = (left + right) // 2
        sv = ctx.st[mid] - (ctx.g(mid - own) if self_excluded else 0.0)
        if sv < m:
            right = mid
        else:
            left = mid
    return left


def _pipeline(rows, ctx=None, self_excluded=True, divisor=2, style='v2'):
    """Full rating-change pipeline. rows: [{'handle','rank','internal'}].

    divisor/style/self_excluded come from cflib.eras: the same algorithm except
    for the /3 single-correction era (Oct 2015) and the pre-April-2016
    self-inclusion bug."""
    n = len(rows)
    if n == 0:
        return {}, {'n': 0}
    rows = lastmember_ranks([dict(r) for r in rows])
    ctx = ctx or build_ctx(rows)
    per = []
    for r in rows:
        own = int(round(r['internal']))
        need = need_for(ctx, own, r['rank'], self_excluded)
        per.append([r['handle'], own, trunc_div(need - own, divisor), r['rank']])
    per.sort(key=lambda t: (-t[1], t[3]))
    if style == 'v1':
        # Oct-2015 system: one correction step over the s highest-rated players,
        # s = round(4*sqrt(n)) (not the later 4*round(sqrt(n))).
        s = min(n, int(4 * math.sqrt(n) + 0.5))
        inc = trunc_div(-sum(t[2] for t in per[:s]), s)
        for t in per:
            t[2] += inc
        return {t[0]: t[2] for t in per}, {'n': n, 'inc1': inc, 'inc2': 0,
                                           'top_k': s, 'style': 'v1'}
    total = sum(t[2] for t in per)
    inc1 = trunc_div(-total, n) - 1
    for t in per:
        t[2] += inc1
    zsc = min(int(4 * math.floor(math.sqrt(n) + 0.5)), n)
    s2 = sum(t[2] for t in per[:zsc])
    inc2 = min(max(trunc_div(-s2, zsc), -10), 0)
    for t in per:
        t[2] += inc2
    return {t[0]: t[2] for t in per}, {'n': n, 'inc1': inc1, 'inc2': inc2, 'top_k': zsc}


def compute_deltas(rows, self_excluded=True, divisor=2, style='v2'):
    """rows: [{'handle','rank','internal'}]. Returns ({handle: delta}, info)."""
    return _pipeline(rows, self_excluded=self_excluded, divisor=divisor, style=style)


# ---------------------------------------------------------------- account ----
PENDING = {0: 1400, 1: 900, 2: 550, 3: 300, 4: 150, 5: 50}
PROMO = {1: 500, 2: 350, 3: 250, 4: 150, 5: 100, 6: 50}
DEFAULT_FIELD_ADD = 150.0


def internal_from_display(display_rating, rated_before, field_add=DEFAULT_FIELD_ADD):
    if rated_before is not None:
        k = min(int(rated_before), 6)
        return display_rating + PENDING.get(k, 0)
    if display_rating == 0:
        return 1400
    if display_rating < 1400:
        return display_rating + field_add
    return display_rating


def display_after_round(display_before, rated_before, delta_internal):
    k = min(int(rated_before), 6) + 1
    return display_before + delta_internal + PROMO.get(k, 0)


def internals_from_ratingchanges(entries, field_add=DEFAULT_FIELD_ADD, overrides=None):
    overrides = overrides or {}
    rows = []
    for e in entries:
        h = e['handle']
        if h in overrides:
            internal = overrides[h]
        else:
            internal = internal_from_display(e['oldRating'], None, field_add)
        rows.append({'handle': h, 'rank': e['rank'], 'internal': internal})
    return rows


def simulate_delta(field_entries, place, own_internal, field_add=DEFAULT_FIELD_ADD,
                   offset=0.0):
    """What the official pipeline would produce for a participant inserted into
    this field at competition rank `place` with internal rating `own_internal`.

    `offset` is an optional calibration added to the final delta (e.g. measured
    from real same-score participants; see matching.gather_same_score).

    Returns dict: performance_need (integer needRating of the participant),
    performance (rating at which the change would be ~0), delta (final change
    incl. inc1/inc2 and offset), inc1, inc2, n."""
    rows = internals_from_ratingchanges(field_entries, field_add)
    rows.append({'handle': '__self__', 'rank': place, 'internal': own_internal})
    ctx = build_ctx(rows)
    deltas, info = _pipeline(rows, ctx)
    need = need_for(ctx, own_internal, place)
    perf0 = zero_move_rating(ctx, place, info['inc1'], info['inc2'], offset)
    return {
        'performance_need': need,
        'performance': perf0,
        'delta': deltas['__self__'] + int(round(offset)),
        'inc1': info['inc1'],
        'inc2': info['inc2'],
        'offset': offset,
        'n': info['n'],
    }


def calibrate_offset(ctx, inc_total, samples, self_excluded=True, divisor=2):
    """samples: [{'internal', 'rank', 'd_true'}]. For each, model delta =
    trunc((need - internal)/2) + inc_total; returns stats of (d_true - model)."""
    vals = []
    for s in samples:
        need = need_for(ctx, s['internal'], s['rank'], self_excluded)
        d_model = trunc_div(int(round(need)) - int(round(s['internal'])), divisor) + inc_total
        vals.append(s['d_true'] - d_model)
    if not vals:
        return None
    vals.sort()
    n = len(vals)
    return {
        'n': n,
        'median': float(vals[n // 2]) if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0,
        'mean': sum(vals) / n,
        'p10': vals[n // 10],
        'p90': vals[9 * n // 10],
        'values': vals,
    }


def zero_move_rating(ctx, place, inc1, inc2, offset=0.0, self_excluded=True,
                    divisor=2):
    """Rating R such that the final change (incl. corrections) is ~0:
    solve (need(R) - R)/2 + inc1 + inc2 + offset = 0 by fixed-point iteration,
    then a small integer sweep to absorb truncation."""
    inc = inc1 + inc2 + int(round(offset))

    def delta_at(r):
        need = need_for(ctx, r, place, self_excluded)
        return trunc_div(need - r, divisor) + inc

    R = 1500
    for _ in range(30):
        nxt = need_for(ctx, R, place, self_excluded) + 2 * inc
        if abs(nxt - R) <= 0.5:
            break
        R = nxt
    R = int(round(R))
    best = None
    for r in range(R - 6, R + 7):
        d = delta_at(r)
        score = (abs(d), -r)
        if best is None or score < best[0]:
            best = (score, r)
    return best[1]
