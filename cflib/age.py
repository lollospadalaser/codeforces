"""How old a round may be when you run it virtually ('--max-age').

A virtual contest mixes two dates: when the round was HELD and when YOU ran
it. Six years apart, the round's meta, its rated range and the difficulty of
its problems no longer describe today's field, so a career built from such
runs inflates the noise instead of the signal. The window here answers one
question only: is `run_ts - round_start` within the allowed age?

    --max-age 1y      (default) a round counts only if it was held at most
                      one year before the day you ran it
    --max-age 90d / 12w / 6m / 365      days, weeks, months, years, or a bare
                                        number of days
    --max-age off     no limit (the old behaviour)

Months and years are fixed lengths (365.25 days / that twelfth), so the
window never depends on which calendar dates it straddles.
"""
import re

YEAR_S = 365.25 * 86400.0
_MONTH_S = YEAR_S / 12.0
_UNITS = {'d': 86400.0, 'w': 7 * 86400.0, 'm': _MONTH_S, 'y': YEAR_S}
_OFF = {'', 'off', 'none', 'no', 'all', '-', 'unlimited'}
_SPEC = re.compile(r'^(\d+(?:[.,]\d+)?)\s*([a-zA-Z]?)$')


def parse_max_age(spec):
    """'1y' -> seconds; 'off'/'none'/0 -> None (no limit). Raises ValueError."""
    if spec is None:
        return None
    s = str(spec).strip().lower()
    if s in _OFF or s == '0':
        return None
    m = _SPEC.match(s)
    if not m:
        raise ValueError(f'--max-age: cannot read {spec!r} - use 1y, 90d, 12w, 6m, '
                         f'a number of days, or off')
    n = float(m.group(1).replace(',', '.'))
    unit = m.group(2) or 'd'
    if unit not in _UNITS:
        raise ValueError(f'--max-age: unknown unit {unit!r} in {spec!r} '
                         f'(d=days, w=weeks, m=months, y=years)')
    if n <= 0:
        return None
    return n * _UNITS[unit]


def fmt_age(seconds):
    """12096000 -> '140d' (the human form used in the printed window)."""
    if seconds is None:
        return 'off'
    if abs(seconds - YEAR_S) < 1e-6:
        return '1y'
    for unit, size in (('y', YEAR_S), ('m', _MONTH_S), ('w', 7 * 86400.0)):
        if seconds >= size and abs(seconds / size - round(seconds / size)) < 1e-9:
            return f'{int(round(seconds / size))}{unit}'
    return f'{seconds / 86400.0:.0f}d'


def contest_start(r, meta_fn=None):
    """The round's own start epoch, read once and kept on the record.

    Records computed before this field existed fall back to the cached
    contest.list (`meta_fn`) so an old state file needs no recompute.
    """
    ts = r.get('contest_start_ts')
    if ts is None and meta_fn is not None and r.get('contestId') is not None:
        try:
            ts = (meta_fn(r['contestId']) or {}).get('startTimeSeconds')
        except Exception:
            ts = None
        if ts is not None:
            r['contest_start_ts'] = ts
    return ts


def split_rows(rows, max_age, meta_fn=None, run_key='date_ts'):
    """Mark and split records by run-vs-round age.

    Returns (kept, excluded, unknown) where `unknown` counts the records kept
    only because a date is missing (never drop a round silently - an unknown
    round is far more likely a data gap than a six-year-old contest).
    Each record gets `age_days`, and excluded ones `age_excluded = True`.
    """
    kept, excluded, unknown = [], [], 0
    for r in rows:
        r.pop('age_excluded', None)
        r.pop('age_days', None)
        if not max_age:
            kept.append(r)
            continue
        org = contest_start(r, meta_fn)
        run = r.get(run_key)
        if org is None or not run:
            unknown += 1
            kept.append(r)
            continue
        gap = float(run) - float(org)
        r['age_days'] = round(gap / 86400.0, 1)
        if gap > max_age + 1e-6:
            r['age_excluded'] = True
            excluded.append(r)
        else:
            kept.append(r)
    return kept, excluded, unknown
