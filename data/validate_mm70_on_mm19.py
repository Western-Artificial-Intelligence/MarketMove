"""
Validate the MM-70 label builder against the real Sprint 1 data.

WHY
    labels.py is tested on fixtures, and it has to run on Kristina's snapshots once the
    full Feb 6-13 week is generated. Until then the only real Polymarket data on hand is
    the MM-19 sample: 9,485 tokens and 1,790,834 trades covering T-24h to T+7h. Running
    the generalized builder over it gives real coverage numbers now instead of after the
    full run, and checks two things fixtures cannot:
      1. the exchange_row rule reproduces Kristina's flag exactly, on every row;
      2. the builder works at arbitrary T. PolyBench's snapshot times are not on the hour
         (02:21:25, 15:53:17, ...), so this is a harder case than the hourly grid.

WHAT IT IS NOT
    Not a reproduction of the Sprint 1 numbers. Sprint 1 was one row per token; this runs
    at Kristina's grain, one row per market, YES side. The counts are not comparable and
    the script does not pretend they are. It reports its own funnel and says what it
    dropped.

RUN
    python data/validate_mm70_on_mm19.py \
        --sample "../sample_for_MM-19_v2.csv" \
        --trades "../trades_for_MM-19.parquet" \
        --out ../mm70_validation
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

import exchange_rows as X
import label_schema as L
import labels as LB
import pipeline as P
import schema as S

ID_COLUMNS = ["market_id", "event_id", "token_id", "pair_token_id", "condition_id"]


def load_sample(path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={c: str for c in ID_COLUMNS})
    df["T_utc"] = pd.to_datetime(df["T_utc"], utc=True)
    return df


def build_metadata(sample: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """PolyBench-shaped markets from the Sprint 1 token list.

    Kristina's join needs exactly two tokens per market, YES first. Markets where the
    sample holds only one side cannot be built, and they are counted rather than hidden.
    """
    per_market = sample.groupby("market_id")["token_id"].nunique()
    two_sided = set(per_market[per_market == 2].index)
    dropped = sample[~sample["market_id"].isin(two_sided)]

    rows = []
    for mid, g in sample[sample["market_id"].isin(two_sided)].groupby("market_id"):
        g = g.sort_values("outcome_position")
        rows.append({
            S.META_MARKET_ID: mid,
            S.META_EVENT_ID: g["event_id"].iloc[0],
            S.META_QUESTION: g["question"].iloc[0],
            S.META_TOKEN_IDS: json.dumps(list(g["token_id"])),      # [0] = YES, [1] = NO
            S.META_OUTCOMES: json.dumps(list(g["outcome"])),
            S.META_END_DATE: None,      # the sample has no end_date; see resolves_within_6h below
            S.META_TAGS: None,
        })
    report = {
        "tokens_in_sample": int(len(sample)),
        "markets_in_sample": int(sample["market_id"].nunique()),
        "markets_with_both_sides": int(len(two_sided)),
        "markets_with_one_side_only": int(per_market.ne(2).sum()),
        "tokens_dropped_one_sided": int(len(dropped)),
        "note": "Sprint 1 ran per token over all 9,485. Kristina's grain is per market "
                "with a YES and a NO token, so one-sided markets cannot be built.",
    }
    return pd.DataFrame(rows), report


def to_v1_shape(trades: pd.DataFrame, outcome_seq: pd.Series) -> pd.DataFrame:
    """The MM-19 parquet, renamed to the Polymarket-v1 column names pipeline.py reads.

    p_event is left out on purpose. pipeline.build_markets falls back to
    price / (1 - price) by side when p_event is missing, which is the correct YES-axis
    conversion for this file.
    """
    return pd.DataFrame({
        S.TRADE_TOKEN_ID: trades["token_id"].astype("string"),
        # time_utc is timestamp[us]; converting to ns FIRST matters. astype("int64") on a
        # microsecond column gives microseconds, and dividing those by 1e9 silently lands
        # every trade in 1970, which looks like "no trades in the horizon" rather than an error.
        S.TRADE_TIMESTAMP: (trades["time_utc"].astype("datetime64[ns, UTC]")
                            .astype("int64") // 10**9),
        S.TRADE_PRICE: trades["price"],
        S.TRADE_OUTCOME_SEQ: trades["token_id"].map(outcome_seq),
        S.TRADE_USDC: trades["size_usdc"],
        S.TRADE_MAKER: trades["maker"].astype("string"),
        S.TRADE_TAKER: trades["taker"].astype("string"),
        S.TRADE_EXCHANGE_ROW: trades["exchange_row"],
    })


def verify_exchange_rule(trades: pd.DataFrame) -> dict:
    """Does the taker-address rule reproduce Kristina's exchange_row flag exactly, and
    does the never-a-maker audit find the same two addresses on its own?"""
    renamed = trades.rename(columns={"taker": S.TRADE_TAKER, "maker": S.TRADE_MAKER})
    derived = X.flag_exchange_rows(renamed)
    truth = trades["exchange_row"].astype(bool)
    audit = X.check_exchange_takers(renamed, raise_on_unknown=False)
    return {
        "rows": int(len(trades)),
        "flagged_by_kristina": int(truth.sum()),
        "flagged_by_taker_rule": int(derived.sum()),
        "false_positives": int((derived & ~truth).sum()),
        "false_negatives": int((~derived & truth).sum()),
        "exact_match": bool((derived == truth).all()),
        "addresses": {a: int((trades["taker"].str.lower() == a.lower()).sum())
                      for a in X.EXCHANGE_TAKERS},
        "addresses_ever_seen_as_maker": int(
            trades["maker"].str.lower().isin({a.lower() for a in X.EXCHANGE_TAKERS}).sum()),
        "audit": {k: audit[k] for k in ("min_taker_rows", "candidates", "unknown")},
    }


def build_snapshot_frame(markets: pd.DataFrame, mt: pd.DataFrame,
                         sample: pd.DataFrame) -> pd.DataFrame:
    """One row per market at its own PolyBench T, shaped like hourly_features.

    The price at T comes from pipeline.price_at, the same function that prices T+6h, so
    this stands in for Kristina's `price` column exactly.
    """
    t_by_market = sample.groupby("market_id")["T_utc"].first()
    resolves = sample.groupby("market_id")["resolves_within_6h"].any()

    snap = markets[[S.MARKET_ID, S.EVENT_ID, S.TOKEN_YES, S.TOKEN_NO, S.QUESTION]].copy()
    snap[S.T] = snap[S.MARKET_ID].map(t_by_market)
    snap = snap.dropna(subset=[S.T]).reset_index(drop=True)

    # .reset_index, not .values: .values on a tz-aware column drops the timezone, which
    # wrote a tz-naive last_trade_ts into the output Parquet. Nick's MM-72 validator found
    # it. Third time this pattern has bitten in MM-70/71, hence the comment rather than a
    # silent fix.
    at_t = P.price_at(mt, snap[S.MARKET_ID], snap[S.T]).reset_index(drop=True)
    snap[S.PRICE] = at_t[S.PRICE]
    snap[S.LAST_TRADE_TS] = at_t[S.LAST_TRADE_TS]
    snap[S.LAST_TRADE_AGE_S] = at_t[S.LAST_TRADE_AGE_S]

    # The sample carries no end_date, only the resolves_within_6h flag PolyBench derived.
    # excluded_reason is the documented fallback labels._resolves_within_horizon reads.
    #
    # Ordered the same way Kristina's pipeline orders them, and a row with no price at T
    # gets EXCL_NO_PRICE rather than being left eligible=False with a null reason. The
    # schema rule is that every ineligible row carries a reason; 165 rows here broke it.
    reason = snap[S.MARKET_ID].map(resolves).fillna(False).map(
        {True: S.EXCL_CLOSES_6H, False: pd.NA})
    reason = reason.where(reason.notna() | snap[S.PRICE].notna(), S.EXCL_NO_PRICE)
    snap[S.EXCLUDED_REASON] = pd.Series(reason, dtype="string")
    snap[S.ELIGIBLE] = snap[S.EXCLUDED_REASON].isna()
    return snap


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--sample", required=True, help="sample_for_MM-19_v2.csv")
    p.add_argument("--trades", required=True, help="trades_for_MM-19.parquet")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)

    print("reading the sample ...")
    sample = load_sample(a.sample)
    meta, meta_report = build_metadata(sample)
    print(f"  {meta_report['tokens_in_sample']:,} tokens, "
          f"{meta_report['markets_in_sample']:,} markets, "
          f"{meta_report['markets_with_both_sides']:,} with both sides")

    print("reading trades ...")
    raw = pd.read_parquet(a.trades)
    exchange_check = verify_exchange_rule(raw)
    print(f"  exchange_row rule exact match: {exchange_check['exact_match']} "
          f"({exchange_check['flagged_by_taker_rule']:,} of {exchange_check['rows']:,} rows)")

    outcome_seq = sample.set_index("token_id")["outcome_position"] + 1
    v1 = to_v1_shape(raw, outcome_seq)
    del raw

    print("joining and pricing ...")
    markets, mt, prep = P.prepare_market_trades({S.FOLDER_STANDARD: v1}, meta)
    print(f"  {len(markets):,} markets joined, {len(mt):,} YES-axis trades")

    snap = build_snapshot_frame(markets, mt, sample)
    print(f"  {len(snap):,} snapshot rows at PolyBench T")

    print("building labels ...")
    lab = LB.build_labels(snap, mt)
    coverage = LB.coverage_report(lab)
    sweep = LB.dead_band_sweep(lab, max_horizon_gap_s=30 * 60)   # the heading below says 30

    summary = {
        "ticket": "MM-70",
        "source": {"sample": Path(a.sample).name, "trades": Path(a.trades).name},
        "grain": "one row per market at its PolyBench snapshot T, YES side",
        "sample": meta_report,
        "exchange_row_rule": exchange_check,
        "join": prep["join_funnel"],
        "trades": prep["trades"],
        "coverage": coverage,
        "dead_band_sweep": sweep,
        "sprint1_reference": {
            "tokens": 9485, "usable_at_30min": 2314, "staleness_table_at_30min": 2394,
            "note": "per token, not comparable to the per-market counts above. Kept so the "
                    "difference in grain is visible rather than assumed away.",
        },
    }

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    lab.to_parquet(out / "mm70_validation_labels.parquet", index=False)
    (out / "mm70_validation_summary.json").write_text(json.dumps(summary, indent=2, default=str))

    print()
    print("=" * 74)
    print("COVERAGE AT THE THREE REQUIRED THRESHOLDS")
    print("=" * 74)
    print(f"{'cap':<10}{'usable':>10}{'% rows':>10}{'markets':>10}{'events':>9}"
          f"{'UP':>8}{'FLAT':>8}{'DOWN':>8}")
    for name, t in coverage["thresholds"].items():
        d = t["label_distribution"]
        print(f"{name:<10}{t['usable_rows']:>10,}{t['pct_of_all_rows']:>10.1%}"
              f"{t['markets']:>10,}{t['events']:>9,}"
              f"{d['UP']:>8,}{d['FLAT']:>8,}{d['DOWN']:>8,}")

    print()
    print("REJECTION REASONS at the 30 minute cap (first failing rule wins)")
    thirty = coverage["thresholds"]["30min"]
    print(f"{'usable':<30}{thirty['usable_rows']:>8,}")
    for reason, n in thirty["excluded_counts"].items():
        print(f"{reason:<30}{n:>8,}")

    print()
    print("DEAD BAND SWEEP at the 30 minute cap")
    for band, dist in sweep.items():
        if band == "usable_rows":
            continue
        print(f"{band:<10}" + "  ".join(
            f"{k} {v:.1%}" if v is not None else f"{k} n/a" for k, v in dist.items()))

    print()
    print("THE 2,314 vs 2,394 CLASS: fresh price at T+6h but none at T, so no delta")
    for cap, n in coverage["reconciliation"]["fresh_horizon_price_but_no_price_at_t"].items():
        print(f"  {cap:<8}{n:>8,} rows excluded")
    print()
    print(f"written to {out}")


if __name__ == "__main__":
    main()
