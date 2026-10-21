"""Exact internal ratings for a contest field.

The public API exposes only *displayed* ratings, but the official calculation
runs on internal ones. Since the 2020 scheme (blog/entry/77890) an account's
first 6 rated contests keep the internal rating above the displayed one:

    internal = displayed + {1400, 900, 550, 300, 150, 50}[k]

where k = the number of rated contests before this round (k >= 6 -> 0), and
the displayed rating gains promotions 500/350/250/150/100/50 after rounds
1..6. The only missing ingredient is k, which is immutable history: fetched
once per handle (cache key khist__<handle>) and reused for every contest up
to that fetch; for contests after it, the copy is refetched only while the
account is still inside its first 6 rated contests (with >= 6, counts only
grow past the cap, so internal = displayed is fixed forever). Per-contest
k-tables (cache/k_<contestId>.json) are written with checkpoints, so a fetch
run is resumable after any interruption.
"""
import json
import os
import time

from . import api
from .rating import PENDING, PROMO, lastmember_ranks as rating_lastmember


def khist(handle, require_fresh_after=None):
    return api.user_rating_cached(handle, require_fresh_after=require_fresh_after)


TRANSITION_TS = 1590969600  # 2020-06-01: start of the new-account scheme


def k_before(hist, ts):
    """Rated contests before timestamp ts (the raw count; the promotion paid
    in a round depends on this)."""
    return sum(1 for h in hist if h['ratingUpdateTimeSeconds'] < ts)


def kadj_before(hist, ts):
    """Pending-schedule slot before ts (what PENDING[] is indexed with).

    Accounts with entries from before the 2020 scheme carry an empirical
    -2 slot shift while still inside the ramp (their schedule effectively
    restarted at the transition; measured on 46 hybrid accounts: median
    error -99 -> +13)."""
    k = k_before(hist, ts)
    if k < 6 and any(h['ratingUpdateTimeSeconds'] < TRANSITION_TS for h in hist):
        k = max(0, k - 2)
    return k


def exact_internal(displayed, k):
    """Internal rating from the displayed one given the pre-round k."""
    return float(displayed) + PENDING.get(min(k, 6), 0)


def exact_delta(new_displayed, old_displayed, k):
    """The internal change from the displayed change + promotions."""
    return (new_displayed - old_displayed) - PROMO.get(k + 1, 0)


def ktable_path(cid):
    return os.path.join(api.CACHE_DIR, f'k_{cid}.json')


def load_ktable(cid):
    try:
        with open(ktable_path(cid)) as fh:
            t = json.load(fh)
        if t.get('version') == 1 and isinstance(t.get('k'), dict):
            return t
    except Exception:
        pass
    return {'version': 1, 'contestId': cid, 'k': {}, 'kadj': {}, 'gone': [], 'update_ts': None}


def save_ktable(t):
    """Checkpoint the k-table. Merges with what is already on disk so two runs
    sharing the cache cannot erase each other's fetched handles."""
    os.makedirs(api.CACHE_DIR, exist_ok=True)
    path = ktable_path(t['contestId'])
    try:
        with open(path) as fh:
            on_disk = json.load(fh)
    except (OSError, ValueError):
        on_disk = {}
    merged = dict(on_disk.get('k') or {})
    merged.update(t.get('k') or {})
    merged_adj = dict(on_disk.get('kadj') or {})
    merged_adj.update(t.get('kadj') or {})
    gone = sorted(set(on_disk.get('gone') or []) | set(t.get('gone') or []))
    t = dict(t, k=merged, kadj=merged_adj, gone=gone,
             update_ts=t.get('update_ts') or on_disk.get('update_ts'))
    tmp = path + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(t, fh, separators=(',', ':'))
    os.replace(tmp, path)


def resolve_k(entry, table):
    """k for one rating-changes entry; None if not yet fetched.
    First-timers (oldRating == 0) are known to have k = 0 for free."""
    if entry['oldRating'] == 0:
        return 0
    if entry['handle'] in table['k']:
        return table['k'][entry['handle']]
    return None


def slot_for(entry, table):
    """Pending-schedule slot (kadj when present; raw k otherwise)."""
    k = resolve_k(entry, table)
    if k is None:
        return None
    return (table.get('kadj') or {}).get(entry['handle'], k)


def ktable_complete(rc, table):
    """True when every entry's k is resolved (fetched or a first-timer)."""
    if not rc or table.get('update_ts') is None:
        return False
    gone = set(table.get('gone') or [])
    for e in rc:
        if e['oldRating'] == 0 or e['handle'] in gone:
            continue
        if e['handle'] not in table['k']:
            return False
    return True


def exact_ready(cid):
    """(ready, table, rc) for a contest with a complete k-table."""
    rc = api.rating_changes(cid)
    if rc is None:
        return False, None, None
    t = load_ktable(cid)
    return ktable_complete(rc, t), t, rc


def exact_rows(rc, table, field_add=0.0):
    """Field rows for the simulation with exact internals where resolved.
    Unresolved handles fall back to the displayed-rating heuristic (and are
    counted); returns (rows, unresolved)."""
    rows = []
    unresolved = 0
    for e in rc:
        old = e['oldRating']
        k = resolve_k(e, table)
        if k is None:
            unresolved += 1
            internal = 1400.0 if old == 0 else (old + field_add if old < 1400 else old)
        else:
            internal = exact_internal(old, slot_for(e, table))
        rows.append({'handle': e['handle'], 'rank': e['rank'], 'internal': internal})
    return rows, unresolved


def validation_samples(rc, table, field_add=0.0):
    """Ground-truth internal changes for every resolved participant:
    d_true = displayed_delta - promotion(k+1); rank = the participant's
    effective place (last-member tie transform), matching the official
    algorithm's rank handling."""
    rows, _ = exact_rows(rc, table, field_add)
    places = {r['handle']: r['rank']
              for r in rating_lastmember([dict(r) for r in rows])}
    samples = []
    for e in rc:
        k = resolve_k(e, table)
        if k is None:
            continue
        samples.append({
            'handle': e['handle'],
            'internal': exact_internal(e['oldRating'], slot_for(e, table)),
            'rank': places.get(e['handle'], e['rank']),
            'd_true': exact_delta(e['newRating'], e['oldRating'], k),
            'k': k,
        })
    return samples


def missing_handles(rc, table):
    gone = set(table.get('gone') or [])
    return [e['handle'] for e in rc
            if e['oldRating'] != 0 and e['handle'] not in table['k']
            and e['handle'] not in gone]


def fetch_fields(contests, limit=None, checkpoint=250, log=print, logfile=None):
    """Fetch k-histories for every unresolved handle of the given contests.

    contests: [(cid, rc)] in priority order. One API call per unique handle
    serves every contest that contains it. Checkpoints every `checkpoint`
    fetches (resumable: everything already fetched is kept). `limit` caps
    new fetches for this run (None = unlimited). Returns run stats."""
    t_start = time.time()
    tables = {cid: load_ktable(cid) for cid, _ in contests}
    for cid, rc in contests:
        t = tables[cid]
        if t.get('update_ts') is None:
            t['update_ts'] = rc[0].get('ratingUpdateTimeSeconds') if rc else None

    todo = {}  # handle -> [cid, ...]
    for cid, rc in contests:
        for h in missing_handles(rc, tables[cid]):
            todo.setdefault(h, []).append(cid)

    def say(msg):
        line = f'[{time.strftime("%H:%M:%S")}] {msg}'
        log(line)
        if logfile:
            with open(logfile, 'a') as fh:
                fh.write(line + '\n')

    say(f'fetch plan: {len(todo)} unique handles missing across {len(contests)} '
        f'contests; limit={limit if limit is not None else "none"}')

    done = 0
    gone_n = 0
    consec_fail = 0
    aborted = False
    for h, cids in sorted(todo.items(), key=lambda kv: len(kv[1])):
        if limit is not None and done >= limit:
            say(f'call limit reached ({limit}) - stopping, resume later')
            break
        if consec_fail >= 5:
            aborted = True
            say('5 consecutive failures - stopping (API throttling?); resume later')
            break
        try:
            need_after = max((tables[cid]['update_ts'] or 0) for cid in cids)
            hist = khist(h, require_fresh_after=(need_after or None))
        except api.ApiError as exc:
            if 'HTTP 4' in str(exc):
                gone_n += 1
                consec_fail = 0
                for cid in cids:
                    if h not in tables[cid]['gone']:
                        tables[cid]['gone'].append(h)
            else:
                consec_fail += 1
                say(f'  fail {h}: {exc} (consec {consec_fail})')
            continue
        if hist is None:  # handle unknown/deleted: unresolvable everywhere
            gone_n += 1
            consec_fail = 0
            for cid in cids:
                if h not in tables[cid]['gone']:
                    tables[cid]['gone'].append(h)
            continue
        consec_fail = 0
        for cid in cids:
            tables[cid]['k'][h] = k_before(hist, tables[cid]['update_ts'])
            tables[cid].setdefault('kadj', {})[h] = kadj_before(hist, tables[cid]['update_ts'])
        done += 1
        if done % checkpoint == 0:
            for cid, _ in contests:
                save_ktable(tables[cid])
            elapsed = time.time() - t_start
            rate = done / elapsed if elapsed > 0 else 0.0
            remain = len(todo) - done - gone_n
            eta_min = (remain / rate / 60) if rate > 0 else 0.0
            say(f'  progress {done} fetched ({gone_n} gone) of {len(todo)} '
                f'| {rate:.2f}/s | ETA ~{eta_min:.0f} min')
    for cid, _ in contests:
        save_ktable(tables[cid])

    per_contest = {}
    for cid, rc in contests:
        t = tables[cid]
        per_contest[cid] = {
            'n': len(rc),
            'resolved': sum(1 for e in rc if resolve_k(e, t) is not None),
            'first_timers': sum(1 for e in rc if e['oldRating'] == 0),
            'gone': len(t.get('gone') or []),
            'complete': ktable_complete(rc, t),
        }
    return {'fetched': done, 'gone': gone_n, 'aborted': aborted,
            'elapsed_s': time.time() - t_start, 'per_contest': per_contest}
