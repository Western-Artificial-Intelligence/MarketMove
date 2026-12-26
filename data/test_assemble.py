"""
Tests for MM-71 assembly (data/assemble.py).

Fixtures only, no data files. The three properties worth most of the effort here are the
MM-71 acceptance criteria that can actually be falsified by a test:
    - no event's observations land on both sides of a split;
    - no future-derived column can reach the feature set;
    - a join that matches nothing fails loudly rather than producing a plausible file.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

import assemble as A
import dataset_schema as D
import label_schema as L
import labels as LB  # noqa: E402
import schema as S

TOK = "9" * 77           # token ids are 75-78 digits and must stay strings
START = pd.Timestamp("2026-02-01T00:00:00Z")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def make_snapshots(markets_by_event: dict[str, list[str]], hours: int = 4,
                   with_end_ts: bool = True) -> pd.DataFrame:
    """One row per market per hour, shaped like MM-68/69 hourly_features output."""
    rows = []
    for event, markets in markets_by_event.items():
        for m in markets:
            for h in range(hours):
                rows.append({
                    S.MARKET_ID: m,
                    S.EVENT_ID: event,
                    S.TOKEN_YES: TOK[:-1] + "1",
                    S.TOKEN_NO: TOK[:-1] + "2",
                    S.T: START + pd.Timedelta(hours=h),
                    S.QUESTION: f"Will {m} happen?",
                    S.CATEGORY: "politics",
                    S.SOURCE_FOLDER: "standard",
                    S.PRICE: 0.40 + 0.01 * h,
                    "price_dist_from_half": abs(0.40 + 0.01 * h - 0.5),
                    S.LAST_TRADE_TS: START + pd.Timedelta(hours=h, minutes=-5),
                    S.LAST_TRADE_AGE_S: 300.0,
                    "chg_1h_pp": 1.0,
                    "chg_6h_pp": 2.0,
                    "volatility_6h": 0.01,
                    "volatility_24h": 0.02,
                    "trades_1h": 5, "trades_6h": 30, "trades_24h": 100,
                    "volume_usd_1h": 50.0, "volume_usd_6h": 300.0, "volume_usd_24h": 900.0,
                    "hours_to_end": 100.0,
                    "insufficient_history_1h": False,
                    "insufficient_history_6h": False,
                    "insufficient_history_24h": False,
                    S.ELIGIBLE: True,
                    S.EXCLUDED_REASON: pd.NA,
                    **({S.END_TS: START + pd.Timedelta(hours=200)} if with_end_ts else {}),
                })
    df = pd.DataFrame(rows)
    for c in (S.MARKET_ID, S.EVENT_ID, S.TOKEN_YES, S.TOKEN_NO):
        df[c] = df[c].astype("string")
    df[S.EXCLUDED_REASON] = df[S.EXCLUDED_REASON].astype("string")
    return df


def make_labels(snapshots: pd.DataFrame, eligible: bool = True) -> pd.DataFrame:
    """Label rows for every snapshot row, shaped like MM-70 output."""
    n = len(snapshots)
    return pd.DataFrame({
        S.MARKET_ID: snapshots[S.MARKET_ID].values,
        S.T: snapshots[S.T].values,
        L.T_PLUS_H: snapshots[S.T].values + pd.Timedelta(hours=L.HORIZON_HOURS),
        L.P_AT_HORIZON: [0.45] * n,
        L.HORIZON_TRADE_TS: snapshots[S.T].values + pd.Timedelta(hours=5, minutes=50),
        L.HORIZON_GAP_S: [600.0] * n,
        L.DELTA_PP: [5.0] * n,
        L.DELTA_LOGODDS: [0.2] * n,
        L.LABEL_CLASS: [L.UP] * n,
        L.SIGNIFICANT_MOVE: [True] * n,
        L.TRADES_IN_HORIZON: [12] * n,
        L.VOLUME_USD_IN_HORIZON: [120.0] * n,
        L.RESOLVES_IN_HORIZON: [False] * n,
        L.LABEL_ELIGIBLE: [eligible] * n,
        L.LABEL_EXCLUDED_REASON: pd.array([None if eligible else L.LBL_STALE_HORIZON] * n,
                                          dtype="string"),
    })


@pytest.fixture
def simple():
    """Two events; the first has three markets, so it can prove grouping works."""
    snaps = make_snapshots({"ev-A": ["m1", "m2", "m3"], "ev-B": ["m4"]})
    return snaps, make_labels(snaps)


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------
def test_observation_id_is_market_and_hour_and_is_unique(simple):
    snaps, _ = simple
    ids = A.observation_id(snaps)
    assert ids.iloc[0] == "m1@2026-02-01T00:00:00Z"
    assert ids.is_unique


def test_observation_id_survives_a_naive_timestamp_column():
    """A Parquet round trip can hand back tz-naive timestamps; the id must not shift."""
    snaps = make_snapshots({"ev-A": ["m1"]})
    naive = snaps.copy()
    naive[S.T] = naive[S.T].dt.tz_localize(None)
    assert list(A.observation_id(naive)) == list(A.observation_id(snaps))


def test_split_group_uses_the_event_when_there_is_one(simple):
    snaps, _ = simple
    assert set(A.split_group(snaps)) == {"ev-A", "ev-B"}


def test_markets_without_an_event_are_not_pooled_together():
    """A null event_id must not drag unrelated markets into one split."""
    snaps = make_snapshots({"ev-A": ["m1"]})
    orphans = make_snapshots({"x": ["m8", "m9"]})
    orphans[S.EVENT_ID] = pd.array([None] * len(orphans), dtype="string")
    both = pd.concat([snaps, orphans], ignore_index=True)

    groups = set(A.split_group(both))
    assert groups == {"ev-A", "market:m8", "market:m9"}


def test_an_empty_string_event_is_treated_as_missing():
    snaps = make_snapshots({"": ["m1"]})
    assert set(A.split_group(snaps)) == {"market:m1"}


# ---------------------------------------------------------------------------
# Splits: the acceptance criterion
# ---------------------------------------------------------------------------
def test_no_event_lands_in_two_splits(simple):
    snaps, _ = simple
    split, groups = A.assign_splits(snaps)
    per_group = pd.DataFrame({"g": groups, "s": split}).groupby("g")["s"].nunique()
    assert (per_group == 1).all()


def test_every_market_of_one_event_gets_the_same_split(simple):
    """ev-A has m1, m2 and m3. All three must move together or the mirror leaks."""
    snaps, _ = simple
    split, _ = A.assign_splits(snaps)
    a_rows = split[snaps[S.EVENT_ID] == "ev-A"]
    assert a_rows.nunique() == 1


def test_assignment_is_deterministic(simple):
    snaps, _ = simple
    first, _ = A.assign_splits(snaps)
    second, _ = A.assign_splits(snaps)
    assert list(first) == list(second)


def test_adding_new_events_does_not_move_the_old_ones():
    """The reason for hashing rather than shuffling. A shuffle fails this test."""
    small = make_snapshots({"ev-A": ["m1"], "ev-B": ["m2"], "ev-C": ["m3"]})
    big = make_snapshots({f"ev-{c}": [f"m{i}"] for i, c in enumerate("ABCDEFGHIJ")})

    before = dict(zip(A.split_group(small), A.assign_splits(small)[0]))
    after = dict(zip(A.split_group(big), A.assign_splits(big)[0]))
    for group, split in before.items():
        assert after[group] == split


def test_changing_the_salt_changes_the_assignment():
    many = make_snapshots({f"ev-{i}": [f"m{i}"] for i in range(40)})
    a = list(A.assign_splits(many, salt="salt-one")[0])
    b = list(A.assign_splits(many, salt="salt-two")[0])
    assert a != b


def test_fractions_are_roughly_honoured_over_many_events():
    many = make_snapshots({f"ev-{i}": [f"m{i}"] for i in range(600)}, hours=1)
    split, _ = A.assign_splits(many)
    share = split.value_counts(normalize=True)
    assert abs(share[D.TRAIN] - 0.70) < 0.06
    assert abs(share[D.VALIDATION] - 0.15) < 0.05
    assert abs(share[D.TEST] - 0.15) < 0.05


def test_fractions_must_sum_to_one(simple):
    snaps, _ = simple
    with pytest.raises(ValueError, match="sum to 1"):
        A.assign_splits(snaps, {D.TRAIN: 0.8, D.VALIDATION: 0.3, D.TEST: 0.1})


def test_a_missing_split_fraction_is_rejected(simple):
    snaps, _ = simple
    with pytest.raises(ValueError, match="missing"):
        A.assign_splits(snaps, {D.TRAIN: 0.8, D.VALIDATION: 0.2})


# ---------------------------------------------------------------------------
# Column roles and leakage
# ---------------------------------------------------------------------------
def test_every_column_of_a_built_dataset_has_a_role(simple):
    frame = A.assemble(*simple)
    roles = A.partition_columns(frame)
    placed = sum(len(v) for v in roles.values())
    assert placed == len(frame.columns)


def test_an_undeclared_column_fails_the_build(simple):
    """The guard that keeps an unknown upstream column out of the feature set."""
    snaps, lab = simple
    snaps = snaps.copy()
    snaps["mystery_new_feature"] = 1.0
    with pytest.raises(AssertionError, match="not declared in dataset_schema"):
        A.assemble(snaps, lab)


def test_the_label_columns_are_never_features(simple):
    frame = A.assemble(*simple)
    features = set(A.partition_columns(frame)["feature"])
    assert not (features & set(L.LABEL_COLUMNS))
    assert not (features & set(L.AUDIT_COLUMNS))
    assert L.P_AT_HORIZON not in features
    assert L.HORIZON_GAP_S not in features


def test_leakage_check_catches_a_label_promoted_to_a_feature(simple, monkeypatch):
    frame = A.assemble(*simple)
    monkeypatch.setattr(D, "FEATURE_COLUMNS", D.FEATURE_COLUMNS + [L.DELTA_PP])
    monkeypatch.setattr(D, "ROLES", {**D.ROLES, "feature": D.FEATURE_COLUMNS})
    with pytest.raises(AssertionError):
        A.check_no_leakage(frame)


def test_leakage_check_catches_a_forward_looking_name(simple, monkeypatch):
    snaps, lab = simple
    snaps = snaps.copy()
    snaps["price_at_horizon_end"] = 0.5
    monkeypatch.setattr(D, "FEATURE_COLUMNS", D.FEATURE_COLUMNS + ["price_at_horizon_end"])
    monkeypatch.setattr(D, "ROLES", {**D.ROLES, "feature": D.FEATURE_COLUMNS})
    with pytest.raises(AssertionError, match="forward-looking name marker"):
        A.assemble(snaps, lab)


def test_backward_six_hour_windows_are_features_not_leaks(simple):
    """chg_6h_pp ends at T. It reads like the horizon and is not. Pin it down."""
    frame = A.assemble(*simple)
    features = A.partition_columns(frame)["feature"]
    for c in ("chg_6h_pp", "volatility_6h", "trades_6h", "volume_usd_6h"):
        assert c in features


def test_features_come_before_labels_in_the_column_order(simple):
    frame = A.assemble(*simple)
    cols = list(frame.columns)
    assert cols[0] == D.OBSERVATION_ID
    assert cols.index(S.PRICE) < cols.index(L.DELTA_PP)
    assert cols.index(L.DELTA_PP) < cols.index(L.HORIZON_GAP_S)


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------
def test_every_snapshot_row_survives_the_join(simple):
    snaps, lab = simple
    assert len(A.assemble(snaps, lab)) == len(snaps)


def test_excluded_rows_stay_in_the_file_with_their_reason():
    """The funnel has to be reconstructible from the output without rerunning."""
    snaps = make_snapshots({"ev-A": ["m1", "m2"]})
    snaps.loc[snaps[S.MARKET_ID] == "m2", S.ELIGIBLE] = False
    snaps.loc[snaps[S.MARKET_ID] == "m2", S.EXCLUDED_REASON] = S.EXCL_STALE

    frame = A.assemble(snaps, make_labels(snaps))
    kept = frame[frame[S.MARKET_ID] == "m2"]
    assert len(kept) == 4
    assert not kept[D.DATASET_USABLE].any()
    assert (kept[S.EXCLUDED_REASON] == S.EXCL_STALE).all()


def test_usable_needs_both_a_good_snapshot_and_a_good_label(simple):
    snaps, _ = simple
    assert A.assemble(snaps, make_labels(snaps, eligible=True))[D.DATASET_USABLE].all()
    assert not A.assemble(snaps, make_labels(snaps, eligible=False))[D.DATASET_USABLE].any()


def test_a_snapshot_with_no_label_row_is_not_usable(simple):
    """A left join leaves label_eligible as NA. NA must not count as usable."""
    snaps, lab = simple
    frame = A.assemble(snaps, lab.iloc[:4])
    assert frame[D.DATASET_USABLE].sum() == 4
    assert frame[L.LABEL_ELIGIBLE].isna().sum() == len(snaps) - 4


def test_a_join_that_matches_nothing_raises(simple):
    """Guard 3: an all-null label column is a bug, not an empty result."""
    snaps, lab = simple
    lab = lab.copy()
    lab[S.T] = lab[S.T] + pd.Timedelta(minutes=37)      # no longer on the hour
    with pytest.raises(AssertionError, match="none matched"):
        A.assemble(snaps, lab)


def test_a_tz_naive_label_frame_still_joins(simple):
    """make_labels builds T with .values, which drops the timezone, exactly as a Parquet
    round trip can. That must join, not raise, or the "none matched" guard never runs."""
    snaps, lab = simple
    assert lab[S.T].dt.tz is None
    assert snaps[S.T].dt.tz is not None
    frame = A.assemble(snaps, lab)
    assert frame[D.DATASET_USABLE].all()


def test_missing_observation_key_is_reported_clearly(simple):
    snaps, lab = simple
    with pytest.raises(KeyError, match="observation key"):
        A.assemble(snaps.drop(columns=[S.T]), lab)


def test_it_works_when_the_snapshots_carry_no_end_ts():
    """Kristina's committed sample output has no end_ts column."""
    snaps = make_snapshots({"ev-A": ["m1"]}, with_end_ts=False)
    frame = A.assemble(snaps, make_labels(snaps))
    assert S.END_TS not in frame.columns
    assert len(frame) == len(snaps)


# ---------------------------------------------------------------------------
# Counts and manifest
# ---------------------------------------------------------------------------
def test_counts_report_every_level(simple):
    frame = A.assemble(*simple)
    c = A.counts(frame)
    assert c["candidate"]["observations"] == 16        # 4 markets x 4 hours
    assert c["candidate"]["markets"] == 4
    assert c["candidate"]["events"] == 2
    assert c["candidate"]["tokens"] == 2              # fixture reuses one token pair
    assert c["usable"]["observations"] == 16


def test_per_split_usable_adds_up_to_the_total(simple):
    frame = A.assemble(*simple)
    c = A.counts(frame)
    total = sum(c["per_split"][s]["usable"]["observations"] for s in D.SPLITS)
    assert total == c["usable"]["observations"]


def test_counts_warn_when_a_split_is_empty(simple):
    frame = A.assemble(*simple)
    c = A.counts(frame)
    empty = [s for s in D.SPLITS
             if c["per_split"][s]["usable"]["observations"] == 0]
    assert len(c["warnings"]) >= len(empty)


def test_manifest_assigns_every_group_exactly_once(simple):
    frame = A.assemble(*simple)
    man = A.manifest(frame, {"test": True})
    assert set(man["split_assignment"]) == set(frame[D.SPLIT_GROUP].astype(str))
    assert set(man["split_assignment"].values()) <= set(D.SPLITS)


def test_content_hash_is_stable_for_the_same_data(simple):
    frame = A.assemble(*simple)
    assert A.content_hash(frame, {"p": 1}) == A.content_hash(frame, {"p": 1})


def test_content_hash_changes_when_a_split_moves(simple):
    frame = A.assemble(*simple)
    moved = frame.copy()
    moved.loc[moved.index[0], D.SPLIT] = (
        D.TEST if moved[D.SPLIT].iloc[0] != D.TEST else D.TRAIN)
    assert A.content_hash(frame, {"p": 1}) != A.content_hash(moved, {"p": 1})


def test_content_hash_changes_when_parameters_change(simple):
    frame = A.assemble(*simple)
    assert A.content_hash(frame, {"cap": 1800}) != A.content_hash(frame, {"cap": 3600})


# ---------------------------------------------------------------------------
# Against the real committed artifact
# ---------------------------------------------------------------------------
SAMPLE_OUTPUT = Path(__file__).parent / "sample_output" / "hourly_features.parquet"


@pytest.mark.skipif(not SAMPLE_OUTPUT.exists(), reason="sample output not present")
def test_assembly_runs_on_the_committed_sample_output():
    """The fixtures use column names I chose. This uses the ones MM-68/69 actually emits.

    Worth having because the MM-19 validation adapter produces only a price at T and its
    freshness, so it never exercises the engineered feature columns. This does, on the
    real artifact, and it is the test that fails first if she adds or renames a column.
    """
    snaps = pd.read_parquet(SAMPLE_OUTPUT)
    frame = A.assemble(snaps, make_labels(snaps))

    assert len(frame) == len(snaps)

    features = A.partition_columns(frame)["feature"]
    for c in D.FEATURE_COLUMNS:
        assert c in features, f"{c} is declared a feature but absent from her output"

    check = A.check_no_leakage(frame)
    assert check["features_checked"] == len(D.FEATURE_COLUMNS)

    # Her ineligible rows must not become usable just because a label attached.
    assert (frame[D.DATASET_USABLE] == frame[S.ELIGIBLE].astype(bool)).all()


@pytest.mark.skipif(not SAMPLE_OUTPUT.exists(), reason="sample output not present")
def test_no_column_of_the_real_output_is_unclassified():
    """If MM-68/69 grows a column, this is the test that says so."""
    snaps = pd.read_parquet(SAMPLE_OUTPUT)
    declared = {c for cols in D.ROLES.values() for c in cols}
    assert not (set(snaps.columns) - declared)


def test_manifest_records_the_leakage_check_it_ran(simple):
    frame = A.assemble(*simple)
    man = A.manifest(frame, {})
    assert man["leakage_check"]["features_checked"] == len(D.FEATURE_COLUMNS)
    assert man["observation_key"] == [S.MARKET_ID, S.T]
    assert man["dataset_version"].startswith(D.SCHEMA_VERSION)


# ---------------------------------------------------------------------------
# validate_dataset: the MM-72 checks, called with the right projection
# ---------------------------------------------------------------------------
def test_validation_reports_rather_than_raises_when_validators_are_absent(simple):
    """validators.py arrives with MM-72. Until it merges the report must say so instead
    of crashing the build, because the dataset is still valid without the checks run."""
    report = A.validate_dataset(A.assemble(*simple))
    assert "ran" in report
    if not report["ran"]:
        assert "MM-72" in report["reason"]


def test_feature_view_holds_everything_known_at_t_and_nothing_after(simple):
    """Handing the validators the whole frame reports a leak that is not there. Handing
    them too little makes rules 4 and 9 skip silently, which reads as a pass."""
    frame = A.assemble(*simple)
    view, _ = A.validation_views(frame)
    cols = set(view.columns)
    assert not cols & (set(L.FUTURE_DERIVED_COLUMNS) | {L.T_PLUS_H, D.DATASET_USABLE})
    assert set(A.partition_columns(frame)["feature"]) <= cols
    assert {S.ELIGIBLE, S.EXCLUDED_REASON, D.SPLIT} <= cols
    assert (S.LAST_TRADE_TS in cols) == (S.LAST_TRADE_TS in frame.columns)


def test_validators_catch_a_planted_leak_and_a_missing_reason():
    """Needs validators.py (MM-72). Proves the rules actually run through this wiring."""
    pytest.importorskip("validators")
    snaps = pd.read_parquet(Path(__file__).parent / "sample_output" / "hourly_features.parquet")
    frame = A.assemble(snaps, LB.build_labels(snaps))
    assert A.validate_dataset(frame)["passed"]

    leaky = frame.copy()
    leaky[S.LAST_TRADE_TS] = leaky[S.T] + pd.Timedelta(hours=1)
    assert any("leakage" in e for e in A.validate_dataset(leaky)["feature_errors"])

    silent = frame.copy()
    silent.loc[~silent[S.ELIGIBLE], S.EXCLUDED_REASON] = pd.NA
    assert any("excluded_reason" in e for e in A.validate_dataset(silent)["feature_errors"])


def test_content_hash_changes_when_a_label_value_changes(simple):
    frame = A.assemble(*simple)
    moved = frame.copy()
    moved[L.DELTA_PP] = moved[L.DELTA_PP] + 1.0
    assert A.content_hash(frame, {"p": 1}) != A.content_hash(moved, {"p": 1})


def test_a_split_that_drifts_from_its_target_share_is_warned_about():
    """Events are assigned whole and vary enormously in size, so observation shares
    drift even when event shares land on target. That is the accepted cost of not
    leaking, but a validation split quietly holding 10% instead of 15% changes how much
    a model-selection number is worth, and nothing else in the report would say so.
    """
    snaps = make_snapshots({f"ev-{i}": [f"m{i}"] for i in range(12)}, hours=4)
    # Make one event enormous so the split holding it has to overshoot.
    big = make_snapshots({"ev-big": [f"big{j}" for j in range(40)]}, hours=4)
    snaps = pd.concat([snaps, big], ignore_index=True)
    frame = A.assemble(snaps, make_labels(snaps))
    report = A.counts(frame, D.DEFAULT_SPLIT_FRACTIONS)
    assert any("against a" in w for w in report["warnings"]), report["warnings"]


def test_no_drift_warning_without_target_fractions(simple):
    """counts() is also called without targets; it must not invent a warning then."""
    frame = A.assemble(*simple)
    assert not any("against a" in w for w in A.counts(frame)["warnings"])


def test_class_balance_drift_between_splits_is_warned_about():
    """No event crosses a split, but quiet and busy events are assigned independently of
    how they move, so the FLAT rate can still differ between splits. A model selected on
    a validation split with a different class prior than it trained on will produce a
    validation score that does not survive contact with test. The report has to say so.
    """
    snaps = make_snapshots({f"ev-{i}": [f"m{i}"] for i in range(30)}, hours=4)
    frame = A.assemble(snaps, make_labels(snaps))
    # Force one split entirely FLAT and another entirely UP.
    order = sorted(frame[D.SPLIT].dropna().unique())
    assert len(order) >= 2
    frame.loc[frame[D.SPLIT] == order[0], L.LABEL_CLASS] = "FLAT"
    frame.loc[frame[D.SPLIT] == order[1], L.LABEL_CLASS] = "UP"
    report = A.counts(frame)
    assert any("FLAT rate differs" in w for w in report["warnings"]), report["warnings"]
    assert "flat_rate_per_split" in report
