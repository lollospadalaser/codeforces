"""Extract virtual-contest results and reconstruct a would-be standing rank.

- His virtual result comes from contest.status?contestId=X&handle=... rows with
  participantType == 'VIRTUAL' (the standings endpoint never exposes virtual rows).
- Scoring styles: contest.list 'type' == 'ICPC' -> ICPC-style (points = solved
  count, penalty = sum(floor(AC_time/60)) + 10 * rejected-before-AC);
  'type' == 'CF' -> Codeforces points (per-problem decayed score).
- For CF-style rounds the per-problem score at solve time is looked up in the
  official standings' problemResults (time -> points samples).
- His would-be rank among *rated* participants: direct when the standings
  cover the whole rated field; otherwise piecewise-linear interpolation from
  (subset position -> ratingChanges rank) pairs.
"""
import math

from . import api


def contest_type(cid):
    meta = api.contest_meta(cid)
    return (meta or {}).get('type')


def virtual_result(cid, handle, standings_result=None):
    """Compute the as-if-official result of a virtual participation.
    Returns None when the handle has no VIRTUAL submissions in this contest."""
    subs = api.contest_status(cid, handle) or []
    vs = [s for s in subs if (s.get('author') or {}).get('participantType') == 'VIRTUAL']
    if not vs:
        return None
    vs.sort(key=lambda s: s['relativeTimeSeconds'])
    per_problem = {}
    for s in vs:
        idx = s['problem']['index']
        per_problem.setdefault(idx, []).append(s)
    solved_time = {}
    rejects = {}
    for idx, lst in per_problem.items():
        ac = None
        rej = 0
        for s in lst:
            # verdict is ABSENT (not 'WA') while Codeforces is still judging that
            # submission: JSON has no null, so a raw s['verdict'] raised KeyError
            # and killed the whole run (contest 1660, 2026-11-27). An unjudged row
            # is neither an AC nor a reject; it is counted in `pending` below.
            v = s.get('verdict')
            if v == 'OK' and ac is None:
                ac = s['relativeTimeSeconds']
            elif ac is None and v and v != 'OK':
                rej += 1
        if ac is not None:
            solved_time[idx] = ac
            rejects[idx] = rej
    style = contest_type(cid) or 'CF'
    out = {
        'contestId': int(cid),
        'style': style,
        'solved': sorted(solved_time),
        'ac_times': solved_time,
        'rejects': rejects,
        'n_virtual_submissions': len(vs),
        'pending': sum(1 for s in vs if s.get('verdict') is None),
        'first_ts': min(s['creationTimeSeconds'] for s in vs),
        'last_ts': max(s['creationTimeSeconds'] for s in vs),
    }
    # virtual start = creation - relativeTime of the earliest submission
    first_sub = vs[0]
    out['virtual_start_ts'] = first_sub['creationTimeSeconds'] - first_sub['relativeTimeSeconds']
    if style == 'ICPC':
        pen = sum(math.floor(t / 60) for t in solved_time.values())
        pen += 10 * sum(rejects.values())
        out['penalty'] = int(pen)
        out['score'] = None
    else:
        score, details = cf_score(cid, solved_time, standings_result, rejects)
        out['score'] = score
        out['score_details'] = details
        out['penalty'] = None
    return out


REJECT_PENALTY = 50.0   # Codeforces: -50 points per rejected attempt before AC
FLOOR_SHARE = 0.30      # ... and a problem never decays below 30% of its value
NEIGHBOURS = 7          # median of the k nearest clean samples (hack +100 outliers)


def _problem_tables(standings_result):
    """per problem index: {'samples': sorted [(time, base)], 'start': max}.

    `base` is the CLEAN value of the problem at that second: a standings row's
    `points` already has the wrong-answer penalty baked in (Codeforces subtracts
    50 per rejected attempt before the AC), so a time-keyed lookup on raw points
    silently imports somebody else's penalty. Contest 2174: the nearest row to a
    4538 s solve of B carried 4 rejected attempts and read 675 where the clean
    curve scores 875 - Lollo's virtual performance came out 1842 instead of
    ~1970, place 573 instead of 489. Recovering `points + 50*rejects` for every
    row keeps the curve dense (~0.3 points of error per problem, measured
    leave-one-out over 8 CF rounds) and the median of the nearest samples
    absorbs the floor (30% of the problem value) and hack bonuses (+100).
    """
    probs = standings_result.get('problems', [])
    indexes = [p['index'] for p in probs]
    declared = {p['index']: p.get('points') for p in probs}
    curves = {idx: {} for idx in indexes}
    for row in standings_result.get('rows', []):
        for i, pr in enumerate(row.get('problemResults') or []):
            if i >= len(indexes):
                continue
            pts = pr.get('points') or 0
            t = pr.get('bestSubmissionTimeSeconds')
            if pts > 0 and t is not None:
                rej = int(pr.get('rejectedAttemptCount') or 0)
                idx = indexes[i]
                base = float(pts) + REJECT_PENALTY * rej
                curves[idx][t] = base if t not in curves[idx] else min(base, curves[idx][t])
    tables = {}
    for idx, samples in curves.items():
        ordered = sorted(samples.items())
        start = max((v for _, v in ordered), default=0.0)
        if declared.get(idx):
            start = max(start, float(declared[idx]))
        tables[idx] = {'samples': ordered, 'start': start}
    return tables


def _nearest_points(samples, t):
    """Median of the NEIGHBOURS clean samples closest in time (robust to a
    hacked row); None when the problem has no clean sample at all."""
    if not samples:
        return None, None
    near = sorted(samples, key=lambda it: (abs(it[0] - t), it[0]))[:NEIGHBOURS]
    vals = sorted(v for _, v in near)
    return vals[len(vals) // 2], min(near, key=lambda it: (abs(it[0] - t), it[0]))[0]


def cf_score(cid, solved_time, standings_result, rejects=None):
    """Sum of per-problem points at solve times, via official standings
    problemResults samples, with the rejected-attempt penalty applied.

    `rejects` maps problem index -> wrong answers before his AC (0 when he
    solved it first try). Returns (score, details)."""
    if standings_result is None:
        return None, []
    tables = _problem_tables(standings_result)
    rejects = rejects or {}
    total = 0.0
    details = []
    for idx, t in sorted(solved_time.items()):
        table = tables.get(idx) or {}
        rej = int(rejects.get(idx) or 0)
        pts, matched = _nearest_points(table.get('samples') or [], t)
        if pts is None:
            details.append({'problem': idx, 'time': t, 'points': None, 'note': 'no samples'})
            continue
        base = pts
        if rej:
            pts = max(pts - REJECT_PENALTY * rej,
                      FLOOR_SHARE * table['start'] if table.get('start') else 0.0)
        total += pts
        details.append({'problem': idx, 'time': t, 'points': pts, 'base': base,
                        'rejects': rej, 'matched_time': matched, 'dt': matched - t})
    return int(round(total)), details


def answer_is_better(style, mine, theirs):
    """mine/theirs: (solved_or_score, penalty). True if theirs is strictly better."""
    m_pts, m_pen = mine
    t_pts, t_pen = theirs
    if style == 'ICPC':
        if t_pts != m_pts:
            return t_pts > m_pts
        return t_pen < m_pen
    return t_pts > m_pts


def estimate_place(cid, result, rc_entries, standings_result):
    """Would-be competition rank among the rated field.
    Returns (place, method, quality) or (None, reason, 0)."""
    rows = (standings_result or {}).get('rows') or []
    if not rows:
        return None, 'no standings available', 0.0
    known = {}
    for row in rows:
        pts = row.get('points')
        pen = row.get('penalty')
        for m in (row['party'].get('members') or []):
            known[m['handle']] = (pts, pen)
    rated = [e for e in rc_entries if True]
    rated_handles = {e['handle'] for e in rated}
    if result['style'] == 'ICPC':
        mine = (float(len(result['solved'])), float(result['penalty']))
    else:
        mine = (float(result['score']), 0.0)

    covered = [h for h in known if h in rated_handles]
    coverage = len(covered) / max(1, len(rated_handles))
    c_better = sum(1 for h in covered
                   if answer_is_better(result['style'], mine, known[h]))
    if coverage >= 0.97:
        return c_better + 1, 'direct', coverage
    # partial standings: interpolate from subset order to ratingChanges ranks
    rc_rank = {e['handle']: e['rank'] for e in rated}
    subset_order = [row for row in rows]
    subset_order.sort(key=lambda row: (row.get('points') or 0, -(row.get('penalty') or 0)), reverse=True)
    pairs = []
    pos = 0
    for row in subset_order:
        pos += 1
        for m in (row['party'].get('members') or []):
            h = m['handle']
            if h in rc_rank:
                pairs.append((pos, rc_rank[h]))
    his_subset_pos = None
    pos = 0
    for row in subset_order:
        pos += 1
        rp = (row.get('points'), row.get('penalty'))
        theirs = (rp[0] if rp[0] is not None else 0, rp[1] if rp[1] is not None else 0)
        if answer_is_better(result['style'], mine, theirs):
            continue
        his_subset_pos = pos
        break
    if his_subset_pos is None:
        his_subset_pos = len(subset_order) + 1
    pairs.sort()
    est = _interp(pairs, his_subset_pos)
    return est, 'interpolated', coverage


def _interp(pairs, x):
    """Piecewise-linear interpolation y(x) over sorted (x, y) points."""
    if not pairs:
        return None
    if x <= pairs[0][0]:
        return pairs[0][1]
    if x >= pairs[-1][0]:
        return pairs[-1][1]
    for (x0, y0), (x1, y1) in zip(pairs, pairs[1:]):
        if x0 <= x <= x1:
            if x1 == x0:
                return y0
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pairs[-1][1]
