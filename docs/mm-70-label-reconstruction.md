# MM-70: Six-hour label reconstruction on hourly snapshots

Owner: Munadir. Sprint 2. Generalizes MM-19 from PolyBench's fixed snapshot timestamps to
arbitrary T, against Kristina's hourly snapshots (MM-68/69).

| File | What it is |
| --- | --- |
| `data/labels.py` | The label builder and the coverage reporting |
| `data/label_schema.py` | Every column name MM-70 adds |
| `data/exchange_rows.py` | The `exchange_row` derivation and the audit that keeps it honest |
| `data/test_labels.py` | 28 tests, fixtures only, no data files needed |
| `data/validate_mm70_on_mm19.py` | Runs the builder over the real Feb 6-13 sample |
| `docs/mm70_validation_summary.json` | Output of that run, the numbers below |

## What it produces

One row per `(market_id, T)`, holding the join keys plus forward-looking columns only. It
joins onto `hourly_features` on `(market_id, T)` and adds nothing that already exists
there.

| Column | Meaning |
| --- | --- |
| `market_id`, `event_id`, `T` | Join keys. `event_id` is carried for event-level counts and MM-71's splits |
| `T_plus_6h` | T plus the horizon |
| `p_at_t` | Copy of `hourly_features.price`, so the delta can be checked without the join |
| `p_at_t_plus_6h` | YES-side price of the last trade at or before T+6h |
| `horizon_trade_ts` | Timestamp of that trade |
| `horizon_gap_s` | Seconds from that trade to the T+6h mark |
| `trades_in_horizon`, `volume_usd_in_horizon` | Activity in (T, T+6h] on either token |
| `resolves_within_horizon` | Scheduled close at or before T+6h |
| `delta_pp` | `100 * (p_at_t_plus_6h - p_at_t)`, percentage points |
| `delta_logodds` | `logit(p_at_t_plus_6h) - logit(p_at_t)` |
| `label_class` | UP / FLAT / DOWN under the dead band |
| `significant_move` | `abs(delta_pp) >= 5` |
| `label_eligible`, `label_excluded_reason` | Null reason when eligible |

`horizon_gap_s` is deliberately not called staleness. There are two different staleness
numbers on this pipeline and they get confused. Kristina's `last_trade_age_s` is how old
the price at T is, with a one hour threshold. `horizon_gap_s` is how far the last trade
sits from the T+6h mark, with a thirty minute threshold. They are separate knobs.

### What a model may never see

`label_schema.FUTURE_DERIVED_COLUMNS` lists every column computed from trades after T.
MM-71 drops that whole list from the feature matrix. `label_eligible` and
`label_excluded_reason` are in it on purpose: whether a row got a usable label depends on
trading that happened after the prediction moment, so they are row filters, not features.
Using them as inputs would leak.

## The interface with MM-68/69

The price at T comes from Kristina's `price` column. The price at T+6h comes from
`pipeline.price_at()`, which is the same function that produced it. Pricing is never
reimplemented in `labels.py`, and there is a test that fails if anyone adds a price
function to it. If the two ends used different rules, the difference between them would
be measuring the method rather than the market.

There is a stronger check than reading the code. For every row whose horizon lands on
another snapshot in the grid, `p_at_t_plus_6h` must equal that later snapshot's `price`
exactly. `test_horizon_price_equals_the_snapshot_price_six_hours_later` asserts it.

## Rules, and why

Rejection reasons are checked in order and the first match wins.

1. `no_price_at_t`. No price at T, so there is no starting point and no delta.
2. `resolves_within_horizon`. The market closes at or before T+6h.
3. `no_price_at_horizon`. No trade at all at or before T+6h.
4. `no_trade_in_horizon`. No trade inside (T, T+6h], so the price at the horizon is just
   the price at T carried forward. That move is a measurement of nothing.
5. `stale_horizon_price`. The last trade is further than the cap from the T+6h mark.

Nothing is dropped. Rejected rows stay in the output with their reason, so the funnel can
be rebuilt from the file without rerunning anything.

**Last valid trade, not VWAP and not nearest trade.** Measured in Sprint 1 across 9,485
tokens. VWAP over plus or minus 15 minutes of the mark is computable for only 24% of
tokens, because most have no trade that close. Where both are defined they agree to a
median absolute difference of 0.0002. Nearest trade differs from last trade for 28% of
tokens with a median difference of zero, and it can pick a trade from after the horizon,
which is leakage. Last valid trade wins on coverage and cannot look forward.

**Window boundaries.** The horizon is (T, T+6h]. A trade exactly at T belongs to the past,
a trade exactly at T+6h belongs to the horizon. This matches the convention Kristina uses
for the feature windows. Both are tested.

**Dead band is exclusive.** A move of exactly +1.0 pp is FLAT.

## Results on the Feb 6-13 sample (superseded by the full week below)

`data/validate_mm70_on_mm19.py` runs the builder over `sample_for_MM-19_v2.csv` and
`trades_for_MM-19.parquet`: 9,485 tokens, 1,790,834 trades. PolyBench's snapshot times are
not on the hour (02:21:25, 15:53:17 and so on), so this also demonstrates arbitrary T,
which is harder than the hourly grid.

4,357 of the 5,128 markets have both a YES and a NO token in the sample and can be built
at Kristina's grain. The remaining 771 markets have only one side present, which is a
consequence of the grain change, not a bug. 946,790 trades map onto those markets.

### Coverage at the three required thresholds

| Cap | Usable rows | % of 4,357 | Markets | Events | UP | FLAT | DOWN | Median gap |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 15 min | 1,159 | 26.6% | 1,159 | 475 | 18.6% | 61.2% | 20.3% | 279 s |
| 30 min | 1,626 | 37.3% | 1,626 | 629 | 17.8% | 61.3% | 20.8% | 482 s |
| 60 min | 2,154 | 49.4% | 2,154 | 791 | 17.8% | 61.0% | 21.1% | 776 s |

Rejection reasons at the 30 minute cap: usable 1,626, stale horizon price 2,374,
resolves within horizon 192, no price at T 165, and nothing lost to the other two rules.
Staleness is the binding constraint, exactly as it was in Sprint 1.

### Three things worth reading off that table

**Moving to the market grain roughly doubles usable coverage.** Sprint 1 got a usable
label for 24% of tokens at a 30 minute cap. The same cap now yields 37.3% of market rows.
Pricing a market from the trades on both of its tokens, rather than each token alone,
means a quiet YES side can borrow evidence from an active NO side. The grain change was
made for other reasons, but it improved label quality as a side effect.

**Loosening the cap to 60 minutes is close to free.** It adds 528 rows, 32% more data, and
162 more independent events. The label mix moves by less than half a percentage point.
Median move size is 0.600 pp at 60 minutes against 0.606 pp at 30. Luke asked at the
Nov 29 standup for this to be tested rather than assumed: the evidence says 30 minutes is
costing us a third of the dataset and buying nothing measurable. Recommendation is to run
Sprint 3 at 60 minutes and keep 30 minutes as a sensitivity check. This should be a team
decision, not mine, since it sets the dataset size.

**The 5 pp threshold still cannot be the primary cutoff.** At the 30 minute cap, plus or
minus 1 pp gives 17.8 / 61.3 / 20.8, plus or minus 2 pp gives 11.9 / 74.4 / 13.7, and plus
or minus 5 pp gives 5.4 / 86.9 / 7.7. Sprint 1 measured 86.3% FLAT at 5 pp on a completely
different grain and this run independently reproduces it at 86.9%. 1 pp is the dead band,
5 pp is the `significant_move` flag.

### The 2,314 versus 2,394 discrepancy

MM-70 acceptance criterion. The Sprint 1 answer stands: the staleness table filtered only
on having a fresh price at T+6h, while the funnel also required a price at T. The 80
tokens in between had no trade at all in the 24 hours before T, so there was no starting
price and no delta could be computed. 2,314 was the correct number.

The fix is structural rather than a one-off correction. `no_price_at_t` is the first rule
checked, and `coverage_report()` applies the full rule stack at every threshold instead of
filtering one end, so the funnel and the coverage table cannot drift apart again. The
summary reports the size of that class explicitly: on this sample it is 7 rows at 15
minutes, 15 at 30 and 36 at 60. A one-ended filter would still be counting them.

## Results on the full Feb 6-13 week

Run on Kristina's complete hourly output, 3,403,660 rows over 20,140 markets and 4,467
events, with `--from-snapshots`. Full numbers in `mm70_full_week_summary.json`.

| Cap | Usable rows | Markets | Events | UP | FLAT | DOWN | Median move | Median gap |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 15 min | 153,231 | 11,123 | 3,052 | 15.5% | 67.9% | 16.6% | 0.300 pp | 287 s |
| 30 min | 223,136 | 12,706 | 3,297 | 15.9% | 67.0% | 17.1% | 0.300 pp | 519 s |
| 60 min | 315,019 | 13,872 | 3,487 | 16.4% | 66.0% | 17.7% | 0.300 pp | 943 s |

Rejections at 60 minutes, first failing rule wins: no trade in the horizon 1,030,980;
no price at T 842,469; resolves within the horizon 775,855; stale horizon price
368,715; no price at the horizon 70,622.

These counts are label eligibility only. They do not apply Kristina's own eligibility at
T, so they are larger than the assembled dataset in MM-71, which requires both ends.
315,019 label-eligible rows become 174,823 once her `eligible` flag is also required.
That is the number Sprint 3 trains on, and MM-71 is where it is computed.

**60 minutes is the default, and this is the evidence Luke asked for.** Going from 30 to
60 adds 91,883 rows, a gain of 41%, and 190 more independent events. The label mix moves
by one point from 30 to 60 minutes (under two from 15 to 60) and the median absolute move
stays at 0.300 pp at every cap. In the assembled dataset the same change is 139,098 to
174,823 rows, a gain of 26%, and 220 more events. A cap that changed what the labels *mean* would
show up as drift in those two numbers. It does not, so the extra rows are the same kind
of row, just measured slightly further from the mark. Nick confirmed 60 for MM-72 on
December 25. 15 and 30 are still reported on every run, so the tighter numbers remain
available as a sensitivity check without a rerun.

**A number that changed from the sample, and matters.** On the Feb 6-13 sample the
median absolute move was 0.606 pp and the ±1 pp dead band gave roughly 19/61/20. On the
full week the median move is 0.300 pp and the band gives 16/66/18. The full week is
materially quieter than the sample suggested. The two differ in grain (every hour against
one snapshot per market), which probably explains it, but the cause was not tested. 39,609 of the 315,019 usable
rows move *exactly* zero. ±1 pp is still the only workable band of the three measured
(±2 pp gives 79% FLAT, ±5 pp gives 91%), but it now sits well above the typical move
rather than near it, and a band below 1 pp is worth measuring before Sprint 3 fixes the
target. Raised as an open question rather than decided here, since it changes what every
model is asked to predict.

## Pricing the horizon without the trade files

`build_labels` takes the prepared trade frame as before. It now also runs with `mt=None`,
or `--from-snapshots` on the command line, which reads the horizon price out of the
snapshots instead.

This works because the snapshots are hourly and the horizon is six whole hours, so T+6h
is itself a snapshot timestamp. The price there has already been computed by
`pipeline.price_at()`, in the row keyed `(market_id, T+6h)`. Reading it back is the same
function on the same trades, not an estimate of it.

| Read at the T+6h row | Becomes |
| --- | --- |
| `price` | `p_at_t_plus_6h` |
| `last_trade_ts` | `horizon_trade_ts` |
| `last_trade_age_s` | `horizon_gap_s` |
| `trades_6h`, `volume_usd_6h` | `trades_in_horizon`, `volume_usd_in_horizon` |

The third row is the one worth stating plainly. `last_trade_age_s` is the age of the
price at its own row's T. At the row whose T is our T+6h, that is the gap from the last
trade to the T+6h mark, which is the definition of `horizon_gap_s`. The two columns were
always the same quantity under different names in different files.

The fourth holds because her windows exclude the start and include the end, so the six
hours ending at T+6h is exactly `(T, T+6h]`, the horizon interval.

Two reasons this is worth having, in order of importance:

1. **It removes the interface risk instead of managing it.** The whole reason MM-70 calls
   `price_at()` rather than pricing anything itself is that if the two ends of the delta
   were priced differently, the delta would measure the method rather than the market.
   That was previously guaranteed by discipline and one test. On this path both ends are
   the same column of the same file, so it is true by construction.
2. It needs only the 57 MB hourly Parquet, not the multi-gigabyte `OrderFilled` files.
   That is what made the full-week run possible at all on a machine that has never had
   the raw February trades.

`test_snapshot_path_gives_the_same_labels_as_the_trade_path` builds both ways on the
fixture and asserts the prices, timestamps, gaps, deltas, log-odds, classes, eligibility
and exclusion reasons are identical on every row the hourly grid reaches. If that test
ever fails the paths have diverged and the cheap one must not be used.

It also holds on real data. `data/validate_snapshot_path.py` prices the horizon both ways
for every market-hour that the MM-19 trades fully cover: 4,360 rows over 4,357 markets,
2,056 of them within 60 minutes of the mark. Prices, gaps, trade counts, eligibility and
label classes match on every row, with zero mismatches.

Limits, stated rather than discovered later:

- The last six hours of the window have no T+6h row, so they carry no label. They are
  excluded as `no_price_at_horizon`, not silently labelled from a nearby row.
- It only works while the horizon is a whole number of hours on her grid. A 90-minute
  horizon would need the trade path.
- It depends on `price` being populated on rows she marks ineligible, which it is: her
  exclusion reasons are carried alongside the price rather than replacing it.

## The exchange_row rule

Kristina asked for this and it was blocking the full week run. A row is an exchange row
exactly when `taker` is one of two addresses:

```python
EXCHANGE_TAKERS = (
    "0xC5d563A36AE78145C45a50134d48A1215220f80a",   # 369,674 rows
    "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E",   # 350,125 rows
)
```

Checked against all 1,790,834 rows of `trades_for_MM-19.parquet`: 719,799 flagged, zero
false positives, zero false negatives against the flag Kristina set by hand. Neither
address ever appears as `maker`. `exchange_rows.flag_exchange_rows()` implements it, and
the validation run asserts the exact match every time it runs.

Two addresses from one week is not a rule anyone should trust on a longer run, and a
missing address fails silently rather than loudly: counts and volume simply come out too
high. `exchange_rows.find_exchange_candidates()` is the audit. An exchange account takes
the other side of fills constantly and never places a resting order, so it appears as
`taker` often and as `maker` never. On this sample, of 2,574 addresses with at least 50
taker rows, exactly two never appear as a maker, and they are exactly the two known
addresses. No false positives, none missed. Run it on each new batch; if it returns an
address that is not in the list, add it.

### A check that did not work, and why it is documented

The first version of that audit looked for fills that still had more than one row on
`(token, timestamp, price, size)` after filtering, on the theory that a leftover pair
means a missed exchange address. Measured against the real sample it does not hold up:

- The two known exchange addresses only produce such a pair for 29% of their rows, so the
  check would miss most of a missed address.
- 0.56% of fills trip it legitimately. One taker order sweeping several resting maker
  orders produces several rows sharing token, second, price and size, differing only in
  the maker. Those are real distinct fills, not mirrors.

The shape of that failure is why the maker/taker test is the right one. The signature of
an exchange account is the role it plays across the whole file, not a coincidence inside
one second. Written down so nobody tries the same thing again.

## Limitations

- `resolves_within_horizon` uses PolyBench's scheduled `end_date`, which the team has
  already found unreliable, not the actual resolution time.
- MM-70 excludes `end_ts <= T+6h`, because a market resolving at the mark has its price
  pinned by resolution rather than moved by trading. The team agreed on this boundary and
  MM-72 (PR #6) changes `pipeline.build_snapshots` from `<` to `<=` to match. Kristina's
  full-week file predates that change. It affects 1,341 otherwise usable rows, and MM-70
  already excludes them, so the labels do not change when the file is regenerated.
- `delta_logodds` clips prices to 1e-6 before the transform so a resolved market at
  exactly 0 or 1 gives a large finite number instead of an infinity.
- The validation run is the Sprint 1 sample, which covers roughly T-24h to T+7h around
  each snapshot. Coverage on the full week may differ, because that sample was selected
  around moments PolyBench chose to record.
- Luke's interpolation idea from the Nov 29 standup is not implemented. Where there is no
  trade near the mark but there is one before and one after, the price at exactly T+6h
  could be estimated by interpolating between them, weighted by the gaps. On this sample
  that would target the 2,374 rows rejected as stale, which is the single largest bucket.
  Second pass, once the basic version is trusted.

## Running it

```bash
pip install -r requirement.txt
pytest data/test_labels.py

# against Kristina's full hourly output, no trade files needed
python data/labels.py \
  --snapshots hourly_features.parquet \
  --from-snapshots \
  --out mm70_full

# against Kristina's snapshots, pricing the horizon from the trades
python data/labels.py \
    --snapshots output/hourly_features.parquet \
    --trades-standard v1/daily_aligned --trades-multi v1/daily_aligned_multi \
    --metadata polymarket_analysis.db \
    --out output/

# against the Sprint 1 sample, to reproduce the numbers above
python data/validate_mm70_on_mm19.py \
    --sample sample_for_MM-19_v2.csv \
    --trades trades_for_MM-19.parquet \
    --out mm70_validation/
```

Load trades covering at least one extra day **after** the window. Labels reach forward to
T+6h and the v1 day files are split on UTC+8, so a window that stops at the file boundary
silently loses its last six hours of trades.

Outputs are `labels.parquet` and `labels_summary.json`, the latter holding the funnel,
coverage at 15, 30 and 60 minutes, the dead band sweep and the reconciliation counts.

## Open, and needing a team decision

Settled since the first version: the staleness cap is 60 minutes, and the
`resolves_within_horizon` boundary is `<=` on both sides (MM-72).

1. **Whether the ±1 pp dead band is right for the full week.** See the full-week results.
2. **Where these column names live.** They are in `label_schema.py` to avoid conflicting
   with the MM-68/69 PR while it was open. They should fold into `schema.py` once MM-72 is
   locked.
3. **The 379 tokens with unverified YES/NO assignment.** Still outstanding from Sprint 1,
   still needs the CLOB API spot check. Not a blocker for MM-70, but it is an input to
   whether `outcome_verified` can ever be true.
