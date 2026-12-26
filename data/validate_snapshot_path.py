"""
Check the two MM-70 horizon-pricing paths against each other on real trades.

build_labels can price T+6h from the trades, or read it from the T+6h row of the hourly
file. The tests prove those agree on a fixture. This checks it on real data: Kristina's
full hourly file against the MM-19 trades, for every market-hour the trades fully cover.
The MM-19 trades run from T0-24h to T0+7h around each market's PolyBench time T0, so a row
is comparable when T >= T0 and T+6h <= T0+7h. Exits non-zero on any mismatch.

RUN
    python data/validate_snapshot_path.py --hourly ../hourly_features.parquet \\
        --sample ../sample_for_MM-19_v2.csv --trades ../trades_for_MM-19.parquet
"""
from __future__ import annotations

import argparse

import pandas as pd

import label_schema as L
import labels as LB
import pipeline as P
import schema as S
import validate_mm70_on_mm19 as V


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    for name in ("--hourly", "--sample", "--trades"):
        p.add_argument(name, required=True)
    a = p.parse_args(argv)

    sample = V.load_sample(a.sample)
    meta, _ = V.build_metadata(sample)
    seq = sample.set_index("token_id")["outcome_position"] + 1
    v1 = V.to_v1_shape(pd.read_parquet(a.trades), seq)
    markets, mt, _ = P.prepare_market_trades({S.FOLDER_STANDARD: v1}, meta)

    hourly = pd.read_parquet(a.hourly)
    hourly[S.MARKET_ID] = hourly[S.MARKET_ID].astype("string")
    hourly = hourly[hourly[S.MARKET_ID].isin(set(markets[S.MARKET_ID].astype(str)))]
    t0 = hourly[S.MARKET_ID].map(sample.groupby("market_id")["T_utc"].first())
    covered = (hourly[S.T] >= t0) & (
        hourly[S.T] + pd.Timedelta(hours=L.HORIZON_HOURS) <= t0 + pd.Timedelta(hours=7))

    trades = LB.build_labels(hourly[covered], mt)
    snaps = LB.build_labels(hourly)[covered.to_numpy()].reset_index(drop=True)

    print(f"{len(trades):,} comparable rows, {trades[S.MARKET_ID].nunique():,} markets, "
          f"{int((trades[L.HORIZON_GAP_S] <= 3600).sum()):,} within 60 min of the mark, "
          f"{int(trades[L.LABEL_ELIGIBLE].sum()):,} label-eligible")
    failed = len(trades) == 0
    for col in (L.P_AT_HORIZON, L.HORIZON_TRADE_TS, L.HORIZON_GAP_S, L.TRADES_IN_HORIZON,
                L.DELTA_PP, L.LABEL_CLASS, L.LABEL_ELIGIBLE, L.LABEL_EXCLUDED_REASON):
        x, y = trades[col], snaps[col]
        if col in (L.P_AT_HORIZON, L.DELTA_PP):
            same = (x - y).abs() <= 1e-9
        else:
            same = x == y
        bad = int((~(same.fillna(False) | (x.isna() & y.isna()))).sum())
        failed |= bad > 0
        print(f"  {col:<24}{bad:>7,} mismatches")
    if failed:
        raise SystemExit("the two pricing paths disagree")


if __name__ == "__main__":
    main()
