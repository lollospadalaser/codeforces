"""Which rating algorithm was live for a given contest.

Codeforces changed the system several times. The published Oct-2015 blog
(blog/entry/20762) only describes the last of these; applying it to earlier
rounds is simply wrong, so the pipeline takes its parameters from here.

Eras (boundaries from the round dates in contest.list, cross-checked by
reproducing contest.ratingChanges):

    before 2015-10-03   old, never published rule. NOT reproduced by this tool
                        (reverse-engineering attempts are on record as failures;
                        see blog/entry/18734). Reported as unsupported.
    2015-10-03 .. 10-24 v1: delta = trunc((need - r) / 3), ONE correction step
                        inc = trunc(-sum_top(delta) / s), s = round(4*sqrt(n)),
                        top by pre-contest rating, participant INCLUDED in the
                        need search. Reproduces 583/586/588 at 95-98% exact.
    2015-10-25 .. 04-05 v2a: delta = trunc((need - r) / 2), the documented
                        two-step correction (inc1, inc2), participant INCLUDED
                        in the need search (the pre-fix bug). 590: 64%, 610: 95%.
    2016-04-06 ..       v2b: same, participant EXCLUDED from the need search
                        (blog/entry/44214). 100% exact on 670/700/908/...
"""
TS_V1 = 1443830400      # 2015-10-03, Round 323
TS_V2A = 1445731200     # 2015-10-25, Round 327
TS_V2B = 1459900800     # 2016-04-06, self-exclusion fix
_ID_BOUNDARY = 327      # round-id fallback when a contest has no start time

_LEGACY = dict(name='legacy', divisor=2, self_excluded=True, style='v2',
               supported=False,
               note='pre-Oct-2015 rule, never published - not reproducible')
_V1 = dict(name='v1-2015-10', divisor=3, self_excluded=False, style='v1',
           supported=True,
           note='Oct-2015 system: /3 with a single inflation correction')
_V2A = dict(name='v2a-pre-2016-04', divisor=2, self_excluded=False, style='v2',
            supported=True,
            note='/2 with the two-step correction, self still counted (pre-fix)')
_V2B = dict(name='v2b', divisor=2, self_excluded=True, style='v2',
            supported=True,
            note='current: /2, two-step correction, self excluded')


def era_for(contest_id=None, start_ts=None):
    """Pipeline parameters for a contest. Never guesses across a boundary it
    cannot resolve: an unknown date on a pre-327 id is reported unsupported."""
    if start_ts is None:
        if contest_id is not None and int(contest_id) >= _ID_BOUNDARY + 73:
            return dict(_V2B)
        return dict(_LEGACY)
    if start_ts >= TS_V2B:
        return dict(_V2B, start_ts=start_ts)
    if start_ts >= TS_V2A:
        return dict(_V2A, start_ts=start_ts)
    if start_ts >= TS_V1:
        return dict(_V1, start_ts=start_ts)
    return dict(_LEGACY, start_ts=start_ts)


def describe(era):
    return (f"{era['name']} (/{era['divisor']}, self "
            f"{'excluded' if era['self_excluded'] else 'included'}, {era['style']})")
