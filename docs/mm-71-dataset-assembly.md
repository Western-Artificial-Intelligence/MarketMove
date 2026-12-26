# MM-71: Assemble Validated Market Feature Dataset

Combines Kristina's hourly snapshots and market-state features (MM-68/69) with the
six-hour labels (MM-70) into one reproducible dataset, assigns event-grouped
train/validation/test splits, and records how it was built. It trains nothing.

Code: `data/assemble.py`, `data/dataset_schema.py`, `data/test_assemble.py`,
`data/validate_mm71_on_mm19.py`. Results: `docs/mm71_full_week_summary.json` (full week) and
`docs/mm71_validation_summary.json` (earlier sample run).

## How to run it

Two commands build the full-week dataset from Kristina's `hourly_features.parquet`. No
trade files are needed.

```
python data/labels.py   --snapshots hourly_features.parquet --from-snapshots --out output/labels
python data/assemble.py --snapshots hourly_features.parquet \
                        --labels output/labels/labels.parquet --out output/dataset
```

To load it for training:

```python
import sys; sys.path.insert(0, "data")
import pandas as pd, dataset_schema as D
df = pd.read_parquet("output/dataset/mm71_dataset.parquet")
train = df[df["dataset_usable"] & (df["split"] == "train")]
X, y = train[D.FEATURE_COLUMNS], train["delta_pp"]
```

Writes `mm71_dataset.parquet` and `mm71_split_manifest.json`. Options: `--train-frac`,
`--validation-frac`, `--split-salt`.

To reproduce the sample numbers from the real Sprint 1 files:

```
python data/validate_mm71_on_mm19.py \
    --sample "../sample_for_MM-19_v2.csv" \
    --trades "../trades_for_MM-19.parquet" \
    --out ../mm71_validation --max-horizon-gap-minutes 60
```

## The observation key

Kristina's grain is one row per market per hour, YES side. `(market_id, T)` identifies an
observation and is what MM-70 joins on. The assembled file adds `observation_id`, that
pair as one string (`m1@2026-02-01T00:00:00Z`), so a row can be named in a manifest or a
bug report without carrying two columns around.

The join is a left join from snapshots to labels. Every snapshot row survives, excluded
ones included, each carrying the reason it was excluded. The funnel is reconstructible
from the file without rerunning anything, which is the same decision MM-70 made.

`dataset_usable` is the column Sprint 3 filters on. It is true when Kristina's `eligible`
is true **and** my `label_eligible` is true. A snapshot with no matching label row leaves
`label_eligible` null, and null does not count as usable.

## Column dictionary

Every column carries exactly one role. `assemble.partition_columns()` raises on a column
it cannot place, so a column added upstream fails the build until somebody classifies it.
That is the mechanism behind the no-leakage claim; it is not a convention.

### Identifiers

| Column | Notes |
| --- | --- |
| `observation_id` | `market_id@T`, unique per row |
| `market_id`, `event_id` | strings. `event_id` is the split unit |
| `token_yes`, `token_no` | 75 to 78 digit strings. Never numbers |
| `T` | prediction time, top of the hour, UTC |

### Prediction-time features (the Sprint 3 model inputs)

All computable from trades at or before T.

| Column | Notes |
| --- | --- |
| `price` | YES probability at T. Also model 1, the trivial baseline |
| `price_dist_from_half` | how decided the market already is |
| `last_trade_age_s` | seconds from the last trade to T. Freshness, and a feature |
| `chg_1h_pp`, `chg_6h_pp` | **backward** windows ending at T |
| `volatility_6h`, `volatility_24h` | backward |
| `trades_1h/6h/24h`, `volume_usd_1h/6h/24h` | backward activity |
| `hours_to_end` | from PolyBench's scheduled `end_date`, which is unreliable |

**The naming trap.** `chg_6h_pp`, `volatility_6h`, `trades_6h` and `volume_usd_6h` are the
six hours *ending* at T. The MM-70 horizon is the six hours *after* T. Same number,
opposite direction. They are features, not leaks. Everything forward is named `*_horizon`
or `*_t_plus_6h`, which is what the leakage check keys on. This is the first thing a
reviewer will flag, so it is pinned by a test
(`test_backward_six_hour_windows_are_features_not_leaks`).

### Labels

| Column | Notes |
| --- | --- |
| `delta_pp` | `100 * (p_at_t_plus_6h - p_at_t)`, percentage points. The continuous target |
| `delta_logodds` | logit difference |
| `label_class` | UP / FLAT / DOWN under a ±1 pp dead band, exclusive |
| `significant_move` | `abs(delta_pp) >= 5` |

### Future-derived audit

Kept so a label can be explained and re-checked, deliberately separate from the features
so it cannot be handed to a model by accident.

`T_plus_6h`, `p_at_t_plus_6h`, `horizon_trade_ts`, `horizon_gap_s`, `trades_in_horizon`,
`volume_usd_in_horizon`, `resolves_within_horizon`.

### Quality and provenance

`eligible`, `excluded_reason` (Kristina's, about T), `label_eligible`,
`label_excluded_reason` (mine, about T+6h), `dataset_usable`, `last_trade_ts`, `end_ts`,
`insufficient_history_1h/6h/24h`.

Two staleness numbers exist and get confused. `last_trade_age_s` is the age of the price
at T, 1 hour threshold, hers. `horizon_gap_s` is the gap from the last trade to the T+6h
mark, 30 or 60 minute threshold, mine.

### Split

`split` (train / validation / test), `split_group` (the unit it was assigned to).

## Splits are grouped by event, and assigned by hash

**Why event and not row.** YES and NO tokens are near-perfect mirrors, so splitting them
across train and test leaks the answer. Related markets are one event at several strike
levels: three Puffpaw FDV thresholds, several Trump deportation brackets. The split unit
is `event_id` where there is one, and the market on its own otherwise.

A market with a null `event_id` becomes its own group rather than joining one big null
group, which is what a plain groupby would do and would drag unrelated markets into the
same split. The `market:` prefix keeps the two namespaces from colliding.

**Why hash and not shuffle.** The assignment is `blake2b(salt + group)` mapped to [0, 1)
and cut at the split fractions. A seeded shuffle of N groups reassigns most groups when
the N+1th arrives. A hash moves none of them. This dataset will grow, from the committed
sample to the full Feb 6-13 week to later months, and a train/test boundary that moves
between runs makes two Sprint 3 numbers incomparable for no visible reason.

The cost is that proportions come out approximate rather than exact, and lumpy when there
are few events. Measured below. `test_adding_new_events_does_not_move_the_old_ones` is the
test a shuffle would fail.

Changing `--split-salt` reshuffles everything. It should not be changed casually, and the
value used is recorded in the manifest.

## Results on the full Feb 6-13 week

Dataset version `mm71-v0.1+ad044d791ec1`, 60 minute staleness cap. Two builds from the
same inputs gave the same version.

| | Observations | Usable | Usable share | Markets (usable) | Events (usable) |
| --- | --- | --- | --- | --- | --- |
| All | 3,403,660 | 174,823 | 100% | 8,298 | 2,417 |
| train | 2,377,323 | 133,111 | 76.1% | 5,829 | 1,683 |
| validation | 510,211 | 17,779 | 10.2% | 1,276 | 348 |
| test | 516,126 | 23,933 | 13.7% | 1,193 | 386 |

The input holds 20,140 markets, 4,467 events and 40,280 tokens. At a 30 minute cap the
usable count is 139,098 (train 106,749, validation 12,986, test 19,363).

174,823 is lower than Kristina's 318,061 eligible rows because a row also needs a fresh
price six hours later. **Report the sample size as 2,417 events, not 174,823 rows.** Rows
from one event, one hour apart, are far from independent.

**The MM-72 validators pass** on both the prediction-time columns and the labels, run with
Nick's `validators.py` from PR #6 at `4fffdb6`. `validate_dataset()` runs them on every
build once that file is on the branch. Until then the manifest says they were not run.

### Two things Sprint 3 must account for

**Observation shares miss the 70/15/15 target.** Events were assigned 69.8 / 15.0 / 15.2,
almost exactly on target. Usable rows were not, because event sizes vary widely.

**Class balance differs between splits.**

| Split | UP | FLAT | DOWN |
| --- | --- | --- | --- |
| train | 13.0% | 73.1% | 13.9% |
| validation | 19.0% | 60.6% | 20.4% |
| test | 16.2% | 66.0% | 17.8% |

A model that always predicts FLAT scores 60.6% on validation and 66.0% on test. Raw
accuracy is therefore not comparable across splits. Compare against the trivial baseline
on the same split, or use a metric that does not depend on the class mix. The largest
event is also 13.2% of validation and 9.9% of test.

Neither was "fixed" by trying other salts. Picking the salt that gives the best-looking
split is a choice made after seeing the labels. If the team wants tighter balance,
stratify by event size, and decide that before any model is trained.

Both conditions are now printed as warnings on every build.

## Results on the MM-19 sample (earlier run, different grain)

`validate_mm71_on_mm19.py` runs the real Sprint 1 files through the MM-70 builder and then
assembly. One row per market at its PolyBench snapshot T, so 4,357 observations rather than
one per market-hour. The splits, the leakage check and the counting ladder are what will run
on the real hourly output; the row count is not.

At the 60 minute staleness cap:

| | Observations | Usable | Markets | Events | Tokens |
| --- | --- | --- | --- | --- | --- |
| Candidate | 4,357 | 2,154 | 4,357 | 1,451 | 8,714 |
| train | 3,120 | 1,567 | 1,567 | 554 | 3,134 |
| validation | 611 | 284 | 284 | 106 | 568 |
| test | 626 | 303 | 303 | 131 | 606 |

At the 30 minute cap: 1,626 usable, train 1,190 / validation 204 / test 232.

Both usable totals match MM-70 exactly (2,154 at 60 min, 1,626 at 30 min), which is the
check worth having: assembly does not quietly gain or lose a labelled row.

**Realised split shares**, against targets of 70 / 15 / 15:

| Cap | train | validation | test |
| --- | --- | --- | --- |
| 60 min | 72.8% | 13.2% | 14.1% |
| 30 min | 73.2% | 12.6% | 14.3% |

Within about three points at 1,451 groups. That is the hashing cost, and it is the whole
cost.

**Concentration.** The largest single event is 2.3% of train, 9.5% of validation and 6.6%
of test. No split is dominated by one event. The manifest flags any split where one event
exceeds 50%, and any split with no usable observations.

**Label distribution per split** at 60 min, usable rows:

| Split | UP | FLAT | DOWN |
| --- | --- | --- | --- |
| train | 285 | 973 | 309 |
| validation | 48 | 166 | 70 |
| test | 51 | 176 | 76 |

The mix is stable across splits, which matters because an imbalance that differs between
train and test would show up as a model result rather than as a data artifact.

## Versioning

The manifest records a `dataset_version` of the form `mm71-v0.1+<12 hex chars>`. The hex
is a blake2b digest over the construction parameters and every value in the dataset. Input
file names are included but local paths are not, so the same build on another machine gets
the same version. Two runs that produce the same version produced the same
dataset split the same way; any difference in inputs, parameters, columns or assignment
changes it. `SCHEMA_VERSION` is bumped by hand when the construction changes in a way that
makes an old file incomparable.

## What is not covered, honestly

- **The hourly file predates Nick's `<=` boundary change.** 1,341 rows closing exactly at
  T+6h are still marked eligible in it. MM-70 excludes them, so `dataset_usable` is not
  affected, but `eligible` on its own will change when the file is regenerated.
- **One week of data.** Every split covers the same Feb 6-13 dates. The splits test
  generalisation to unseen events, not to a later period.
- **No leakage check can prove a feature is backward-looking.** What is enforced is that
  the feature set is exactly the declared allow-list, that it is disjoint from the label,
  audit and identifier roles, that no feature name carries a forward-looking marker, and
  that an undeclared column fails the build. Whether `chg_6h_pp` genuinely only uses
  trades at or before T is guaranteed by MM-68/69 and its own mutation test, not by this
  module.
- **`category` is carried as a list, not encoded.** Categories stay a column and one
  model runs across all of them, so the encoding belongs to the model code.
- **Split fractions are approximate.** Stated above with numbers.

## Open items for the team

- **Split balance and class mix.** See the full-week results. Needs a decision before
  Sprint 3 trains anything.
- **The dead band.** The median absolute move in the usable rows is 0.200 pp, so 71% are
  FLAT at ±1 pp.
- **`dataset_schema.py` and `label_schema.py` should fold into MM-72.**
- **MM-73.** The MM-72 validators pass. Nick's integrated MM-73 checks are separate and have
  not been run on this output.
