"""High-level simulation entry point shared by the CLI tools.

Holds one built field context per contest so performance, delta and the local
calibration can be computed without rebuilding the O(n * |distinct ratings|)
seed table more than once per pass.
"""
from . import matching, rating


class Sim:
    def __init__(self, rc, place, self_rating, field_add=0.0, rows=None,
                 overrides=None, era=None):
        # era: cflib.eras.era_for(...); determines /2 vs /3, self inclusion and
        # the correction style. Defaults to the current system.
        self.era = era or dict(name='v2b', divisor=2, self_excluded=True,
                               style='v2', supported=True)
        if rows is None:
            rows = rating.internals_from_ratingchanges(rc, field_add, overrides)
        else:
            rows = list(rows)
        rows.append({'handle': '__self__', 'rank': place, 'internal': self_rating})
        self.rows = rows
        self.ctx = rating.build_ctx(self.rows)
        self.deltas, self.info = rating._pipeline(
            self.rows, self.ctx, self_excluded=self.era['self_excluded'],
            divisor=self.era['divisor'], style=self.era['style'])
        self.place = place
        self.self_rating = self_rating
        self.inc_total = self.info['inc1'] + self.info['inc2']

    def need(self, r):
        return rating.need_for(self.ctx, r, self.place, self.era['self_excluded'])

    def delta_at(self, r, offset=0.0):
        return (rating.trunc_div(int(round(self.need(r))) - int(round(r)),
                                 self.era['divisor'])
                + self.inc_total + int(round(offset)))

    def raw_delta(self):
        return self.deltas['__self__']

    def zero_move(self, offset=0.0):
        return rating.zero_move_rating(self.ctx, self.place,
                                       self.info['inc1'], self.info['inc2'], offset,
                                       self_excluded=self.era['self_excluded'],
                                       divisor=self.era['divisor'])

    def calibrate(self, samples):
        return rating.calibrate_offset(self.ctx, self.inc_total, samples,
                                       self_excluded=self.era['self_excluded'],
                                       divisor=self.era['divisor'])


def calibrate_for(sim, rc, standings, result, max_cal=120):
    """Measure the local bias of the simulation against real same-score
    participants. Returns dict(n, median, mean, p10, p90) or None."""
    gathered = matching.gather_same_score(result, rc, standings, max_n=max_cal)
    if not gathered or not gathered['samples']:
        return None
    cal = sim.calibrate(gathered['samples'])
    if cal:
        cal['window'] = gathered['window']
    return cal
