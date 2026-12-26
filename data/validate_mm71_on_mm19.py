"""
Validate the MM-71 assembly on the real Sprint 1 data.

WHY
    assemble.py is tested on fixtures, and the full Feb 6-13 hourly output does not exist
    yet. The MM-19 sample is the only real Polymarket data on hand, so this reuses the
    MM-70 validation adapter to build real snapshot rows and real labels, then assembles
    them and reports the counts MM-71's acceptance criteria ask for: candidate and usable
    observations, tokens, markets and independent events.

WHAT IT IS NOT
    Not the Sprint 3 dataset. One row per market at its PolyBench snapshot T, not an
    hourly grid, so the observation count is roughly one per market rather than one per
    market-hour. The event-grouped splits, the leakage check and the counting ladder are
    exactly what will run on the real hourly output; the row count is not.

RUN
    python data/validate_mm71_on_mm19.py \
        --sample "../sample_for_MM-19_v2.csv" \
        --trades "../trades_for_MM-19.parquet" \
        --out ../mm71_validation
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

import assemble as A
import dataset_schema as D
import label_schema as L
import labels as LB
import pipeline as P
import schema as S
import validate_mm70_on_mm19 as V70


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--sample", required=True, help="sample_for_MM-19_v2.csv")
    p.add_argument("--trades", required=True, help="trades_for_MM-19.parquet")
    p.add_argument("--out", required=True)
    p.add_argument("--max-horizon-gap-minutes", type=int, default=60,
                   help="60 is the MM-70 recommendation; 30 is the provisional default")
    a = p.parse_args(argv)

    print("reading the sample ...")
    sample = V70.load_sample(a.sample)
    meta, meta_report = V70.build_metadata(sample)

    print("reading trades ...")
    raw = pd.read_parquet(a.trades)
    outcome_seq = sample.set_index("token_id")["outcome_position"] + 1
    v1 = V70.to_v1_shape(raw, outcome_seq)
    del raw

    print("joining and pricing ...")
    markets, mt, prep = P.prepare_market_trades({S.FOLDER_STANDARD: v1}, meta)
    snap = V70.build_snapshot_frame(markets, mt, sample)
    print(f"  {len(snap):,} snapshot rows")

    print("building labels ...")
    cap_s = a.max_horizon_gap_minutes * 60
    lab = LB.build_labels(snap, mt, max_horizon_gap_s=cap_s)

    print("assembling ...")
    frame = A.assemble(snap, lab)

    params = {
        "sample": Path(a.sample).name,
        "trades": Path(a.trades).name,
        "max_horizon_gap_s": cap_s,
        "split_fractions": D.DEFAULT_SPLIT_FRACTIONS,
        "split_salt": D.DEFAULT_SPLIT_SALT,
        "horizon_hours": L.HORIZON_HOURS,
        "grain": "one row per market at its PolyBench snapshot T, YES side",
    }
    man = A.manifest(frame, params)
    man["sample"] = meta_report
    man["join"] = prep["join_funnel"]

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(out / "mm71_validation_dataset.parquet", index=False)
    (out / "mm71_validation_manifest.json").write_text(
        json.dumps(man, indent=2, default=str), encoding="utf-8")

    c = man["counts"]
    print()
    print("=" * 70)
    print(f"MM-71 ASSEMBLY, cap {a.max_horizon_gap_minutes} min")
    print(f"dataset_version {man['dataset_version']}")
    print("=" * 70)
    print(f"{'':12}{'obs':>9}{'usable':>9}{'markets':>9}{'events':>8}{'tokens':>8}")
    print(f"{'candidate':12}{c['candidate']['observations']:>9,}"
          f"{c['usable']['observations']:>9,}{c['candidate']['markets']:>9,}"
          f"{c['candidate']['events']:>8,}{c['candidate']['tokens']:>8,}")
    for name in D.SPLITS:
        s = c["per_split"][name]
        print(f"{name:12}{s['candidate']['observations']:>9,}"
              f"{s['usable']['observations']:>9,}{s['usable']['markets']:>9,}"
              f"{s['usable']['events']:>8,}{s['usable']['tokens']:>8,}")

    print()
    print("usable share of all usable observations")
    for name in D.SPLITS:
        share = c["per_split"][name]["usable_share_of_usable_total"]
        print(f"  {name:12}{share if share is None else f'{share:.1%}':>8}")

    print()
    print("label distribution per split (usable rows)")
    for name in D.SPLITS:
        dist = c["per_split"][name].get("label_distribution")
        print(f"  {name:12}{dist}")

    print()
    print("largest single event inside each split")
    for name, s in c["largest_group_per_split"].items():
        print(f"  {name:12}{s['largest_group_share']:.1%}  ({s['largest_group']})")

    print()
    present = set(man["leakage_check"]["feature_columns"])
    absent = [c for c in D.FEATURE_COLUMNS if c not in present]
    print(f"leakage check: {len(present)} of {len(D.FEATURE_COLUMNS)} declared feature "
          f"columns present, {len(man['leakage_check']['withheld_columns'])} withheld")
    if absent:
        print(f"  not present in this input: {', '.join(absent)}")
        print("  The MM-19 adapter builds a snapshot frame with a price at T and its")
        print("  freshness, not Kristina's engineered features, so those columns are")
        print("  exercised by test_assemble.py against her committed sample output")
        print("  rather than here. The split, count and leakage machinery is the same.")
    for w in c["warnings"]:
        print(f"WARNING: {w}")
    print()
    print(f"written to {out}")


if __name__ == "__main__":
    main()
