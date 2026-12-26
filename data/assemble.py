"""
MM-71: assemble the validated market-feature dataset.

WHAT IT DOES
    Takes Kristina's hourly snapshots with market-state features (MM-68/69) and the
    six-hour labels (MM-70), joins them on the observation key, classifies every column
    into a role, assigns event-grouped train / validation / test splits, counts the
    result at token / market / event / observation level, and writes one Parquet plus a
    manifest that records how it was built.

    It trains nothing. Splits are assignments, not models.

THE THREE THINGS THAT CAN GO WRONG, AND WHAT STOPS THEM
    1. A future-derived column reaching the feature set. Stopped structurally:
       partition_columns() places every column of the frame in exactly one role from
       dataset_schema and raises on any column it does not recognise, and
       check_no_leakage() then asserts the feature set is disjoint from the label, audit
       and identifier roles and that no feature name carries a forward-looking marker.
       A new upstream column fails the build until somebody classifies it. That is the
       point: silence is the failure mode worth engineering against.

    2. Observations from one event landing on both sides of a split. YES and NO tokens
       are near-perfect mirrors and related markets are one event at several strike
       levels (three Puffpaw FDV thresholds, several Trump deportation brackets), so a
       row-level split leaks the answer. Splits are assigned to the event, never the row,
       and a test asserts no event spans two splits.

    3. The join matching nothing. A (market_id, T) join that silently matches zero rows
       produces a dataset of all-null labels that looks structurally fine. This happened
       during MM-70 for a different reason (microsecond timestamps read as seconds) and
       it surfaced as empty results rather than an error. assemble() therefore checks the
       match count and refuses to continue if labels were supplied and none of them
       landed.

WHY HASHING AND NOT SHUFFLING
    Splits come from a hash of the group key, not from a seeded shuffle. A shuffle of N
    groups reassigns most groups when the N+1th arrives; a hash does not move any
    existing group. The full Feb 6-13 run and then later months will grow this dataset,
    and a train/test boundary that silently moves between runs makes two Sprint 3 numbers
    incomparable for no visible reason.

    The cost is that proportions are approximate rather than exact, and lumpy when there
    are few events. The manifest reports the realised shares and the largest event's
    share of each split so the lumpiness is visible instead of assumed away. On the 3
    events in Kristina's committed sample it is very lumpy; that is a property of a
    4-market sample, not of the method.

RUN
    python data/assemble.py \
        --snapshots data/sample_output/hourly_features.parquet \
        --labels    output/labels/mm70_labels.parquet \
        --out       output/dataset
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

import dataset_schema as D
import label_schema as L
import labels as LB
import schema as S

_ID_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------
def _utc(frame: pd.DataFrame) -> pd.DataFrame:
    """Return a copy with T as tz-aware UTC.

    Both inputs arrive as Parquet, and a round trip can hand T back tz-naive. Merging a
    tz-aware column against a naive one raises, which would turn a cosmetic dtype
    difference into a failed build and, worse, hide the check below that a join matching
    nothing is a bug. Normalising first means the only thing left for that check to catch
    is a real mismatch of keys.
    """
    out = frame.copy()
    if S.T in out.columns:
        out[S.T] = pd.to_datetime(out[S.T], utc=True)
    return out


def observation_id(frame: pd.DataFrame) -> pd.Series:
    """market_id@T, one string per observation.

    T is normalised to UTC and printed to the second. Kristina's T is always the top of
    an hour, but formatting to the second rather than the hour means an id stays correct
    if the grain ever gets finer, and stays readable either way.
    """
    t = pd.to_datetime(frame[S.T], utc=True)
    return (frame[S.MARKET_ID].astype("string")
            + "@" + t.dt.strftime(_ID_FORMAT)).astype("string")


def split_group(frame: pd.DataFrame) -> pd.Series:
    """The unit a split is assigned to.

    The event where there is one, the market otherwise. A market with no event_id is its
    own group rather than being pooled with every other null, which is what a plain
    groupby on a null event_id would do: that would put unrelated markets in one group
    and drag them all into the same split.

    The "market:" prefix keeps the two namespaces apart, so a market id can never collide
    with an event id.
    """
    event = frame[S.EVENT_ID].astype("string")
    market = ("market:" + frame[S.MARKET_ID].astype("string")).astype("string")
    return event.where(event.notna() & (event.str.len() > 0), market)


def _group_fraction(group: str, salt: str) -> float:
    """Deterministic value in [0, 1) for a group key. Stable across runs and platforms."""
    digest = hashlib.blake2b(f"{salt}:{group}".encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2 ** 64


def assign_splits(frame: pd.DataFrame,
                  fractions: dict[str, float] | None = None,
                  salt: str = D.DEFAULT_SPLIT_SALT) -> tuple[pd.Series, pd.Series]:
    """Event-grouped split assignment. Returns (split, split_group), aligned to frame."""
    fractions = dict(fractions or D.DEFAULT_SPLIT_FRACTIONS)
    missing = [s for s in D.SPLITS if s not in fractions]
    if missing:
        raise ValueError(f"split fractions missing {missing}; need all of {D.SPLITS}")
    total = sum(fractions[s] for s in D.SPLITS)
    if abs(total - 1.0) > 1e-9:
        raise ValueError(f"split fractions must sum to 1, got {total}")

    groups = split_group(frame)
    # One hash per distinct group, then mapped back, so a group with 400 rows is hashed
    # once and every one of its rows necessarily lands in the same split.
    cut_train = fractions[D.TRAIN]
    cut_val = cut_train + fractions[D.VALIDATION]
    assignment = {}
    for g in groups.dropna().unique():
        u = _group_fraction(str(g), salt)
        assignment[g] = (D.TRAIN if u < cut_train
                         else D.VALIDATION if u < cut_val
                         else D.TEST)
    return groups.map(assignment).astype("string"), groups


# ---------------------------------------------------------------------------
# Column roles and the leakage check
# ---------------------------------------------------------------------------
def partition_columns(frame: pd.DataFrame) -> dict[str, list[str]]:
    """Group the frame's columns by declared role. Raise on anything undeclared.

    This is the guard that makes the no-leakage claim mean something. An unclassified
    column is a build failure, not a warning, because the alternative is a column of
    unknown provenance sitting next to the features.
    """
    declared = {c: role for role, cols in D.ROLES.items() for c in cols}

    duplicated = [c for c in declared
                  if sum(c in cols for cols in D.ROLES.values()) > 1]
    if duplicated:
        raise AssertionError(
            f"dataset_schema declares {sorted(set(duplicated))} in more than one role; "
            "a column has exactly one role.")

    unknown = [c for c in frame.columns if c not in declared]
    if unknown:
        raise AssertionError(
            f"{len(unknown)} column(s) not declared in dataset_schema: {unknown}. "
            "Add each to the role it belongs to. If it is derived from data after T it "
            "goes in AUDIT_COLUMNS or LABEL_COLUMNS, never FEATURE_COLUMNS.")

    # Declared order, not frame order, so the output column order is a property of the
    # schema rather than of whatever order the inputs happened to arrive in.
    present = set(frame.columns)
    return {role: [c for c in cols if c in present] for role, cols in D.ROLES.items()}


def check_no_leakage(frame: pd.DataFrame) -> dict:
    """Assert the feature set holds nothing derived from after T. Returns what it checked."""
    roles = partition_columns(frame)
    features = roles["feature"]

    withheld = {c for role in D.ROLES_WITHHELD_FROM_FEATURES for c in D.ROLES[role]}
    overlap = sorted(set(features) & withheld)
    if overlap:
        raise AssertionError(
            f"these columns are both features and withheld: {overlap}")

    marked = sorted(c for c in features
                    if any(m in c.lower() for m in D.FORWARD_LOOKING_MARKERS))
    if marked:
        raise AssertionError(
            f"feature column(s) {marked} carry a forward-looking name marker. If the "
            "column really is known at or before T, rename it so it does not read as a "
            "horizon quantity; backward windows are named chg_6h_pp style on purpose.")

    return {
        "features_checked": len(features),
        "feature_columns": features,
        "withheld_columns": sorted(withheld & set(frame.columns)),
        "forward_looking_markers": list(D.FORWARD_LOOKING_MARKERS),
        "note": "chg_6h_pp, volatility_6h, trades_6h and volume_usd_6h are backward "
                "windows ending at T, not the MM-70 forward horizon.",
    }


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------
def assemble(snapshots: pd.DataFrame,
             labels: pd.DataFrame,
             split_fractions: dict[str, float] | None = None,
             split_salt: str = D.DEFAULT_SPLIT_SALT) -> pd.DataFrame:
    """Join snapshots to labels, add keys, usability and splits, and order the columns.

    Left join: every snapshot row survives, excluded ones included, each carrying the
    reason it was excluded. The funnel is then reconstructible from the file without
    rerunning anything, which is the same decision MM-70 made for its own output.
    """
    for col in D.OBSERVATION_KEY:
        if col not in snapshots.columns:
            raise KeyError(f"snapshots is missing the observation key column '{col}'")

    out = LB.attach_labels(_utc(snapshots), _utc(labels))

    # Guard 3 from the module docstring. A join that matches nothing is not an empty
    # result, it is a bug that produces a plausible-looking file.
    if len(labels) > 0:
        matched = int(out[L.LABEL_ELIGIBLE].notna().sum()) if L.LABEL_ELIGIBLE in out else 0
        if matched == 0:
            raise AssertionError(
                f"{len(labels)} label rows were supplied and none matched a snapshot on "
                f"{D.OBSERVATION_KEY}. Check that T is tz-aware UTC on both sides and "
                "that market_id is a string on both sides.")

    out[D.OBSERVATION_ID] = observation_id(out)

    def _flag(column: str, default: bool) -> pd.Series:
        if column not in out.columns:
            return pd.Series(default, index=out.index)
        # astype("boolean") first: a left join leaves object-dtype NA behind, and
        # fillna on an object column is deprecated and silently downcasts.
        return out[column].astype("boolean").fillna(False).astype(bool)

    eligible_at_t = _flag(S.ELIGIBLE, True)
    label_ok = _flag(L.LABEL_ELIGIBLE, False)
    out[D.DATASET_USABLE] = (eligible_at_t & label_ok).astype(bool)

    out[D.SPLIT], out[D.SPLIT_GROUP] = assign_splits(out, split_fractions, split_salt)

    check_no_leakage(out)

    roles = partition_columns(out)
    ordered = (roles["identifier"] + roles["split"] + roles["feature"]
               + roles["label"] + roles["audit"] + roles["quality"]
               + roles["descriptive"])
    return out[ordered]


# ---------------------------------------------------------------------------
# Nick's MM-72 checks, run against the assembled dataset
# ---------------------------------------------------------------------------
def validation_views(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(feature view, label view): what each MM-72 validator should be handed.

    The feature view is everything known at or before T, not only the model inputs. The
    validators need last_trade_ts for the no-future-data rule and eligible plus
    excluded_reason for the exclusion rule, and they skip a rule silently when its columns
    are missing. dataset_usable is left out because it depends on the label.
    """
    roles = partition_columns(frame)
    future = set(L.FUTURE_DERIVED_COLUMNS) | set(roles["label"]) | set(roles["audit"])
    feature_view = frame[[c for c in frame.columns
                          if c not in future and c != D.DATASET_USABLE]]
    label_view = frame[roles["identifier"] + roles["label"] + roles["audit"]]
    return feature_view, label_view


def validate_dataset(frame: pd.DataFrame) -> dict:
    """Run the MM-72 validators over the assembled dataset.

    Nick asked me to wire this on the MM-71 side, since the assembly already knows
    which columns play which role and the validators do not.

    One calling convention matters here and is the reason this is not a one-liner.
    `validate_hourly_features` rejects any column starting with `label_`, and any
    column named in `FUTURE_DERIVED_COLUMNS`. That is correct for a feature table and
    wrong for this one, which holds features and labels side by side on purpose. So
    the feature checks run against the columns known at T, and the label checks run against
    the labels; see validation_views(). Running them over the whole frame would report
    a leak that is not there, and somebody would eventually believe it.

    Returns a report rather than raising. A failure here is a finding to read, not a
    reason to destroy the output that produced it.
    """
    try:
        import validators as V
    except ModuleNotFoundError:
        return {"ran": False,
                "reason": "data/validators.py not present; it arrives with MM-72 (PR #6). "
                          "Rerun once that merges to populate this section."}

    feature_view, label_view = validation_views(frame)
    feature_errors = V.validate_hourly_features(
        feature_view, future_cols=L.FUTURE_DERIVED_COLUMNS)
    label_errors = V.validate_labels(label_view)
    return {
        "ran": True,
        "feature_view_columns": len(feature_view.columns),
        "label_view_columns": len(label_view.columns),
        "feature_errors": feature_errors,
        "label_errors": label_errors,
        "passed": not feature_errors and not label_errors,
    }


# ---------------------------------------------------------------------------
# Counting and the manifest
# ---------------------------------------------------------------------------
def _level_counts(frame: pd.DataFrame) -> dict:
    """Observations, tokens, markets and events in a frame.

    Tokens counts both sides. Kristina's grain is one row per market, so a row stands for
    two tokens; the paper reports effective sample size in events, and this is the ladder
    from one to the other.
    """
    tokens = set()
    for col in (S.TOKEN_YES, S.TOKEN_NO):
        if col in frame.columns:
            tokens |= set(frame[col].dropna().astype(str))
    events = frame[S.EVENT_ID].dropna() if S.EVENT_ID in frame.columns else pd.Series(dtype="object")
    return {
        "observations": int(len(frame)),
        "tokens": int(len(tokens)),
        "markets": int(frame[S.MARKET_ID].nunique()) if S.MARKET_ID in frame.columns else 0,
        "events": int(events.nunique()),
        "split_groups": int(frame[D.SPLIT_GROUP].nunique()) if D.SPLIT_GROUP in frame.columns else 0,
    }


def counts(frame: pd.DataFrame, fractions: dict | None = None) -> dict:
    """Counts at every level, for all candidate rows and for usable rows, and per split.

    `fractions` is the target split proportions. Passing it turns on the drift warning
    below; leaving it out only costs that warning.
    """
    usable = frame[frame[D.DATASET_USABLE]] if D.DATASET_USABLE in frame.columns else frame.iloc[:0]
    report = {
        "candidate": _level_counts(frame),
        "usable": _level_counts(usable),
        "per_split": {},
    }
    for name in D.SPLITS:
        rows = frame[frame[D.SPLIT] == name]
        u = rows[rows[D.DATASET_USABLE]]
        report["per_split"][name] = {
            "candidate": _level_counts(rows),
            "usable": _level_counts(u),
            "usable_share_of_usable_total": (
                round(len(u) / len(usable), 4) if len(usable) else None),
        }
        if L.LABEL_CLASS in u.columns and len(u):
            report["per_split"][name]["label_distribution"] = {
                k: int(v) for k, v in u[L.LABEL_CLASS].value_counts().items()}

    # Honesty about lumpiness: the biggest event's weight inside its own split.
    skew = {}
    for name in D.SPLITS:
        u = frame[(frame[D.SPLIT] == name) & frame[D.DATASET_USABLE]]
        if len(u) and D.SPLIT_GROUP in u.columns:
            top = u[D.SPLIT_GROUP].value_counts()
            skew[name] = {"largest_group": str(top.index[0]),
                          "largest_group_share": round(float(top.iloc[0]) / len(u), 4)}
    report["largest_group_per_split"] = skew

    warnings = []
    for name in D.SPLITS:
        if report["per_split"][name]["usable"]["observations"] == 0:
            warnings.append(f"split '{name}' has no usable observations")

    # Events split close to target while observations do not, because event sizes are
    # heavy-tailed: one event can carry a hundred times another's rows. Assigning whole
    # events is the point, so this drift is the accepted cost of not leaking, not a bug.
    # It is still worth saying out loud, because a validation split that quietly holds
    # 10% of the data instead of 15% changes how much a Sprint 3 model-selection result
    # can be trusted, and nobody would think to look.
    for name in D.SPLITS:
        share = report["per_split"][name].get("usable_share_of_usable_total")
        target = fractions.get(name) if fractions else None
        if share is None or target is None:
            continue
        if abs(share - target) >= 0.04:
            warnings.append(
                f"split '{name}' holds {share:.1%} of usable observations against a "
                f"{target:.0%} target; events are grouped whole and vary in size, so "
                f"observation shares drift even when event shares do not")
    # Class balance can differ between splits even though no event crosses a boundary,
    # because quiet events and busy ones are assigned independently of how they move.
    # A model selected on a validation split with a different FLAT rate than it trained
    # on is being selected against the wrong prior, and the symptom in Sprint 3 would be
    # a validation score that does not survive contact with test. Cheaper to say here.
    flat_rates = {}
    for name in D.SPLITS:
        dist = report["per_split"][name].get("label_distribution") or {}
        total = sum(dist.values())
        if total:
            flat_rates[name] = dist.get("FLAT", 0) / total
    if len(flat_rates) > 1:
        spread = max(flat_rates.values()) - min(flat_rates.values())
        report["flat_rate_per_split"] = {k: round(v, 4) for k, v in flat_rates.items()}
        report["flat_rate_spread"] = round(spread, 4)
        if spread >= 0.05:
            detail = ", ".join(f"{k} {v:.1%}" for k, v in flat_rates.items())
            warnings.append(
                f"FLAT rate differs by {spread:.1%} across splits ({detail}); a model "
                f"selected on validation is being selected against a different class "
                f"prior than it trained on")

    for name, s in skew.items():
        if s["largest_group_share"] > 0.5:
            warnings.append(
                f"split '{name}' is {s['largest_group_share']:.0%} one event "
                f"({s['largest_group']})")
    report["warnings"] = warnings
    return report


def content_hash(frame: pd.DataFrame, params: dict) -> str:
    """Identify the data and its construction, so two runs can be compared.

    Covers every value in the frame. Hashing only the ids and splits would give the same
    version to two builds with different labels, for example at different staleness caps.
    """
    h = hashlib.blake2b(digest_size=16)
    h.update(json.dumps(params, sort_keys=True, default=str).encode("utf-8"))
    for column in frame.columns:
        values = frame[column]
        if values.dtype == object:          # question, category: lists are not hashable
            values = values.map(str)
        h.update(column.encode("utf-8"))
        h.update(pd.util.hash_pandas_object(values, index=False).to_numpy().tobytes())
    return h.hexdigest()


def manifest(frame: pd.DataFrame, params: dict) -> dict:
    """Everything needed to say what this file is and how to rebuild it."""
    digest = content_hash(frame, params)
    roles = partition_columns(frame)
    groups = (frame[[D.SPLIT_GROUP, D.SPLIT]].drop_duplicates()
              .sort_values(D.SPLIT_GROUP))
    return {
        "ticket": "MM-71",
        "schema_version": D.SCHEMA_VERSION,
        "dataset_version": f"{D.SCHEMA_VERSION}+{digest[:12]}",
        "content_hash": digest,
        "built_at": datetime.now(timezone.utc).strftime(_ID_FORMAT),
        "parameters": params,
        "observation_key": D.OBSERVATION_KEY,
        "column_roles": roles,
        "leakage_check": check_no_leakage(frame),
        "mm72_validation": validate_dataset(frame),
        "counts": counts(frame, params.get("split_fractions")),
        "split_assignment": dict(zip(groups[D.SPLIT_GROUP].astype(str),
                                     groups[D.SPLIT].astype(str))),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="MM-71: assemble the validated dataset.")
    p.add_argument("--snapshots", required=True,
                   help="hourly_features Parquet from MM-68/69")
    p.add_argument("--labels", required=True, help="label Parquet from MM-70")
    p.add_argument("--out", required=True, help="output directory")
    p.add_argument("--train-frac", type=float, default=D.DEFAULT_SPLIT_FRACTIONS[D.TRAIN])
    p.add_argument("--validation-frac", type=float,
                   default=D.DEFAULT_SPLIT_FRACTIONS[D.VALIDATION])
    p.add_argument("--split-salt", default=D.DEFAULT_SPLIT_SALT,
                   help="changing this reshuffles every split; do not change it casually")
    a = p.parse_args(argv)

    fractions = {
        D.TRAIN: a.train_frac,
        D.VALIDATION: a.validation_frac,
        D.TEST: round(1.0 - a.train_frac - a.validation_frac, 10),
    }

    snapshots = pd.read_parquet(a.snapshots)
    lab = pd.read_parquet(a.labels)
    print(f"snapshots {len(snapshots):,} rows, labels {len(lab):,} rows")

    frame = assemble(snapshots, lab, fractions, a.split_salt)

    params = {
        "snapshots": Path(a.snapshots).name,   # names only: a local path would change the version
        "labels": Path(a.labels).name,
        "split_fractions": fractions,
        "split_salt": a.split_salt,
        "horizon_hours": L.HORIZON_HOURS,
        "grouping": "event_id where present, otherwise the market on its own",
    }
    man = manifest(frame, params)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(out / "mm71_dataset.parquet", index=False)
    (out / "mm71_split_manifest.json").write_text(
        json.dumps(man, indent=2, default=str), encoding="utf-8")

    c = man["counts"]
    print()
    print(f"dataset_version {man['dataset_version']}")
    print(f"{'':12}{'obs':>9}{'usable':>9}{'markets':>9}{'events':>8}{'tokens':>8}")
    print(f"{'candidate':12}{c['candidate']['observations']:>9,}"
          f"{c['usable']['observations']:>9,}{c['candidate']['markets']:>9,}"
          f"{c['candidate']['events']:>8,}{c['candidate']['tokens']:>8,}")
    for name in D.SPLITS:
        s = c["per_split"][name]
        print(f"{name:12}{s['candidate']['observations']:>9,}"
              f"{s['usable']['observations']:>9,}{s['usable']['markets']:>9,}"
              f"{s['usable']['events']:>8,}{s['usable']['tokens']:>8,}")
    v = man["mm72_validation"]
    if not v["ran"]:
        print(f"\nMM-72 validators: not run ({v['reason']})")
    elif v["passed"]:
        print(f"\nMM-72 validators: passed "
              f"({v['feature_view_columns']} feature columns, "
              f"{v['label_view_columns']} label columns checked)")
    else:
        print("\nMM-72 validators: FAILED")
        for e in v["feature_errors"] + v["label_errors"]:
            print(f"  {e}")

    for w in c["warnings"]:
        print(f"WARNING: {w}")
    print()
    print(f"written to {out}")


if __name__ == "__main__":
    main()
