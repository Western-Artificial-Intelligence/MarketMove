# MarketMove Data Schema (v0.2)

*Owner: Nick (MM-72). Last updated: Dec 25, 2026.*
*Status: v0.2. Updated to match the merged MM-68/69 pipeline and the MM-70/71 PRs. Items marked **OPEN** still need agreement.*

**Code is the source of truth for column lists.** This document explains the rules; the code enforces them:
- `data/schema.py`: hourly snapshot and feature columns (Kristina, MM-68/69, merged)
- `data/label_schema.py`: label columns, including `FUTURE_DERIVED_COLUMNS`, the authoritative list of columns that must never be model inputs (Munadir, MM-70)
- `data/dataset_schema.py`: column roles in the assembled dataset (feature / label / audit / identifier), enforced by `partition_columns()` and `check_no_leakage()` (Munadir, MM-71)

Per MM-71, `label_schema.py` and `dataset_schema.py` are to be folded under MM-72.

This document defines the shared tables the data pipeline produces and consumes, so the hourly snapshot pipeline (Kristina, MM-68/69), the label builder (Munadir, MM-70), and the validation audit (Nick, MM-73) all agree on the same columns, types, and rules.

---

## 1. Global conventions (apply to every table)

| Rule | Detail |
|---|---|
| **Time zone** | All timestamps are **UTC**, stored as timezone-aware timestamps (`TIMESTAMP WITH TIME ZONE` / pandas `datetime64[ns, UTC]`). Column names end in `_ts` or are named `T`. |
| **IDs are text** | `token_id`, `market_id`, `event_id`, `condition_id` are always **strings**. Token IDs are 73–78 digit numbers; converting them to int/float silently corrupts them. Never open-and-save CSVs in Excel. |
| **Prices** | Probabilities in **[0, 1]** (e.g. 0.42). |
| **Price changes** | **Percentage points (pp)**: 0.42 → 0.47 is **+5.0 pp**. Column names end in `_pp`. Never relative % returns. |
| **Money** | **USD** (USDC.e notional). Column names include `_usd`. |
| **Orientation: YES-only** | **Prediction rows are one per market per hour, on the YES side. NO-side rows are intentionally excluded** (see Section 5a). All prices, changes, and labels describe the probability of YES. The **first token in PolyBench `clob_token_ids` = YES = v1 `outcome_seq = 1`** (verified on 16,276 trades, MM-16). |
| **No future information** | Every prediction-time column uses only data at or before `T`. Anything derived from after `T` lives in the **labels table only** (Section 5) and must never be a model input. |
| **Missing values** | Use real nulls (`NaN`/`None`). Never placeholders like `{}`, `[]`, `""`, `0`, or `-1` to mean "missing". |
| **File format** | Parquet. (CSV only for human viewing.) |

---

## 2. Sources

| Source | What we use it for | Location / access |
|---|---|---|
| **PolyBench** | Market metadata, news context, order-book snapshots (Feb 6–12, 2026) | `polymarket_analysis.db` (SQLite, 1.2 GB) from the OneDrive link in the PolyBench GitHub README. Keep out of git. |
| **Polymarket-v1** | All trades: source of truth for prices, labels, activity features | Hugging Face `TimeSeventeen/Polymarket-v1`. Read with DuckDB via `hf://datasets/TimeSeventeen/Polymarket-v1/...`. One Parquet file per day (`YYYY_MM_DD.parquet`). |

**Both v1 folders must be read:** `daily_aligned/` (standard yes/no markets) **and** `daily_aligned_multi/` (multi-outcome / neg-risk markets). In MM-16, 35 of 52 matched PolyBench markets were in the multi folder. Day files are split on UTC+8, so a file named Feb 6 contains some trades from Feb 5 UTC; always filter on the actual timestamp, not the file name.

---

## 3. Table: `trades` (normalized v1 trades, input)

One row per v1 trade (fill).

| Column | Type | Null? | Source / rule |
|---|---|---|---|
| `token_id` | string | no | v1 `asset_id` |
| `trade_ts` | timestamp UTC | no | `to_timestamp(block_timestamp)`. v1 stores **Unix seconds** (not ms). |
| `price` | float [0,1] | no | v1 `price` (raw price of this token) |
| `p_event` | float [0,1] | no | v1 `p_event` (YES-axis probability) |
| `outcome_seq` | int {1,2} | no | v1 `outcome_seq` (1 = YES) |
| `notional_usd` | float ≥ 0 | no | v1 `usdc_amount` |
| `size_shares` | float ≥ 0 | yes | **derived** = `notional_usd / price` (v1 has no shares column) |
| `direction` | int {+1,-1} | no | v1 `D` (+1 = buys the event probability) |
| `condition_id` | string | no | v1 `condition_id` |
| `source_folder` | string {`standard`,`multi`} | no | which v1 folder the row came from |

**Note:** v1 has **no `transaction_hash`**. Duplicate detection uses the composite key (`token_id`, `trade_ts`, `price`, `notional_usd`, maker, taker). **OPEN:** confirm whether maker/taker are needed in the table or only for dedup.

---

## 4. Table: `markets` (PolyBench market metadata, input)

One row per PolyBench market.

| Column | Type | Null? | Source / rule |
|---|---|---|---|
| `market_id` | string | no | `markets.id` |
| `event_id` | string | no | `markets.event_id` |
| `question` | string | no | `markets.question` |
| `category` | list[string] | yes | `events.tags` (JSON list; one event can have several tags) |
| `outcome_yes` / `outcome_no` | string | no | `markets.outcomes[0]` / `[1]` |
| `token_yes` / `token_no` | string | no | `markets.clob_token_ids[0]` / `[1]`. Markets with `[]` (11 markets) never get rows; they are only counted in `summary.json` (`markets_excluded_no_tokens`). |
| `end_ts` | timestamp UTC | yes | `markets.end_date`, parsed with `format="ISO8601"` (mixed ISO variants in source; never `errors="coerce"`). 1,741 markets are null. |
| `source_folder` | string | yes | v1 folder where this market's tokens trade (null if never traded) |

---

## 5. Table: `hourly_features` (prediction-time rows, Kristina MM-68/69)

One row per **market per hour, YES side only**. Row key: (`market_id`, `T`).

### 5a. Why YES-only (proposed by Nick, to confirm Sunday)

In a binary market the NO token is the mirror of YES (NO ≈ 1 − YES), so a NO row adds no new information. Keeping both would:

- **double count every move** (one UP on YES and one DOWN on NO), inflating dataset size and evaluation metrics;
- **add a leakage risk** if a YES row and its mirror NO row land in different splits;
- **flip the meaning of "UP"** depending on the row.

**Important:** YES rows are built from trades on **both** tokens, converted to the YES axis with v1 `p_event`. Using only YES-token trades would miss markets where only the NO side traded and undercount activity. If side-specific activity turns out to matter, add it as **extra columns** (e.g. `volume_usd_6h_no_side`), not extra rows.

| Column | Type | Null? | Definition |
|---|---|---|---|
| `market_id`, `event_id` | string | no | IDs (text) |
| `token_yes`, `token_no` | string | no | Both token IDs, kept for traceability back to trades |
| `T` | timestamp UTC | no | The hour this row describes; must be on the hour (`:00:00`). |
| `question` | string | no | Market question |
| `category` | list[string] | yes | Event tags; null when the event has none |
| `source_folder` | string | no | `standard` / `multi` |
| `price` | float [0,1] | yes | YES probability: `p_event` of the last trade on either token at or before `T` |
| `price_dist_from_half` | float [0, 0.5] | yes | How far `price` is from 0.50: `abs(price - 0.5)` (`data/pipeline.py`, MM-69) |
| `last_trade_ts` | timestamp UTC | yes | Time of that trade; must be `<= T` |
| `last_trade_age_s` | float ≥ 0 | yes | `T - last_trade_ts` in seconds |
| `chg_1h_pp`, `chg_6h_pp` | float | yes | Price change over the past 1h / 6h, in pp *(renamed from `ret_*`)* |
| `volatility_6h`, `volatility_24h` | float ≥ 0 | yes | How jumpy the price has been *(renamed from `vol_*` to avoid confusion with volume)*. Sample std, in pp, of the hourly price changes over `(T - L, T]`, for L = 6 or 24 hours. Null unless a price exists at every hour from `T - L` to `T`. |
| `trades_1h`, `trades_6h`, `trades_24h` | int ≥ 0 | no | Number of trades on **both tokens** in the window ending at `T` |
| `volume_usd_1h`, `volume_usd_6h`, `volume_usd_24h` | float ≥ 0 | no | Traded notional in USD on **both tokens** |
| `hours_to_end` | float | yes | `(end_ts - T)` in hours |
| `insufficient_history_1h/6h/24h` | bool | no | True if the market's first trade is after `T - w`, for a window of `w` hours. A market with older trades but none inside the window is False |
| `eligible` | bool | no | True if the row can be used for training (see Section 7) |
| `excluded_reason` | string | yes | Why not eligible (see Section 7); null if eligible |

`observation_id` is not in this table. MM-71 adds it to the assembled dataset: (`market_id`, `T`) joined as one string.

---

## 6. Table: `labels` (future-derived, Munadir MM-70)

Same row key as `hourly_features` (`market_id`, `T`), YES side. **Most of these columns use data after `T`; those are never model inputs.** Names follow `data/label_schema.py`; not all of them start with `label_`.

| Column | Type | Null? | Definition |
|---|---|---|---|
| `market_id`, `T` | string, timestamp UTC | no | Join key to `hourly_features` |
| `event_id` | string | yes | Carried from `hourly_features` when present |
| `T_plus_6h` | timestamp UTC | no | `T + 6h` |
| `p_at_t` | float [0,1] | yes | Copy of `price` at `T`, so the change can be checked without a join. Not future-derived |
| `p_at_t_plus_6h` | float [0,1] | yes | YES probability (`p_event`) of the last trade on either token at or before `T + 6h` (no trades after `T + 6h` may be used) |
| `horizon_trade_ts` | timestamp UTC | yes | Time of the trade used for `p_at_t_plus_6h` |
| `horizon_gap_s` | float ≥ 0 | yes | Seconds between the T+6h mark and that trade. Named to stay distinct from `last_trade_age_s` at T. Max: **60 min** (30 min as a sensitivity check) |
| `trades_in_horizon`, `volume_usd_in_horizon` | int / float ≥ 0 | no | Trades and USD volume on both tokens in `(T, T+6h]` |
| `resolves_within_horizon` | bool | no | `end_ts <= T + 6h` (Section 6a) |
| `delta_pp` | float | yes | `(p_at_t_plus_6h - p_at_t) * 100` |
| `delta_logodds` | float | yes | Same change in log-odds |
| `label_class` | string {`UP`,`FLAT`,`DOWN`} | yes | Provisional threshold ±1 pp (MM-70) |
| `significant_move` | bool | yes | Provisional threshold \|change\| ≥ 5 pp (MM-70) |
| `label_eligible` | bool | no | True if a valid label exists. **Future-derived**: whether a row gets a label depends on trading after T, so it is in `FUTURE_DERIVED_COLUMNS` and must not be a feature |
| `label_excluded_reason` | string | yes | Why no valid label: `no_price_at_t`, `resolves_within_horizon`, `no_price_at_horizon`, `no_trade_in_horizon`, `stale_horizon_price` |

Authoritative list of future-derived columns: `label_schema.FUTURE_DERIVED_COLUMNS`. Some do not start with `label_` (e.g. `p_at_t_plus_6h`, `horizon_gap_s`), so validators check against that list, not just the prefix.

### 6a. Horizon boundary (decided)

- The label horizon is **(T, T+6h]**: strictly after T, up to and including T+6h. Features use data **at or before T**. No overlap, no gap.
- **Resolves within horizon** means `end_ts <= T + 6h` (MM-70's definition). `build_snapshots()` (MM-68) uses the same rule for `closes_within_6h`, changed from `<` to `<=` in MM-72.

### 6b. Usable rows

`dataset_usable` (MM-71) = `eligible` (features) **and** `label_eligible` (labels). This is the column Sprint 3 filters on. A null `label_eligible` (no matching label row) counts as not usable.

---

## 7. Eligibility and exclusion rules

A row is **not eligible** if any of these apply. Mark it with `excluded_reason`; don't silently drop it (MM-73 needs the counts). Markets with empty `clob_token_ids` never get rows, so they have no `excluded_reason`; they are counted in `summary.json`.

| `excluded_reason` | Rule | Why |
|---|---|---|
| `no_end_date` | `end_ts` is null | Can't check the closing rules. **OPEN:** keep or drop? |
| `after_close` | `T > end_ts` | Leakage: market already over (17.9% of PolyBench snapshots) |
| `closes_within_6h` | `end_ts <= T + 6h` | No full 6h window (same boundary as Section 6a) |
| `no_price` | No trade at or before `T` | No price to predict from |
| `stale_price` | `last_trade_age_s` > 60 min | Decided: 60 min (MM-16 evidence: big-move rate 7.2% when last trade < 1h vs 1.4% overall; MM-70 coverage 49.4% at 60 min vs 37.3% at 30 min) |

---

## 8. Train/test split rules

- Split by **`event_id`** (event-grouped splits), so all markets of one event stay on the same side. A market with a null `event_id` is its own group.
- **Assigned by hash, not shuffle** (MM-71): `blake2b(salt + group)` cut at 70 / 15 / 15. Adding new events never moves old ones, so results stay comparable as the dataset grows. Realised shares are within about 3 points of target.
- Never split randomly by row: neighbouring hours of the same market are nearly identical, so a random split leaks.
- **Future:** add a chronological holdout (train on earlier dates, test on later) once the dataset covers more than one week (planned in MM-79).

---

## 9. Validation rules (what the MM-72 validators check)

1. ID columns are strings, never numeric dtype; `token_yes` / `token_no` are digits only, length 60–80.
2. Every timestamp is timezone-aware UTC; `T` is exactly on the hour.
3. Prices (`price`, `p_at_t`, `p_at_t_plus_6h`) are within [0, 1]; changes (`chg_*_pp`, `delta_pp`) within [-100, 100].
4. `last_trade_ts <= T` (no future data in features).
5. No `label_*` column, and nothing in `label_schema.FUTURE_DERIVED_COLUMNS`, appears in `hourly_features`.
6. Row key (`market_id`, `T`) is unique; no NO-side rows exist.
7. Counts and volumes are ≥ 0.
8. No placeholder missing values (`{}`, `[]`, `""`).
9. Every non-eligible row has an `excluded_reason`; every eligible row has none.
10. All markets of an event are in the same split.

Each rule gets a unit test with a deliberately broken example row (fixture).

---

## 10. Decisions and open questions

**Decided (Dec 6):**
1. **YES-only rows**, one per market per hour, built from both tokens' trades via `p_event`. Adopted by MM-70 and MM-71.
2. **Staleness limit 60 min** at T and at T+6h (30 min kept as a sensitivity check).
3. **Horizon (T, T+6h]**; resolves-within-horizon = `end_ts <= T + 6h` (Section 6a).
4. **Event-grouped, hash-assigned splits**, 70 / 15 / 15 (Section 8).
5. **Volatility** = sample std, in pp, of hourly price changes over `(T - L, T]` (Section 5, as implemented in MM-69).

**Still open:**
1. Markets with no end date: proposed exclude (`no_end_date`; 1,741 markets, 4.5%).
2. Dedup key for trades without a transaction hash (Section 3).

## 11. Integrity risk register (from MM-15 / MM-16)

| Risk | Status | Handling |
|---|---|---|
| PolyBench timestamps time zone | **Resolved: UTC** (PolyBench code uses SQLite `CURRENT_TIMESTAMP`) | Parse as UTC |
| Snapshots after market close (17.9%) | Confirmed | `after_close` exclusion |
| PolyBench `market_prices` empty (35.6%) or stale (~5% of liquid markets) | Confirmed | Use v1 trades for all prices |
| PolyBench news has no publish dates | Confirmed, unresolved | Can't verify news is before `T`; news features need a timestamped source (MM-17) |
| Stale prices at `T` (median 6.8h) | Confirmed | `last_trade_age_s` feature + stale threshold |
| Big moves are rare (1.4% at 5 pp) | Confirmed | Class imbalance; evaluate with precision/recall, not accuracy |
| Missing trades before Feb 5 in MM-16 pull | Open | Extend lookback when building features |
| Timezone-naive timestamps after a Parquet round trip | Found in MM-71 | Normalise every timestamp to UTC before joins; a naive vs aware merge fails as 'no match', not as an error |
| Resolves-within-horizon boundary differs (MM-68 vs MM-70) | **Resolved in MM-72** | Use `end_ts <= T + 6h` everywhere |
| v1 exact end date (page says Apr 28, 2026) | Not verified | Check the last file |
| Mixed ISO formats in `end_date` | Confirmed | Parse with `format="ISO8601"` |
