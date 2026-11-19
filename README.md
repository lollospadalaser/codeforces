# Codeforces virtual-contest rating predictor

Predict the rating change (and "performance") you would get for your **virtual
contest** participations, using the **official Codeforces rating algorithm**,
validated against real rating data.

Three programs:

| file | what it does |
|------|--------------|
| `predict.py CONTEST_ID` | single virtual contest: performance + rating change (official formula, calibrated) |
| `virtual_history.py --since DATE` | all virtual contests since a date: performance series **and** simulated rating trajectory, CSV + plots (only rounds held at most `--max-age` before your run, default 1y) |
| `suggest_problems.py --since DATE` | unsolved problems from the rounds you virtually participated in, sorted by difficulty up to base rating + 400 (same `--max-age` window) |
| `fetch_internals.py --user H --since DATE` | one-time k-history backfill that switches contests to **exact** internal ratings (hours for whole fields, resumable, cached forever) |
| `bench.py --contests ID` | measures predicted vs official deltas on that contest (exact-field validation) |
| `verify.py` | validates the algorithm implementation against official `contest.ratingChanges` data |
| `rate_problems.py --problem 2283E` | difficulty estimate for ONE problem (accepts `2283/E` or a problem URL, and works for problems Codeforces has not rated yet); without it, `--show`/`--suspects`/`--calibrate`/`--rebuild` rate the problems of his rounds |

Everything is cached under `cache/` (safe to delete), outputs go to `out/`.

### The default (and best measured) configuration

`predict.py` / `virtual_history.py` always run the best pipeline found by
measurement - there is no "better mode" left to ask for:

1. **era** from the round date (`cflib/eras.py`): /3 + single correction for
   Oct-2015, self-included until the April-2016 fix, current system after;
   pre-Oct-2015 rounds are flagged as not reproducible;
2. **internals**: exact k-table values when the contest's table is complete,
   displayed ratings otherwise;
3. **field**: exact vs displayed chosen **per contest** by which one reproduces
   the round's own official deltas better (established users, exact truth);
4. **calibration**: median residual of real same-score participants,
   established accounts only (their displayed rating is their internal one).

Measured on 2100 targets / 44 contests: **delta MAE 1.08**, 64% exact, 90.6%
within +1, 98.7% within +10, worst over-prediction +6, worst under-prediction
-74 (`bench.py`, seed 20261021).

### What is kept on disk

`cache/` holds only what these tools read: `contest.list`, the
`contest.ratingChanges` / `contest.standings` / `contest.status` of the rounds
in your history, their `k_<id>.json` k-tables, `band_<id>.json`,
`problemset.problems` (problem ratings), your `user.info` / `user.status` /
`user.rating`, and `out/pick_state.json` (solved contests + per-round rated
flags for `pick_contest.py`). Everything else - 0.81 GB of per-handle
`khist__*.json`, standings of 50 unrelated contests, 335 unrelated
ratingChanges dumps, the one-off investigation scripts - was removed; any of it
is re-fetched and re-cached on demand.

A "no rating changes" answer is PROVISIONAL and never cached as a conclusion:
right after a round ends Codeforces answers `{"status":"OK","result":[]}` while
the rating update is still running (four such bodies from one afternoon now
return 8k-15k rows), and an unrated round answers HTTP 400 with a `FAILED`
body. Negative answers are re-requested after 30 min (`api.NEGATIVE_TTL`), the
name-derived band of a round without data is provisional too
(`bands.PROVISIONAL_TTL`), and `virtual_history.py` retries an ungraded round
for up to a week (`retry_pending`), so a virtual done minutes after a round
ends picks its real performance up on a later run instead of staying excluded
for ever.

## Quick start

```bash
cd ~/Desktop/Programmi/codeforces
.venv/bin/python predict.py 2241                 # latest Div.3 virtual
.venv/bin/python virtual_history.py --since 2024-01-01
.venv/bin/python suggest_problems.py --since 2024-01-01
.venv/bin/python verify.py                       # algorithm vs official data
```

The core library is pure standard library; only the PNG plots need
`matplotlib` (already installed in `.venv/`). The dependency-free HTML report
(`out/history.html`) works without it.

## How it works

### The algorithm (the implemented formula)

Faithful reimplementation of the published rating system:

* source: [blog/entry/20762](https://codeforces.com/blog/entry/20762) (Open
  Codeforces Rating System, updated Oct 2015) + the official recalculation
  code ([submission 13861109](https://codeforces.com/contest/1/submission/13861109))
  + the April-2016 self-exclusion bugfix (blog/entry/44214);
* exact semantics replicated, including Java integer arithmetic:
  * `seed_i = 1 + Σ_j P(j beats i)`, `P(a,b) = 1/(1+10^((r_b−r_a)/400))`
  * tie ranks are transformed to the *last member* of each tie run
    (`[1,2,2,2,5] → [1,4,4,4,5]`; tail block → n)
  * `m_i = sqrt(rank_i × seed_i)`; `need_i` = integer binary search in [1,8000]
    for the rating whose seed (own term excluded) equals `m_i`
  * `delta_i = trunc((need_i − r_i)/2)` (Java int division)
  * global correction `inc1 = trunc(−Σdelta/n) − 1`
  * top-group correction `inc2 = min(max(trunc(−Σδ_topk/k), −10), 0)`,
    `k = min(4·round(√n), n)`, top by pre-contest rating

### The prediction: official formula + calibration

Your virtual result (solved/penalty or score) is extracted from
`contest.status` (virtual rows never appear in standings), placed at the
would-be rank inside the official field, and the pipeline above is run. The
"performance" is the *zero-move rating*: the rating at which the final change
would be ~0 — exactly what you asked for.

Because the public API hides the *internal* ratings that Codeforces uses in
the calculation (see below), the simulation is **calibrated each run against
real participants who scored the same as you in that same contest**: their
true changes are known, so the residual bias of the model at your exact score
level is measured (typically a few points) and applied. The same-score
calibration is what makes the prediction essentially platform-consistent at
your level.

### Per-user state (incremental re-runs)

Every computed contest is cached in `out/users/<handle>.json` together with
everything needed to redraw the outputs (result, would-be place, calibrated
performance, and a `needRating(r)` lookup table that makes the rating-chain
step O(1)). A re-run therefore only computes contests it has not seen yet and
then just rebuilds the table/CSV/plots — running the same command twice takes
seconds the second time. New virtuals are detected via `user.status`
(`--refresh` re-reads your account data immediately, `--force` recomputes
every contest; deleting the state file starts from scratch).

### Round-age window (`--max-age`, default 1y)

A virtual mixes two dates: when the round was **held** and when **you ran it**.
A 2020 round done in 2026 has a rated range, a participant base and a problem
set that describe nothing about today, so `virtual_history.py` and
`suggest_problems.py` count a run only if the round was held at most
`--max-age` before your run. Excluded runs are printed with both dates and
their age (and marked `counted = no` in the CSV / `age_excluded` in the JSON):
they contribute no rating change and are not in the suggestion pool; their
performance is still computed and shown in the table and CSV, but they are
left out of the rating chain and of both plots. The window is written in time units —
`1y` (default), `6m`, `12w`, `90d`, or a bare number of days (months and years
are fixed 365.25-day units) — and `--max-age off` restores the old
"every virtual counts" career. On the current history the difference is not
cosmetic: the simulated rating is 2154 with no limit, 1679 at 2y, 1650 at 1y,
1600 at 6m (10 of 26 runs fall outside the one-year window, the oldest being a
2355-day-old Round 643).

Both views are charted on every run, so the window never has to be toggled to
see what it does: `out/history_performance.png` and `out/history_rating.png`
are the windowed career, `out/history_performance_all.png` and
`out/history_rating_all.png` are the same two series with every virtual
included, and `out/history.html` shows all four. With `--max-age off` the two
pairs are identical and the run says so.

### Problem suggestions

`suggest_problems.py` looks at every round you participated in **virtually**
since a date (detected from the `VIRTUAL` marker on your submissions, the same
enumeration as `virtual_history.py`), takes the round's full problem list
(standings API — difficulty ratings included; gym rounds have no accessible
problem list and contribute nothing), drops every problem you have ever
solved (an OK verdict anywhere in your whole submission history counts,
including outside virtual contests), and prints the rest sorted by
difficulty, easiest first, up to `base + 400` by default — where *base* is
the final rating of the virtual-history simulation (the rating-change chain;
run `virtual_history.py` first to build/refresh it — `--start` overrides the
chain start; without a state the internal rating is used with a note;
`--rating` overrides everything). The chain is re-walked here with the same
`--max-age` window, so the base and the pool always come from the same set of
rounds. Adjust the window with `--threshold`, add a
floor with `--min`. A clickable CSV lands in `out/suggested_problems.csv`.

### Exact mode: true internal ratings

The official calculation runs on internal ratings (displayed + pending upgrade
while an account is inside its first 6 rated contests). `--exact` reconstructs
them via one cached `user.rating` call per handle (see `cflib/internals.py`),
upgrades all numbers to the exact calculation, and prints the fast-vs-exact
difference. See `RESEARCH_hidden_layer.md` for the known modern-era residual
(the last few points of difference vs the official 2025/2026 numbers, under
investigation, with all of the evidence and ruled-out hypotheses collected
there).

The default (fast) calculation reconstructs sub-1400 accounts' internal
ratings with a heuristic and corrects the residual bias with the same-score
calibration. The exact mode removes the guesswork: the internal rating of
every participant is recovered exactly from their rated-contest count k
(`internal = displayed + PENDING[min(k,6)]`, blog/entry/77890), which is one
`user.rating` call per handle — tens of thousands of handles for whole
Div.2/Div.3 fields, so hours per contest at the polite rate, but every
response is cached permanently and one fetch serves every contest containing
that handle. Later rounds only ever refetch accounts still inside their first
6 rated contests: for everyone else the count can only grow past the cap, so
their internal = displayed is fixed forever. Fetches are checkpointed
(resumable; Ctrl-C is safe) and the k-tables live in `cache/k_<id>.json`.

**The flow** (what the tools do): just run the script — you immediately get
the fast rating/plots, then it fetches whatever k-histories are missing
(hours on new contests; resumable, Ctrl-C safe), rewrites the outputs with
the exact numbers and prints the difference. `--fast` skips the fetch for a
quick approximate pass.

```bash
.venv/bin/python virtual_history.py --since 2024-01-01        # does everything
.venv/bin/python virtual_history.py --since 2024-01-01 --fast # quick, approximate
# or fetch per contest, chunked: fetch_internals.py --contest 2241 --limit 5000
```

When a contest's k-table completes, every tool switches that contest to the
exact field **automatically** on the next run (`predict.py` even recomputes
cached results for you; `--force` does it immediately). The run redraws the
plots with the exact values and prints the per-contest values. The plots draw a
single series: each contest already uses the field that measured better for it,
so there is no second curve to overlay.
`bench.py --contests ID --variants exact_window exact_pure` then proves the stack: it
compares every participant's real internal change against the simulation and
prints the exact-match percentage.

### The internal-rating discovery (important for accuracy)

Since June 2020 ([blog/entry/77890](https://codeforces.com/blog/entry/77890)),
new accounts have a **displayed** rating that *lags behind* the **internal**
rating used by the calculation:

* everyone starts internally at **1400**;
* the display shows 0 after registration and only catches up through fixed
  promotions paid at the end of each of your first six rated contests:
  **500, 350, 250, 150, 100, 50** (total 1400).

So `internal = displayed + pending`, with pending = `{0 contests: 1400,
1: 900, 2: 550, 3: 300, 4: 150, 5: 50, 6+: 0}`, and the *displayed* change in
a round = internal change + that round's promotion.

For **your account** (`lollospadalaser`): displayed 453, 1 rated contest →
**internal 1353**. If you compete rated right now, the displayed change you'd
see includes the **+350** promotion of your second rated contest. All tools
use the internal rating by default (`--rating` overrides).

The public API does not expose internal ratings for other users, which is
exactly why method B needs its calibration step; for accounts with ≥6 rated
contests display = internal and everything is exact.

### Data caveats (honest list)

* **Unrated/gym/mirror contests** (your ICPC team virtuals and mirrors): the
  platform never computed ratings for them — no rating change can exist; they
  are listed in the report but excluded from the series.
* **2026-era standings are a partial view**: the bare `contest.standings` API
  for current rounds returns ~60-75% of the rated field (some view subset,
  densely re-ranked). The would-be rank is therefore interpolated from
  (subset position → official rank) pairs; this adds a few rank points of
  uncertainty (rank ⇒ ~1-2 rating points when the field is large).
* **Skipped participants**: if a competitor's submissions get skipped
  (cheating verdicts) after rating publication, their published rank row no
  longer matches the rank used in the calculation. Rare; affects no more than
  a handful of participants, but it can nudge the field-wide corrections.
* **±1 wiggle**: for about 2.5% of participants the integer binary search
  lands one step different from the platform (floating-point boundary
  effects); this is invisible at the level of your own prediction.

## Measured accuracy (verified on this machine)

Reproduction of official `contest.ratingChanges` with `verify.py`:

| contest | field size | exact |
|---|---|---|
| 1229 (Div.1, 2019) | 658 | **100.0%** |
| 1151 (Div.2, 2019) | 4735 | **100.0%** |
| 908 (Good Bye 2017) | 6691 | **100.0%** |
| 1119 (Global Round 2, 2019) | 4753 | **100.0%** |
| 1305 (Ozon Tech 2020) | 7420 | **100.0%** |
| 1749 (Edu, 2022) | 12530 | −3..−6 for established users; −20..−25 for accounts with <6 rated contests left uncorrected* |
| 2266 (Div.3, 2026) | 20851 | −1..−7 for established users* |

\* the modern-era residual is a small hidden adjustment in the official 2025+ system
(detailed in `RESEARCH_hidden_layer.md`); with true internal ratings the model
lands within a few points everywhere. `bench.py --contests ID` validates a
single contest with the real internals once its k-table is complete.

On the newest contest (2241), three independent estimates of the performance
of the same virtual result **agreed within 7 points**: the calibrated
simulation = 1481, an independent regression over all 116 real same-score
participants = 1475, and a direct score-match cross-check = 1474.

Typical envelope: **±10-20 rating points** for both performance and rating
change on modern contests; better on older ones.

### Is the same-score calibration worth it? (measured)

The tool adds a median residual measured on real participants who scored ~the
same as you. Measured against official data (predicted delta vs official
delta, established participants, 250 sampled targets per contest):

| setup | contests | mean delta MAE |
|---|---|---|
| fast field, pure formula | 908/1119/1305/1397/1624/1720/1944/2038/2113/2266 | 3.30 |
| fast field + same-score calibration | same | **0.91** |
| fast field + oracle field-wide bias | same | 1.79 |
| exact internals, pure formula | 13 contests, 2022-2026 | 11.81 |
| exact internals + field-wide bias | same | 3.49 |
| exact internals + same-score calibration | same | **2.26** |

Two conclusions baked into the code: the local same-score window beats a
global bias (the residual varies with rating), and the calibration must run
**in the exact pass too** — the exact field still carries the hidden-layer
residual, which is large in recent rounds (measured −5..−29 points).

Performance accuracy, checked on the only exact ground truth that exists —
participants whose official internal delta is exactly 0, so their internal
rating *is* the performance of their place (294 such anchors, contests
1944/2113/2254/2276): MAE **47.4 → 21.9** with the calibration applied.

### Eras: the algorithm changed, so the pipeline does too

`cflib/eras.py` picks the parameters from the round's date (round id as a
fallback) and `predict.py` prints which era it used:

| rounds | formula | exact reproduction |
|---|---|---|
| before 2015-10-03 | old, never published | **not reproducible** (warned, indicative only) |
| 2015-10-03 .. 10-24 | `/3`, one correction step `inc = trunc(-sum_top(d)/s)`, `s = round(4*sqrt(n))`, self **included** | 583: **97.8%**, 586: **97.1%**, 588: **98.0%** |
| 2015-10-25 .. 2016-04-05 | `/2`, two-step correction, self **included** (pre-fix) | 590: 64%, 610: **94.7%** |
| 2016-04-06 .. | `/2`, two-step, self **excluded** (blog/entry/44214) | 670/700/908/1151/1229/1305: **100%** |

Before this, applying the modern formula to those rounds gave ~2% exact;
`bench.py --contests 583 586 588 590 610 670 700` now measures **MAE 0.06**
on pre-2016 rounds (was 21.8). The residual on the modern era is the
undocumented adjustment described in `RESEARCH_hidden_layer.md`.

### Pick a random round to practise

`pick_contest.py` draws a round you have **never solved a problem in**:

```
pick_contest.py                              # random round, any division
pick_contest.py --first                      # earliest unsolved round from --since
pick_contest.py --first --since 2022-01-01 --div div2   # first unsolved Div. 2
pick_contest.py --div div2,edu --first       # first unsolved Div. 2 OR Educational
pick_contest.py --div div2 --since 2020-01-01
pick_contest.py --div div3 div4 --count 3    # spaces work too
pick_contest.py --list                       # the whole eligible pool
```

`--div` takes several divisions at once, comma-separated (`--div div2,edu`, the
same shape as `apick.py --type abc,arc`) or space-separated (`--div div2 edu`):
the pool is their union, and `--first` orders that whole union chronologically,
so a mixed selection hands back the earliest round of *any* selected series,
not the earliest of each.

Rules: finished rounds only, starting on/after `--since` (default: exactly one
year before the day the script runs, so the window rolls forward on its own),
in the requested division(s) (default any), with zero accepted submissions from
the handle (any verdict-OK submission counts, practice/virtual included), and **a
Div. 2 pick is never a round that also had a Div. 1** - split legs and
`Div. 1 + Div. 2` rounds are excluded by matching the round name before the
bracket. Educational rounds are their own series (`--div edu`), not Div. 2.
`other` (ICPC finals, marathons, special rounds - about 40% unrated) is only
included when asked for explicitly.

`--first` turns the draw into a chronological catch-up: instead of a random
round it takes the **earliest eligible round on/after `--since`** (the pool is
date-sorted, so `--count N` gives the N earliest untouched rounds in order).
Unrated rounds are still skipped; only the rounds actually walked get their
rated check.

Caching, so the network is touched once for old data and once per new
submission: `out/pick_state.json` holds the solved-contest index and a
per-contest rated flag. The first run does one full `user.status` pull; after
that a 100-submission probe per run says whether anything new arrived, and only
then is the index rebuilt. Rated-ness is fetched once per contest, ever.

Verified against the API (2019-01-01 onward): Div. 2 pool 244 with **0 rounds
that also ran a Div. 1** and **0 with a solved problem**; pools div1 140,
div3 121, div4 26, edu 124, combined 61. Mixed selections (2025-01-01 onward):
`--div div2,edu` = 72 rounds [div2 52, edu 20] and the full explicit list
`div1,div2,div3,div4,edu,combined` gives exactly the same 154 rounds as `any`.

### Rated ranges (division limits)

Codeforces rates a round only inside a rating range: Div. 4 rounds rate
below 1400, Div. 3 below 1600, the Div. 2 leg of a split round below 1900
(the Div. 1 leg takes 1900+), a standalone Div. 2 below 2100, and
combined/Div. 1 + Div. 2 rounds rate everyone. The tools derive each round's
range automatically from its own rating changes (`cflib/bands.py`; cached in
`cache/band_<id>.json`, manually overridable there). In the simulated career
a virtual whose simulated rating sits outside the range is **not rated**:
the rating is left unchanged, the entry is dropped from the rating plot and
its delta shows as `unrated` — but its performance is still computed and
plotted, and the would-be delta is kept in the CSV (`delta_if_rated`).

## Outputs of `virtual_history.py`

* printed table + `out/virtual_history.csv` + `out/virtual_history.json`
* `out/history_performance.png` — zero-move performance per contest (the
  "performance mode")
* `out/history_rating.png` — simulated rating trajectory (the "rating-change
  mode": starting rating defaults to the first contest's performance,
  `--start N` overrides; each next rating = previous + simulated change)
* `out/history.html` — dependency-free report with both charts

## Credits

* MikeMirzayanov — [Open Codeforces Rating System](https://codeforces.com/blog/entry/20762)
  and the official recalculation code (submission 13861109)
* QAQrz/Codeforces-Rating-System, meooow25/carrot, farbodsz/cf-rating-calc —
  cross-checked open-source ports of the same algorithm
* blog/entry/77890 — the 2020 new-account rating scheme
