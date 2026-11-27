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
        score, details = cf_score(cid, solved_time, standings_result)
        out['score'] = score
        out['score_details'] = details
        out['penalty'] = None
    return out


def _problem_tables(standings_result):
    """per problem index: sorted list of (time, points) from official rows."""
    probs = [p['index'] for p in standings_result.get('problems', [])]
    tables = {idx: {} for idx in probs}
    for row in standings_result.get('rows', []):
        for i, pr in enumerate(row.get('problemResults') or []):
            if i >= len(probs):
                continue
            pts = pr.get('points') or 0
            t = pr.get('bestSubmissionTimeSeconds')
            if pts > 0 and t is not None:
                tables[probs[i]][t] = float(pts)
    return {k: sorted(v.items()) for k, v in tables.items()}


def cf_score(cid, solved_time, standings_result):
    """Sum of per-problem points at solve times, via official standings
    problemResults samples. Returns (score, details)."""
    if standings_result is None:
        return None, []
    tables = _problem_tables(standings_result)
    total = 0.0
    details = []
    for idx, t in sorted(solved_time.items()):
        table = tables.get(idx) or []
        if not table:
            details.append({'problem': idx, 'time': t, 'points': None, 'note': 'no samples'})
            continue
        best = min(table, key=lambda it: (abs(it[0] - t), it[0]))
        total += best[1]
        details.append({'problem': idx, 'time': t, 'points': best[1],
                        'matched_time': best[0], 'dt': best[0] - t})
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
