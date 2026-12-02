"""Codeforces API client with disk cache and polite rate limiting.

Only public endpoints; every response cached under ./cache/<method>__<params>.json.
Finished-contest data (standings / ratingChanges / status) is cached forever;
user data has a TTL. One live request at a time, >=0.4s apart.
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request

BASE = 'https://codeforces.com/api/'
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(HERE, 'cache')
_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) cf-virtual-rating-tool/1.0'
_last_call = [0.0]


class ApiError(Exception):
    pass


def _cache_path(key):
    safe = re.sub(r'[^A-Za-z0-9._=-]+', '_', key)[:180]
    return os.path.join(CACHE_DIR, safe + '.json')


def _read_cache(path):
    """Parsed cache entry, or None when the file is missing/empty/corrupt.

    A truncated cache file is a normal accident (process killed mid-write, or
    two runs sharing the cache dir), so it must read as a miss and be
    refetched - never raise."""
    try:
        with open(path) as fh:
            return json.load(fh)
    except (ValueError, OSError):
        return None


def _write_cache(path, body):
    """Atomic cache write: a partial file can never be observed by a reader."""
    tmp = f'{path}.{os.getpid()}.tmp'
    try:
        with open(tmp, 'w') as fh:
            json.dump(body, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


MIN_PLAUSIBLE = 100   # fewer rating changes than this = degraded response

# A "no rating changes" answer is PROVISIONAL, never a conclusion: a round whose
# rating update is still being computed answers exactly like a genuinely unrated
# one (FAILED or an empty result), and a degraded payload answers that way too.
# Codeforces will not tell us again unless we ask, so a negative answer older
# than this is re-requested instead of being served for ever. This is what makes
# a virtual run minutes after a round ends fix itself on the next run.
NEGATIVE_TTL = 1800


def _call(method, params=None, cache_key=None, ttl=None, refresh=False):
    """ttl: None = cache forever; seconds otherwise. Returns parsed JSON dict
    (including {'status': 'FAILED', ...} bodies, which are cached as markers)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = cache_key or (method + '__' + '_'.join(
        f'{k}={v}' for k, v in sorted((params or {}).items())))
    path = _cache_path(key)
    if os.path.exists(path) and not refresh:
        age = time.time() - os.path.getmtime(path)
        if ttl is None or age < ttl:
            cached = _read_cache(path)
            if cached is not None:
                return cached
    url = BASE + method + ('?' + urllib.parse.urlencode(params) if params else '')
    last_err = None
    for attempt in range(3):
        wait = 0.4 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': _UA})
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode('utf-8'))
            _last_call[0] = time.time()
            _write_cache(path, body)
            if body.get('status') == 'FAILED':
                return body  # cached as a marker; callers interpret
            return body
        except urllib.error.HTTPError as exc:
            _last_call[0] = time.time()
            # Codeforces answers a DEFINITE refusal with HTTP 400 plus a real
            # JSON verdict ("Rating changes are unavailable for this contest",
            # "handle: User with handle x not found"). That is an answer, not a
            # transport failure: read the body and cache it as a marker, exactly
            # like a 200 FAILED body - otherwise an unrated round looks like a
            # network error forever and gets retried on every run.
            try:
                body = json.loads(exc.read().decode('utf-8'))
            except Exception:
                body = None
            if isinstance(body, dict) and body.get('status') == 'FAILED':
                _write_cache(path, body)
                return body
            if 400 <= exc.code < 500 and exc.code != 429:
                stale = _read_cache(path) if os.path.exists(path) else None
                if stale is not None:
                    return stale      # API refusing/down: serve the cached copy
                raise ApiError(f'API call failed: {method} {params}: HTTP {exc.code}')
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            _last_call[0] = time.time()
            time.sleep(1.5 * (attempt + 1))
    stale = _read_cache(path) if os.path.exists(path) else None
    if stale is not None:
        return stale              # offline: better a slightly old answer than a crash
    raise ApiError(f'API call failed: {method} {params}: {last_err}')


def user_info(handle, ttl=900):
    r = _call('user.info', {'handles': handle}, ttl=ttl)
    if r.get('status') != 'OK':
        raise ApiError(r.get('comment', 'user.info failed'))
    return r['result'][0]


def user_rating(handle, ttl=900):
    r = _call('user.rating', {'handle': handle}, ttl=ttl)
    return r.get('result') or []


def user_rating_cached(handle, require_fresh_after=None):
    """Rating history under the k-history cache key. A cached history is
    complete for any contest whose rating update happened before the fetch,
    so it is reused while that holds. When the contest being processed is
    newer than the cached copy (require_fresh_after), the copy is refetched
    ONLY if it could still be inside the promotion window: fewer than 6 rated
    contests. With >= 6 entries the answer can never change for a later round
    (counts only grow, and PENDING caps at 6 -> internal = displayed), so the
    old copy is reused. Returns None when the API reports the handle as
    unknown/deleted (callers treat that as unresolvable)."""
    key = 'khist__' + handle.lower()
    ttl = None
    if require_fresh_after is not None:
        try:
            path = _cache_path(key)
            if os.path.getmtime(path) < require_fresh_after:
                try:
                    with open(path) as fh:
                        cached = json.load(fh)
                    hist = cached.get('result') or []
                    if len(hist) >= 6:
                        return hist  # established account: same answer forever
                except Exception:
                    pass
                ttl = 0
        except OSError:
            pass
    r = _call('user.rating', {'handle': handle}, cache_key=key, ttl=ttl)
    if r.get('status') == 'FAILED':
        return None
    return r.get('result') or []


def user_status(handle, count=10000, ttl=600, from_=1):
    """Submissions, newest first. A response that is SHORTER than what is
    already cached is treated as truncation, not as truth: submissions only
    accumulate, and Codeforces has returned short pages while the API was
    degraded (77 of 802), which silently wiped virtual contests."""
    params = {'handle': handle, 'count': count}
    if from_ and from_ > 1:
        params['from'] = from_
    key = 'user.status__' + '_'.join(f'{k}={v}' for k, v in sorted(params.items()))
    path = _cache_path(key)
    before = _read_cache(path) if os.path.exists(path) else None
    r = _call('user.status', params, ttl=ttl)
    fresh = r.get('result') or []
    old = (before or {}).get('result') or []
    if len(fresh) < len(old):
        return old                      # keep the longer, richer history
    if fresh and old and len(fresh) > len(old):
        merged = {s.get('id'): s for s in old}
        merged.update({s.get('id'): s for s in fresh})
        fresh = sorted(merged.values(), key=lambda s: s.get('id') or 0, reverse=True)
        _write_cache(path, dict(r, result=fresh))
    return fresh


def problemset_problems(ttl=24 * 3600):
    """problemset.problems result: {'problems': [...], 'problemStatistics': [...]}."""
    r = _call('problemset.problems', {}, ttl=ttl)
    if r.get('status') != 'OK':
        return None
    return r.get('result') or {}


def virtual_contests(handle, ttl=600):
    """Contests where the user has VIRTUAL submissions, with the virtual run
    start (creation time of the first submission minus its relative time):
    [{'contestId', 'start_ts', 'n_subs'}], sorted by start."""
    subs = user_status(handle, ttl=ttl)
    groups = {}
    for s in subs:
        if (s.get('author') or {}).get('participantType') == 'VIRTUAL':
            groups.setdefault(s['contestId'], []).append(s)
    out = []
    for cid, ss in groups.items():
        ss.sort(key=lambda s: s['creationTimeSeconds'])
        out.append({'contestId': cid,
                    'start_ts': ss[0]['creationTimeSeconds'] - ss[0]['relativeTimeSeconds'],
                    'n_subs': len(ss)})
    out.sort(key=lambda g: g['start_ts'])
    return out


def contest_list():
    r = _call('contest.list', {}, ttl=24 * 3600)
    return r.get('result') or []


def contest_meta(cid):
    """dict with name/type/startTimeSeconds/phase/... or None."""
    cid = int(cid)
    for c in contest_list():
        if c['id'] == cid:
            return c
    try:
        r = _call('contest.list', {'gym': 'true'}, ttl=24 * 3600)
        for c in (r.get('result') or []):
            if c['id'] == cid:
                return c
    except ApiError:
        pass
    return None


def contest_standings(cid, refresh=False):
    """Bare standings call (the API rejects extra params for non-gym).

    Self-healing like rating_changes: a finished round's standings have
    hundreds+ rows, so a tiny cached payload is a degraded response and gets
    refetched once. A 5 KB stub once made a 15k-person round look like it had no
    data at all: coverage 0.0003, every problem "no samples", and a performance
    of 776 instead of 1680.

    A finished, non-gym round whose problems carry NO 'rating' is PROVISIONAL,
    not a conclusion: that is exactly what the post-round window looks like while
    Codeforces has not run the rating update yet, and the cached body never gains
    the ratings by itself. Such a copy older than NEGATIVE_TTL is refetched once
    (the fresh body overwrites it), the same way a negative ratingChanges answer
    is retried - otherwise a round polled right after it ended stays unrated for
    ever."""
    key = f'contest.standings__contestId={int(cid)}'
    path = _cache_path(key)
    retry_old = None
    if not refresh:
        try:
            if (time.time() - os.path.getmtime(path) > NEGATIVE_TTL
                    and _unpublished_standings(path, cid)):
                retry_old = _read_cache(path)   # keep it if the retry is refused
                refresh = True
        except OSError:
            pass
    try:
        r = _call('contest.standings', {'contestId': int(cid)}, cache_key=key,
                  refresh=refresh)
        rows = (r.get('result') or {}).get('rows') or []
        if 0 < len(rows) < MIN_PLAUSIBLE and int(cid) < 100000:   # not a gym
            r = _call('contest.standings', {'contestId': int(cid)}, cache_key=key,
                      refresh=True)
    except ApiError:
        return None
    if r.get('status') != 'OK':
        if retry_old is not None and retry_old.get('status') == 'OK':
            # an API refusal (e.g. call limit) must not trade a usable body for
            # a FAILED marker: put the old copy back and serve it
            _write_cache(path, retry_old)
            return retry_old['result']
        return None
    return r['result']


def _unpublished_standings(path, cid):
    """True when a cached standings body is the provisional post-round shape:
    FINISHED non-gym round, problems listed, none of them rated yet."""
    d = _read_cache(path)
    if d is None or d.get('status') != 'OK':
        return False
    res = d.get('result') or {}
    probs = res.get('problems') or []
    if not probs or any(p.get('rating') is not None for p in probs):
        return False
    if int(cid) >= 100000:                    # gym: no ratings by design
        return False
    return (res.get('contest') or {}).get('phase') == 'FINISHED'


def _negative_rating_changes(path):
    """True when the cached ratingChanges body is a NEGATIVE answer: FAILED, or
    a payload too small to be a real field (a pending rating update and an
    unrated round are indistinguishable, and both must stay retryable)."""
    d = _read_cache(path)
    if d is None:
        return False
    return d.get('status') != 'OK' or len(d.get('result') or []) < MIN_PLAUSIBLE


def rating_changes(cid, refresh=False):
    """List of rating-change entries, or None when the contest is unrated.

    A transport/API error propagates: "unrated" and "couldn't reach Codeforces"
    must not be confused (that silently drops rounds or marks them ungraded).

    Self-healing cache: a finished round always has hundreds or thousands of
    entries, so a partial payload (0 < n < MIN_PLAUSIBLE) is a degraded response
    that must never be trusted from cache - it is refetched once and overwritten.
    Codeforces served 5 rows for Round 961 during an outage; without this the bad
    copy stuck forever and the round looked uncomputable long after recovery.

    A negative answer is also re-requested once it is older than NEGATIVE_TTL:
    right after a round ends the rating update is still running, so the correct
    answer appears only later - caching "none" for ever kept such a round out of
    the virtual-history chain permanently."""
    key = f'contest.ratingChanges__contestId={int(cid)}'
    if not refresh:
        try:
            path = _cache_path(key)
            if (time.time() - os.path.getmtime(path) > NEGATIVE_TTL
                    and _negative_rating_changes(path)):
                refresh = True
        except OSError:
            pass
    r = _call('contest.ratingChanges', {'contestId': int(cid)}, cache_key=key,
              refresh=refresh)
    result = (r.get('result') or []) if r.get('status') == 'OK' else None
    if not refresh and result is not None and 0 < len(result) < MIN_PLAUSIBLE:
        r = _call('contest.ratingChanges', {'contestId': int(cid)}, cache_key=key,
                  refresh=True)
        result = (r.get('result') or []) if r.get('status') == 'OK' else None
    if r.get('status') != 'OK':
        return None
    return result


def contest_status(cid, handle=None, refresh=False):
    """All submissions of a contest (or just one handle's). Works for gym too.

    A VIRTUAL row with no `verdict` (*absent*, not `WA`) means that submission is
    STILL BEING JUDGED, and Codeforces serves such rows while it works. That body
    is PROVISIONAL: `contest.status` is cached forever, so a mid-judging body used
    to freeze a half-scored virtual for good (measured 2026-11-27: contest 1660 was
    cached with 4 verdict-less rows, and the next run scored only A,B,C of 7 ACs).
    A cached body that still carries an unjudged virtual row is therefore a MISS:
    refetch once, and the fresh body overwrites the cache.
    """
    params = {'contestId': int(cid)}
    if handle:
        params['handle'] = handle
    try:
        r = _call('contest.status', params)
    except ApiError:
        return None
    if r.get('status') != 'OK':
        return None
    rows = r.get('result') or []
    if not refresh and _unjudged(rows):
        try:
            again = _call('contest.status', params, refresh=True)
        except ApiError:
            return rows
        if again.get('status') == 'OK' and not _unjudged(again.get('result') or []):
            return again.get('result') or []
        rows = again.get('result') or rows
    return rows


def _unjudged(rows):
    """Does this status body hold a virtual row whose verdict is not in yet?"""
    for s in rows or []:
        if (s.get('author') or {}).get('participantType') != 'VIRTUAL':
            continue
        if s.get('verdict') is None:
            return True
    return False
