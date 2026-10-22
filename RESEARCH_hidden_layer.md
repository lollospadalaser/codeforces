# The modern-era residual ("hidden layer") — investigation notes

Status: OPEN. Our pipeline reproduces pre-2020 contests exactly (verify.py: 5/5 at
100%), and handles the 2020 new-account scheme via true internals
(internal = displayed + PENDING[k]), but for 2025/2026 contests a systematic
residual remains: `official_delta - model_delta` is negative.

## Measured facts (contest 2247, full exact field, k-table complete)

Residual by rank decile (official − model):

    0-10%    +0.0
   10-20%    -3.0
   20-30%    -4.5
   30-40%    -6.0
   40-50%    -7.0
   50-60%    -7.0
   60-70%    -8.0
   70-80%    -7.0
   80-90%    -5.0
   90-100%   -1.0

- median overall −5, mean −5.02/head; total extra deflation ≈ −59.6k on 11,858 people.
- By k: k=0 → −1; k=1..6 → −4..−6; k≥6 → −6 (medians).
- 2D (own × depth): worst ≈ −14 at (own 0-700, depth 70-80%);
  residual ≈ 0 for own ≥ 1900 at any depth, and ≈ 0 for the 0-solver tail.
- Inverting to an "effective own" (own' such that need_for(own', place) matches
  the official delta): shift = own' − own ≈ +30 flat across own for depth 40-80%,
  smaller at shallow depth, → 0 for high own at the top; **k=0 is exactly 0
  everywhere** (shift +0.5..+1.5).
- Inverting to an "effective place": official place ≈ ours + dome(place),
  max ≈ +344 at ~55% depth (≈ 4√n / n scale? 4√11858/n ≈ 0.037; not yet
  discriminated), ~0 at both extremes.

## Ruled out (each tested on 2247 with the exact k-table)

- Field value variants for ramping accounts: exact (display+pending), display,
  display+150, flat 1400 — none flatten the dome (each shifts it, sign/size wrong).
- Tie structure: rc.rank runs == (points, penalty) runs in the standings;
  points-only groups are not coarser; last-member transform validated by 1229.
- Corrections: inc1 / top-group inc2 / promotions reproduce exactly (known
  "mathematically impossible deflation" is in addition to them).
- Separate standings view of this era hides k<6 accounts (716/716 first-timers,
  90% of k in 1..5); a stable-only field does not reproduce official deltas
  either. The rc rank column is the all-inclusive ranking.
- Global shifts, half-shifts, blends of field variants: the official sits above
  all field variants at mid depth — consistent with a per-person correction in
  need/own space, not a field-composition effect.

## External corroboration

- cf/blog/entry/154911 (6 weeks old): independent implementation reaches the same
  conclusion ("systematic bias", "mathematically impossible deflation"; errors
  correlate with share of new accounts; S1 everywhere ≈ 0). No public solution.
- cf/blog/entry/154620: community-measured rating deflation ≈ 150-190 points in
  the "AI period" (2025-2026) — same era.

## Open hypotheses (untested / partially tested)

1. Hidden extra adjustment was introduced somewhere between 2022 and 2026
   (1749 fetch queued to date it: if 1749 shows the dome, it existed back then).
2. n-scaling of the +30 shift: compare a ~20k contest (2241/2244/2236) vs a ~12k
   contest (2247/2250) to separate "constant ~30" from "≈0.037×800".
3. A per-person need correction shaped by (own, place) — fit empirically only
   after >=2 more contests replicate the shape.

## Validation-path fixes (2026-10-01)

Two defects in the *validation* code (not the model) that exaggerated errors:

1. `validation_samples` fed the **raw** competition rank into the need search;
   the official algorithm (and the rest of our pipeline) uses the
   **last-member tie transform**. For the huge tail tie-run this alone caused
   up-to ~±100-300 phantom errors (e.g. TheWorse 2247: need 494 with raw rank
   vs 204 with the transform; official implies 206). Fixed: samples now carry
   the transformed place; exact_check also validates against a phantom-free
   field context (the Sim's synthetic '__self__' row was polluting the seed
   table). After the fix, exact_check and analyze_residual agree to the digit
   (2247: mean -5.02 both; worst |err| -144 -> -98; exact% 4.45 -> 7.07).
2. Remaining individual outlier classes (rare, real):
   - ~0-3 per contest: young accounts (k=1-5) with internal well above the
     field top finishing deep (-70..-200 more negative than the formula);
   - 2236 rookies: 5 cases at d1 < -300 (official), rest of rookies match
     the model to the digit (floors -141..-147 agree); likely skip/penalty
     cases, not a general rule.
   The model's own-convention for rampers (display + PENDING[k]) was
   re-confirmed empirically against display, PENDING[k+1], PENDING[k-1]
   (median -9 vs -47/+43/-102 on 2244).

## Fast vs exact, same field (contest 2247, official internal deltas)

                        +-1      +-5     median   mean
  fast (display field)   rampers   3.5%    9.9%   -28.0   -63.5
  exact (true internals) rampers  31.1%   63.5%    -4.0    -3.97
  fast (display field)   stable    8.6%   38.4%    +8.0    +9.36
  exact (true internals) stable   14.2%   45.3%    -6.0    -5.45

## Worst-user anatomy (all six contests, 100,049 participant-rounds)

- |err| >= 25: 287 (0.29%); >= 50: 142; >= 100: 70. Three distinct classes:
  1. **Pre-2020-scheme "hybrid" accounts (~46)**: accounts with old-era rated
     contests (2014-2019) whose ramp restarted at the 2020 transition. The
     pending slot shifts by -2 while they are inside the ramp. FIXED via
     `kadj_before`/`slot_for`: group error was median -99/mean -110, now
     ~med +20/mean +17; e.g. MrProcrastinator -182 -> ~0. The promotion paid
     in a round still uses the RAW round count (k), only PENDING[] uses the
     adjusted slot - keep those two separate.
  2. **The 2236 round event**: ~150-200 people in round 1103 (Div. 3) ONLY,
     all k (0..54), official deltas 50-320 more negative than any formula
     variant; every account is normal in every other round. Looks like a
     CF-side post-round penalty/recalculation sweep; not reproducible.
  3. Everywhere else the residual is the usual hidden-layer dome.


## Independent corroboration (2026-10-22)

1. **The deflation floor is provably violated.** The published corrections bound
   the mean delta from below: `inc1 = trunc(-sum/n) - 1` and `inc2 >= -10`, so a
   round's mean internal delta cannot be below about -11. Measured on the 13
   contests with a complete k-table (internal delta = displayed delta - PROMO[k+1]):

   | contest | 1624 | 1720 | 1944 | 2113 | 2227 | 2236 | 2241 | 2244 | 2247 | 2248 | 2250 | 2254 | 2276 |
   |---|---|---|---|---|---|---|---|---|---|---|---|---|---|
   | mean internal delta | -25.9 | -12.7 | -14.4 | -15.5 | -20.2 | -20.8 | -21.5 | -20.5 | -15.3 | -13.6 | -16.5 | -22.7 | -16.6 |

   13/13 violate the floor. So there is an **undocumented per-round negative
   adjustment**, magnitude ~2-15 points of mean shift, on top of inc1/inc2.
   Reproduce with `/tmp/cf_deflation2.py` logic (bench.py has the same residual tables).

2. **An independent implementation reports the same thing.**
   [blog/entry/154911](https://codeforces.com/blog/entry/154911) ("Inconsistencies
   in Codeforces rating system.", 2025): *"Exact implementation of CF rating
   system described in original blog yields systematic bias... all calculations
   are done with True rating, which accounts for ramp-up offset"* — i.e. POSITIVE
   bias with true internals, exactly our +6 on established users, and *"lots of
   Codeforces rounds have mathematically impossible deflation"*. Same conclusion,
   no mechanism identified; the author explicitly asks CF to confirm a hidden
   mechanism. (Unanswered as of this writing.)

3. Consequence for the tool: the adjustment cannot be derived from the published
   formula, but it CAN be measured per contest from that contest's own official
   deltas — which is exactly what the same-score calibration does. Measured on
   44 contests / 2100 established-user targets (`bench.py`): pure formula MAE
   4.32 -> **1.08** with the calibration (64% exact, 90% within +-1, 1.3% > 10).

## Era note

Pre-Nov-2015 rounds are a *different* algorithm, not a variant: toggling the
April-2016 self-exclusion off (the `self_excluded=False` flag in cflib.rating)
changes nothing measurable (2012-2014 MAE 20.8 -> 20.9 with/without). Bench
`--contests 100 200 300 400 450 500 550 585` reproduces the gap (MAE 20-58
uncorrected, 8-41 with calibration, vs 0.0-0.5 for 2015-12+).

## Tooling


- `bench.py --contests <id> --variants exact_pure exact_window fast_window` prints
  the residual error of every model variant on that contest (this replaced the
  one-off `analyze_residual.py` / `exact_check.py`, both removed).
- `fetch_internals.py` builds/extends k-tables.
- k-tables: `cache/k_<id>.json` (the only per-handle data kept; the old
  `khist__*.json` cache was removed - the k-table answers the same question
  offline).
