"""
Six-hour label builder  (Linear MM-70, epic MM-76)
Generalizes MM-19 from PolyBench's fixed snapshot timestamps to arbitrary hourly T.

WHAT IT DOES
    For every (market_id, T) row in the hourly snapshots, find the YES-side market price
    at T+6h and turn the move into a label. Output is one row per (market_id, T) holding
    the join keys plus forward-looking columns only, so it joins onto hourly_features
    rather than replacing it.

THE ONE RULE THAT MATTERS
    The price at T comes from Kristina's pipeline. The price at T+6h comes from
    pipeline.price_at(), which is the same function that produced the price at T. Both
    ends of the delta therefore use one rule: p_event for the YES axis, dollar-weighted
    average for same-second trades, a trade exactly at the mark counts. Pricing is never
    reimplemented here. If the two ends used different rules, the difference between them
    would be measuring the method instead of the market.

INPUTS
    snapshots   hourly_features from pipeline.py: needs market_id, T, price.
                event_id, end_ts or hours_to_end are used when present.
    mt          market trades from pipeline.prepare_market_trades().
                Same trades the snapshots were built from, loaded with at least one extra
                day AFTER the window: labels reach forward to T+6h, and v1 day files are
                split on UTC+8, so a window that ends at the file boundary silently loses
                its last six hours of trades.

OUTPUT  (label_schema.py holds every column name)
    labels.parquet          one row per (market_id, T)
    labels_summary.json     funnel, coverage at 15/30/60 min, label distribution

RUN
    python data/labels.py --snapshots output/hourly_features.parquet \
        --trades-standard v1/daily_aligned --trades-multi v1/daily_aligned_multi \
        --metadata polymarket_analysis.db --out output/
    pytest data/test_labels.py

DECISIONS, AND WHY
    Last valid trade at or before T+6h, not VWAP and not nearest trade.
        Measured in Sprint 1 on 9,485 tokens. VWAP over +/-15 min of the mark is
        computable for only 24% of tokens, because most have no trade that close. Where
        both are defined they agree to a median absolute difference of 0.0002. Nearest
        trade differs from last trade for 28% of tokens with a median difference of zero,
        and it can use a trade from after the horizon, which is leakage. Last valid trade
        wins on coverage and cannot look forward.
    Staleness cap 60 minutes.
        Started at 30 (Nov 29 standup) as a provisional value Luke wanted tested. Tested,
        and confirmed at 60 for MM-72. Coverage is still reported at 15, 30 and 60 minutes
        on every run and the cap is a parameter.
    Dead band +/-1 pp, significant move 5 pp.
        Sprint 1 measured the distribution at a 30-minute cap: +/-1 pp gives roughly
        19% UP / 60% FLAT / 21% DOWN, +/-5 pp collapses to 86% FLAT. 5 pp only works as a
        separate "significant move" flag, not as the primary cutoff.
    A row needs a price at BOTH ends.
        This is the Sprint 1 2,314 vs 2,394 discrepancy. The staleness table filtered only
        on having a fresh price at T+6h; the funnel also required a price at T. The 80
        rows in between had no trade at all before T, so there is no starting price and no
        delta can be computed. 2,314 was correct. Here no_price_at_t is the first rule
        checked, and coverage_report() applies the full rule stack at every threshold, so
        the two numbers cannot drift apart again. reconciliation in the summary counts the
        rows in that gap explicitly.

LIMITATIONS
    - resolves_within_horizon uses PolyBench's scheduled end_date, which the team has
      found unreliable, not the actual resolution time.
    - Boundary: end_ts <= T+6h is excluded, because a market resolving exactly at the mark
      has its price pinned by resolution rather than moved by trading. Agreed with Kristina
      and Nick; MM-72 (PR #6) moves pipeline.build_snapshots from < to <= to match. Hourly
      files generated before that change still mark those rows eligible at T, and this rule
      is what excludes them.
    - delta_logodds clips prices to LOGODDS_EPS before the transform, so a resolved
      market at exactly 0 or 1 gives a large finite number rather than an infinity.
    - Interpolating between the trades either side of the mark (Luke's idea from the Nov 29
      standup) is not implemented. It could recover a large share of the rows rejected as
      stale. Second pass, after this is trusted.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

import label_schema as L
import schema as S
from pipeline import KEY, prepare_market_trades, price_at, read_polybench, read_trades, polybench_tokens

_TS_UNIT = "ns"     # must match pipeline._TS_UNIT; merge_asof needs one resolution


# ---------------------------------------------------------------------------
# Horizon activity
# ---------------------------------------------------------------------------
def _asof_cum(keys: pd.DataFrame, time_column: str, cum: pd.DataFrame,
              value_columns: list[str]) -> pd.DataFrame:
    """Latest cumulative value at or before each row's time, per market.

    Mirrors pipeline._asof: backward, exact matches count. Kept local because this counts
    trades rather than prices; pricing always goes through pipeline.price_at().
    """
    left = keys[[KEY, time_column]].copy()
    left["_row"] = np.arange(len(left))
    left = left.sort_values(time_column, kind="mergesort")
    right = cum[[KEY, "ts", *value_columns]].sort_values("ts", kind="mergesort")
    out = pd.merge_asof(left, right, left_on=time_column, right_on="ts", by=KEY,
                        direction="backward", allow_exact_matches=True)
    return out.sort_values("_row")[value_columns].reset_index(drop=True)


def horizon_activity(mt: pd.DataFrame, market_ids, t_start, t_end) -> pd.DataFrame:
    """Trades and USD volume in (t_start, t_end] on either token, per row.

    Open at the start and closed at the end, the same convention as the snapshot feature
    windows: a trade exactly at T belongs to the past, a trade exactly at T+6h belongs to
    the horizon.
    """
    cum = mt[[KEY, "ts", "usdc"]].copy()
    g = cum.groupby(KEY, sort=False)
    cum["cum_n"] = g.cumcount() + 1
    cum["cum_usd"] = g["usdc"].cumsum()
    cum = cum.drop_duplicates([KEY, "ts"], keep="last")     # the value includes every trade at ts

    keys = pd.DataFrame({
        KEY: pd.Series(list(market_ids), dtype="string").reset_index(drop=True),
        # .reset_index, not .values: .values on a tz-aware column drops the timezone and
        # merge_asof then refuses to match it against the tz-aware trade timestamps.
        "_start": pd.Series(pd.to_datetime(list(t_start), utc=True)).dt.as_unit(_TS_UNIT),
        "_end": pd.Series(pd.to_datetime(list(t_end), utc=True)).dt.as_unit(_TS_UNIT),
    })

    before = _asof_cum(keys, "_start", cum, ["cum_n", "cum_usd"]).fillna(0)
    after = _asof_cum(keys, "_end", cum, ["cum_n", "cum_usd"]).fillna(0)
    return pd.DataFrame({
        L.TRADES_IN_HORIZON: (after["cum_n"] - before["cum_n"]).astype("int64"),
        L.VOLUME_USD_IN_HORIZON: (after["cum_usd"] - before["cum_usd"]).astype(float),
    })


def _resolves_within_horizon(snap: pd.DataFrame, horizon_hours: int) -> pd.Series:
    """True when the market's scheduled close is at or before T + horizon.

    Uses end_ts when the snapshots carry it, else hours_to_end (which add_features
    computes from end_ts and keeps), else falls back to the snapshot's own exclusion
    reasons. False, never null, so a market with no end date is not excluded here: the
    snapshots already mark those no_end_date.
    """
    if S.END_TS in snap.columns:
        return (snap[S.END_TS] <= snap[S.T] + pd.Timedelta(hours=horizon_hours)).fillna(False)
    if "hours_to_end" in snap.columns:
        return (snap["hours_to_end"] <= horizon_hours).fillna(False)
    if S.EXCLUDED_REASON in snap.columns:
        return snap[S.EXCLUDED_REASON].isin([S.EXCL_CLOSES_6H, S.EXCL_AFTER_CLOSE]).fillna(False)
    return pd.Series(False, index=snap.index)


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------
def eligibility(frame: pd.DataFrame, max_horizon_gap_s: float | None) -> tuple[pd.Series, pd.Series]:
    """(eligible, excluded_reason) for a built label frame, at one staleness cap.

    First match wins. Only the last rule depends on the cap, which is what lets
    coverage_report() sweep thresholds without recomputing any prices.
    """
    rules = [
        # A delta needs a price at BOTH ends. Checked first: this is the 2,314 vs 2,394 fix.
        (L.LBL_NO_PRICE_AT_T, frame[L.P_AT_T].isna()),
        (L.LBL_RESOLVES_IN_HORIZON, frame[L.RESOLVES_IN_HORIZON].fillna(False)),
        (L.LBL_NO_PRICE_AT_HORIZON, frame[L.P_AT_HORIZON].isna()),
        # No trade inside (T, T+6h]: the price at T+6h is just the price at T carried
        # forward, so the "move" would be a measurement of nothing.
        (L.LBL_NO_TRADE_IN_HORIZON, frame[L.TRADES_IN_HORIZON] == 0),
    ]
    if max_horizon_gap_s is not None:
        rules.append((L.LBL_STALE_HORIZON, frame[L.HORIZON_GAP_S] > max_horizon_gap_s))

    reason = pd.Series(pd.NA, index=frame.index, dtype="string")
    for name, mask in rules:
        reason = reason.mask(reason.isna() & mask.fillna(False).values, name)
    return reason.isna(), reason


def _logit(p: pd.Series, eps: float = L.LOGODDS_EPS) -> pd.Series:
    q = p.clip(lower=eps, upper=1 - eps)
    return np.log(q / (1 - q))


def classify(delta_pp: pd.Series, dead_band_pp: float) -> pd.Series:
    """UP / FLAT / DOWN. The dead band is exclusive: exactly +1.0 pp is FLAT."""
    out = pd.Series(L.FLAT, index=delta_pp.index, dtype="string")
    out = out.mask(delta_pp > dead_band_pp, L.UP)
    out = out.mask(delta_pp < -dead_band_pp, L.DOWN)
    return out.mask(delta_pp.isna(), pd.NA)


# ---------------------------------------------------------------------------
def horizon_from_snapshots(snapshots: pd.DataFrame,
                           horizon_hours: int = L.HORIZON_HOURS) -> pd.DataFrame:
    """The price at T+horizon, read out of the snapshots instead of out of the trades.

    WHY THIS EXISTS, AND WHY IT IS NOT A SHORTCUT

    The snapshots are hourly and the horizon is a whole number of hours, so T+6h is
    itself a snapshot timestamp. The market price there has therefore already been
    computed, by pipeline.price_at(), in the row keyed (market_id, T+6h). Reading it
    back is not an approximation of the trade-based path: it is the same function on
    the same trades, and it removes the chance of the two ends of the delta being
    priced by different code. The interface risk MM-70 was written to avoid stops
    being a thing we maintain by discipline and becomes true by construction.

    It also means the label build needs only the ~57 MB hourly Parquet rather than the
    multi-gigabyte OrderFilled files, which is what makes a full-week run possible on a
    laptop that never had the raw trades.

    Three equivalences this relies on, each pinned by a test in test_labels.py:

      price            at T+6h  ->  p_at_t_plus_6h
      last_trade_ts    at T+6h  ->  horizon_trade_ts
      last_trade_age_s at T+6h  ->  horizon_gap_s

    The third is the one worth stating out loud. last_trade_age_s is the age of the
    price at that row's own T. At the row whose T is our T+6h, that age is the gap from
    the last trade to the T+6h mark, which is the definition of horizon_gap_s.

    Trade counts come from the same row's backward 6h window. Her windows exclude the
    start and include the end, so "the 6h ending at T+6h" is (T, T+6h], exactly the
    horizon. That equivalence only holds when horizon_hours matches her window, so it
    is checked rather than assumed; when it does not, the counts are left null and the
    labels are unaffected, since no eligibility rule depends on them.

    Returns a frame aligned to `snapshots.index`. Rows with no T+6h row in the input
    (the last `horizon_hours` of the window, and markets whose horizon row has no
    price) come back null and are excluded downstream as no_price_at_horizon.
    """
    required = [S.MARKET_ID, S.T, S.PRICE]
    missing = [c for c in required if c not in snapshots.columns]
    if missing:
        raise KeyError(f"snapshots is missing required columns: {missing}")

    carry = {S.PRICE: L.P_AT_HORIZON,
             S.LAST_TRADE_TS: L.HORIZON_TRADE_TS,
             S.LAST_TRADE_AGE_S: L.HORIZON_GAP_S}
    window_col, volume_col = f"trades_{horizon_hours}h", f"volume_usd_{horizon_hours}h"
    if window_col in snapshots.columns:
        carry[window_col] = L.TRADES_IN_HORIZON
    if volume_col in snapshots.columns:
        carry[volume_col] = L.VOLUME_USD_IN_HORIZON

    present = [c for c in carry if c in snapshots.columns]
    right = snapshots[[S.MARKET_ID, S.T] + present].copy()
    right[S.MARKET_ID] = right[S.MARKET_ID].astype("string")
    # Shift the horizon row BACK onto the row it is the future of, so a plain join on
    # (market_id, T) lines them up. Nothing here reads a trade.
    right[S.T] = pd.to_datetime(right[S.T], utc=True).dt.as_unit(_TS_UNIT) \
        - pd.Timedelta(hours=horizon_hours)
    # No drop_duplicates: a repeated (market_id, T) is a broken input, and validate="m:1"
    # below raises on it rather than quietly picking one of the prices.
    right = right.rename(columns=carry)

    # .reset_index, never .values: .values on a tz-aware column silently drops the
    # timezone and the merge below then fails on a dtype mismatch. Fourth time this
    # pattern has cost time in MM-70/71.
    left = pd.DataFrame({
        S.MARKET_ID: snapshots[S.MARKET_ID].astype("string").reset_index(drop=True),
        S.T: pd.to_datetime(snapshots[S.T], utc=True).dt.as_unit(_TS_UNIT)
                .reset_index(drop=True),
    })
    joined = left.merge(right, on=[S.MARKET_ID, S.T], how="left", validate="m:1")

    # set_axis, not .values, for the same timezone reason: horizon_trade_ts is tz-aware.
    names = [L.P_AT_HORIZON, L.HORIZON_TRADE_TS, L.HORIZON_GAP_S,
             L.TRADES_IN_HORIZON, L.VOLUME_USD_IN_HORIZON]
    return joined.reindex(columns=names).set_axis(snapshots.index)


# The builder
# ---------------------------------------------------------------------------
def build_labels(
    snapshots: pd.DataFrame,
    mt: pd.DataFrame | None = None,
    horizon_hours: int = L.HORIZON_HOURS,
    max_horizon_gap_s: float | None = L.DEFAULT_MAX_HORIZON_GAP_S,
    dead_band_pp: float = L.DEFAULT_DEAD_BAND_PP,
    significant_pp: float = L.DEFAULT_SIGNIFICANT_PP,
) -> pd.DataFrame:
    """Six-hour labels for every (market_id, T) in `snapshots`.

    Nothing is dropped. Rows that cannot carry a label keep a label_excluded_reason, so
    the funnel can be rebuilt from the output without rerunning.

    `mt` is the prepared trade frame. Pass it to price the horizon from the trades.
    Leave it out to read the horizon price from the snapshots themselves, which works
    because T+horizon is on the hourly grid; see horizon_from_snapshots for why that is
    the same number and not an approximation of it. Both paths price through
    pipeline.price_at(), one directly and one by reading what it already wrote.
    """
    missing = [c for c in (S.MARKET_ID, S.T, S.PRICE) if c not in snapshots.columns]
    if missing:
        raise KeyError(f"snapshots is missing required columns: {missing}")

    out = pd.DataFrame(index=snapshots.index)
    out[S.MARKET_ID] = snapshots[S.MARKET_ID].astype("string")
    if S.EVENT_ID in snapshots.columns:      # carried for event-level counts and MM-71 splits
        out[S.EVENT_ID] = snapshots[S.EVENT_ID].astype("string")
    out[S.T] = pd.to_datetime(snapshots[S.T], utc=True).dt.as_unit(_TS_UNIT)
    out[L.T_PLUS_H] = out[S.T] + pd.Timedelta(hours=horizon_hours)

    out[L.P_AT_T] = pd.to_numeric(snapshots[S.PRICE], errors="coerce").values

    if mt is not None:
        # The only place a price is produced, and it is Kristina's function.
        at_horizon = price_at(mt, out[S.MARKET_ID], out[L.T_PLUS_H]).set_axis(out.index)
        out[L.P_AT_HORIZON] = at_horizon[S.PRICE]
        out[L.HORIZON_TRADE_TS] = at_horizon[S.LAST_TRADE_TS]
        out[L.HORIZON_GAP_S] = at_horizon[S.LAST_TRADE_AGE_S]

        activity = horizon_activity(mt, out[S.MARKET_ID], out[S.T],
                                    out[L.T_PLUS_H]).set_axis(out.index)
        out[L.TRADES_IN_HORIZON] = activity[L.TRADES_IN_HORIZON]
        out[L.VOLUME_USD_IN_HORIZON] = activity[L.VOLUME_USD_IN_HORIZON]
    else:
        # Same prices, read back from the row price_at() already wrote them to.
        at_horizon = horizon_from_snapshots(snapshots, horizon_hours).set_axis(out.index)
        for name in L.AUDIT_COLUMNS:
            if name in at_horizon.columns:
                out[name] = at_horizon[name]
    out[L.RESOLVES_IN_HORIZON] = _resolves_within_horizon(snapshots, horizon_hours).values

    eligible, reason = eligibility(out, max_horizon_gap_s)
    out[L.LABEL_ELIGIBLE] = eligible
    out[L.LABEL_EXCLUDED_REASON] = reason

    # Labels only where they can be trusted. The audit columns above stay populated either
    # way, so a rejected row still shows how close it came.
    delta_pp = 100 * (out[L.P_AT_HORIZON] - out[L.P_AT_T])
    out[L.DELTA_PP] = delta_pp.where(eligible)
    out[L.DELTA_LOGODDS] = (_logit(out[L.P_AT_HORIZON]) - _logit(out[L.P_AT_T])).where(eligible)
    out[L.LABEL_CLASS] = classify(out[L.DELTA_PP], dead_band_pp)
    out[L.SIGNIFICANT_MOVE] = (out[L.DELTA_PP].abs() >= significant_pp).astype("boolean").where(eligible)

    keys = [S.MARKET_ID] + ([S.EVENT_ID] if S.EVENT_ID in out.columns else []) + [S.T]
    return out[keys + [L.T_PLUS_H, L.P_AT_T] + L.AUDIT_COLUMNS + L.LABEL_COLUMNS
               + [L.LABEL_ELIGIBLE, L.LABEL_EXCLUDED_REASON]].reset_index(drop=True)


def attach_labels(snapshots: pd.DataFrame, labels: pd.DataFrame) -> pd.DataFrame:
    """Join labels onto the snapshots on (market_id, T). Left join: every snapshot row
    survives, as MM-71 expects."""
    drop = [c for c in (S.EVENT_ID, L.P_AT_T) if c in labels.columns]
    return snapshots.merge(labels.drop(columns=drop), on=[S.MARKET_ID, S.T], how="left",
                           validate="one_to_one")


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def coverage_report(labels: pd.DataFrame,
                    thresholds_s=L.COVERAGE_THRESHOLDS_S,
                    dead_band_pp: float = L.DEFAULT_DEAD_BAND_PP) -> dict:
    """Coverage and label distribution at each staleness threshold (MM-70 acceptance).

    Every threshold applies the full rule stack, including the price-at-T requirement, so
    the numbers here and the funnel can never disagree the way Sprint 1's did.
    """
    n = len(labels)
    report = {"rows": n, "thresholds": {}}

    # Rows failing nothing except possibly the staleness rule: the honest denominator.
    not_stale_blocked, _ = eligibility(labels, None)
    report["candidate_rows"] = int(not_stale_blocked.sum())

    for cap in thresholds_s:
        eligible, reason = eligibility(labels, cap)
        sub = labels[eligible]
        delta = 100 * (sub[L.P_AT_HORIZON] - sub[L.P_AT_T])
        cls = classify(delta, dead_band_pp)
        report["thresholds"][f"{int(cap // 60)}min"] = {
            "usable_rows": int(len(sub)),
            "pct_of_all_rows": round(len(sub) / n, 4) if n else 0.0,
            "markets": int(sub[S.MARKET_ID].nunique()),
            "events": int(sub[S.EVENT_ID].nunique()) if S.EVENT_ID in sub.columns else None,
            "excluded_counts": {r: int((reason == r).sum()) for r in L.LABEL_EXCLUDED_REASONS},
            "label_distribution": {c: int((cls == c).sum()) for c in L.LABEL_CLASSES},
            "exactly_zero_move": int((delta == 0).sum()),
            "median_abs_move_pp": float(delta.abs().median()) if len(sub) else None,
            "median_horizon_gap_s": float(sub[L.HORIZON_GAP_S].median()) if len(sub) else None,
        }

    # The Sprint 1 2,314 vs 2,394 class, made explicit: a fresh price at the horizon but
    # no price at T, so no delta exists. Filtering one end only would count these.
    fresh_at_horizon = labels[L.P_AT_HORIZON].notna()
    no_price_at_t = labels[L.P_AT_T].isna()
    report["reconciliation"] = {
        "note": "rows with a usable horizon price but no price at T; they have no starting "
                "price so no delta can be computed. Counting them is the Sprint 1 "
                "2,314 vs 2,394 error (80 tokens). They are excluded here.",
        "fresh_horizon_price_but_no_price_at_t": {
            f"{int(cap // 60)}min": int((fresh_at_horizon & no_price_at_t
                                         & (labels[L.HORIZON_GAP_S] <= cap)).sum())
            for cap in thresholds_s
        },
    }

    gaps = labels.loc[labels[L.P_AT_HORIZON].notna(), L.HORIZON_GAP_S]
    report["horizon_gap_s"] = {
        "rows_with_any_horizon_price": int(len(gaps)),
        "median": float(gaps.median()) if len(gaps) else None,
        "p25": float(gaps.quantile(0.25)) if len(gaps) else None,
        "p75": float(gaps.quantile(0.75)) if len(gaps) else None,
        "p95": float(gaps.quantile(0.95)) if len(gaps) else None,
    }
    return report


def dead_band_sweep(labels: pd.DataFrame, bands_pp=(1.0, 2.0, 5.0),
                    max_horizon_gap_s: float | None = L.DEFAULT_MAX_HORIZON_GAP_S) -> dict:
    """Label distribution at several dead bands, for the +/-1 pp vs +/-5 pp question."""
    eligible, _ = eligibility(labels, max_horizon_gap_s)
    sub = labels[eligible]
    delta = 100 * (sub[L.P_AT_HORIZON] - sub[L.P_AT_T])
    out = {"usable_rows": int(len(sub))}
    for band in bands_pp:
        cls = classify(delta, band)
        out[f"+/-{band}pp"] = {c: round(float((cls == c).mean()), 4) for c in L.LABEL_CLASSES} \
            if len(sub) else {c: None for c in L.LABEL_CLASSES}
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def write_outputs(labels: pd.DataFrame, summary: dict, out_dir) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    labels.to_parquet(out_dir / "labels.parquet", index=False)
    (out_dir / "labels_summary.json").write_text(json.dumps(summary, indent=2, default=str))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="MM-70: attach six-hour labels to hourly snapshots")
    p.add_argument("--snapshots", required=True, help="hourly_features.parquet from pipeline.py")
    p.add_argument("--trades-standard", help="v1 daily_aligned (file or folder)")
    p.add_argument("--trades-multi", help="v1 daily_aligned_multi (file or folder)")
    p.add_argument("--metadata", help="polymarket_analysis.db, or markets CSV/Parquet")
    p.add_argument("--from-snapshots", action="store_true",
                   help="read the horizon price out of the snapshots instead of the "
                        "trades. Same numbers (see horizon_from_snapshots), and it needs "
                        "no trade files or metadata at all.")
    p.add_argument("--out", required=True)
    p.add_argument("--horizon-hours", type=int, default=L.HORIZON_HOURS)
    p.add_argument("--max-horizon-gap-minutes", type=float,
                   default=L.DEFAULT_MAX_HORIZON_GAP_S / 60,
                   help="reject a label whose last trade is further than this from the "
                        "T+6h mark (default 60; 0 or less turns the rule off)")
    p.add_argument("--dead-band-pp", type=float, default=L.DEFAULT_DEAD_BAND_PP)
    p.add_argument("--significant-pp", type=float, default=L.DEFAULT_SIGNIFICANT_PP)
    a = p.parse_args(argv)
    if not a.from_snapshots and not (a.trades_standard or a.trades_multi):
        p.error("give --trades-standard and/or --trades-multi, or --from-snapshots")
    if not a.from_snapshots and not a.metadata:
        p.error("--metadata is required unless you pass --from-snapshots")

    t0 = time.perf_counter()
    snapshots = pd.read_parquet(a.snapshots)
    mt, prep = None, {"source": "snapshots (horizon price read from the T+6h row)"}
    if not a.from_snapshots:
        meta = read_polybench(a.metadata)
        tokens = polybench_tokens(meta)
        trades = {}
        if a.trades_standard:
            trades[S.FOLDER_STANDARD] = read_trades(a.trades_standard, tokens)
        if a.trades_multi:
            trades[S.FOLDER_MULTI] = read_trades(a.trades_multi, tokens)
        _, mt, prep = prepare_market_trades(trades, meta)

    cap = a.max_horizon_gap_minutes * 60 if a.max_horizon_gap_minutes > 0 else None
    labels = build_labels(snapshots, mt, horizon_hours=a.horizon_hours, max_horizon_gap_s=cap,
                          dead_band_pp=a.dead_band_pp, significant_pp=a.significant_pp)
    summary = {
        "ticket": "MM-70",
        "snapshots": Path(a.snapshots).name,
        "horizon_price_source": "snapshots" if a.from_snapshots else "trades",
        "settings": {"horizon_hours": a.horizon_hours, "max_horizon_gap_s": cap,
                     "dead_band_pp": a.dead_band_pp, "significant_pp": a.significant_pp},
        "inputs": prep,
        "coverage": coverage_report(labels, dead_band_pp=a.dead_band_pp),
        "dead_band_sweep": dead_band_sweep(labels, max_horizon_gap_s=cap),
        "future_derived_columns": L.FUTURE_DERIVED_COLUMNS,
        "runtime_s": round(time.perf_counter() - t0, 3),
    }
    write_outputs(labels, summary, a.out)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
