"""Exact internal ratings for a whole contest field (deep-field store).

The official calculation runs on internal ratings; the API exposes displayed
ones, and for accounts with fewer than 6 rated contests the display lags by
the pending promotion (up to 900 points). The lag is recoverable exactly from
the account's rated-contest count k before the round:
internal = displayed + PENDING[min(k, 6)] - at the cost of one user.rating
call per candidate account.

Since the shared engine moved to cflib.internals (per-contest k-tables under
cache/k_<id>.json, one fetch per handle serving every contest, resumable,
cached forever), this module is a thin compatibility layer: it keeps the
out/deep_field/<id>.json store in the shape the tools were written for
({'contestId', 'candidates', 'overrides', 'unresolved'}) and derives it from
the k-table. `build()` fetches whatever is missing via internals.fetch_fields
and is instant once the k-table is complete, so predict.py --deep-field stays
consistent with virtual_history.py --exact and fetch_internals.py.
"""
import json
import os

from . import api, internals

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _store_path(outdir, cid):
    return os.path.join(outdir, 'deep_field', str(cid) + '.json')


def load(outdir, cid):
    path = _store_path(outdir, cid)
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return None


def candidates(rc):
    """Accounts whose internal rating may differ from the displayed one:
    every non-first-timer (first-timers are exactly 1400 by the scheme)."""
    return [e for e in rc if e['oldRating'] > 0]


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(data, fh, separators=(',', ':'))
    os.replace(tmp, path)


def to_overrides(cid, rc, table):
    """Derive the deep-field data dict from a k-table."""
    cand = candidates(rc)
    over = {}
    unresolved = []
    for e in cand:
        k = internals.resolve_k(e, table)
        if k is None:
            unresolved.append(e['handle'])
        else:
            over[e['handle']] = internals.exact_internal(
                e['oldRating'], internals.slot_for(e, table))
    return {'contestId': cid, 'candidates': len(cand), 'overrides': over,
            'unresolved': sorted(unresolved)}


def build(cid, outdir=None, log=print, checkpoint_every=200, max_n=None):
    """Resolve exact internals for one contest's field (resumable, cached).
    max_n caps the fetches done in this call; call again to continue."""
    outdir = outdir or os.path.join(HERE, 'out')
    rc = api.rating_changes(cid)
    if rc is None:
        raise ValueError(f'no rating changes for contest {cid}')
    res = internals.fetch_fields([(cid, rc)], limit=max_n,
                                 checkpoint=min(int(checkpoint_every) or 250, 250),
                                 log=log,
                                 logfile=os.path.join(outdir, 'fetch_internals.log'))
    table = internals.load_ktable(cid)
    data = to_overrides(cid, rc, table)
    _save(_store_path(outdir, cid), data)
    log(f"deep field {cid}: {len(data['overrides'])}/{data['candidates']} resolved, "
        f"{len(data['unresolved'])} unresolved, {res['fetched']} fetched this run"
        f" -> {_store_path(outdir, cid)}")
    if not (res['per_contest'].get(cid) or {}).get('complete'):
        log(f'  (not complete yet - call build() again, or fetch_internals.py '
            f'--contest {cid}, to continue)')
    return data
