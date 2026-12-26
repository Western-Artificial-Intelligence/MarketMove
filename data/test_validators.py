"""Unit tests for MM-72 validators.

Each test starts from one valid row, breaks it on purpose (a "fixture"),
and checks the right validator catches it. Run with:  pytest test_validators.py
"""
import pandas as pd
import pytest

import validators as v

TOKEN_YES = "5" * 77
TOKEN_NO = "7" * 77


def good_rows() -> pd.DataFrame:
    """Two valid YES-only feature rows that should pass every check."""
    T = pd.Timestamp("2026-02-10 14:00", tz="UTC")
    return pd.DataFrame({
        "market_id": ["1001", "1002"],
        "event_id": ["9001", "9002"],
        "token_yes": [TOKEN_YES, "1" + TOKEN_YES[1:]],
        "token_no": [TOKEN_NO, "1" + TOKEN_NO[1:]],
        "T": [T, T],
        "price": [0.42, 0.88],
        "last_trade_ts": [T - pd.Timedelta(minutes=20), T - pd.Timedelta(minutes=5)],
        "chg_1h_pp": [1.5, -0.5],
        "chg_6h_pp": [5.0, -2.0],
        "trades_1h": [3, 10], "trades_6h": [12, 40], "trades_24h": [30, 90],
        "volume_usd_1h": [50.0, 900.0], "volume_usd_6h": [300.0, 4000.0], "volume_usd_24h": [800.0, 9000.0],
        "eligible": [True, True],
        "excluded_reason": [None, None],
        "split": ["train", "test"],
    })


def test_valid_rows_pass():
    assert v.validate_hourly_features(good_rows()) == []


def test_token_id_stored_as_number_is_caught():
    df = good_rows().astype({"token_yes": "object"})
    df.loc[0, "token_yes"] = float(TOKEN_YES)  # what Excel / a cast does to it
    assert any("not text" in e for e in v.check_ids_are_text(df))


def test_short_token_id_is_caught():
    df = good_rows()
    df.loc[0, "token_yes"] = "12345"
    assert any("60-80 digits" in e for e in v.check_ids_are_text(df))


def test_naive_timestamp_is_caught():
    df = good_rows()
    df["T"] = df["T"].dt.tz_localize(None)
    assert any("UTC" in e for e in v.check_timestamps_utc(df))


def test_T_not_on_hour_is_caught():
    df = good_rows()
    df.loc[0, "T"] = df.loc[0, "T"] + pd.Timedelta(minutes=30)
    assert any("on the hour" in e for e in v.check_timestamps_utc(df))


def test_price_out_of_range_is_caught():
    df = good_rows()
    df.loc[0, "price"] = 1.3
    assert any("outside [0, 1]" in e for e in v.check_price_ranges(df))


def test_change_out_of_range_is_caught():
    df = good_rows()
    df.loc[0, "chg_6h_pp"] = 250.0
    assert any("[-100, 100]" in e for e in v.check_price_ranges(df))


def test_trade_after_T_is_caught():
    df = good_rows()
    df.loc[0, "last_trade_ts"] = df.loc[0, "T"] + pd.Timedelta(minutes=10)
    assert any("leakage" in e for e in v.check_no_future_data(df))


def test_label_column_in_features_is_caught():
    df = good_rows()
    df["label_chg_6h_pp"] = 3.0
    assert any("label" in e for e in v.check_no_future_data(df))


def test_duplicate_key_is_caught():
    df = pd.concat([good_rows(), good_rows().iloc[[0]]], ignore_index=True)
    assert v.check_unique_key(df) != []


def test_negative_volume_is_caught():
    df = good_rows()
    df.loc[0, "volume_usd_6h"] = -5.0
    assert v.check_counts_nonnegative(df) != []


def test_placeholder_missing_value_is_caught():
    df = good_rows()
    df["question"] = ["{}", "Will X happen?"]
    assert any("placeholder" in e for e in v.check_no_placeholders(df))


def test_excluded_row_without_reason_is_caught():
    df = good_rows()
    df.loc[0, "eligible"] = False
    assert any("no excluded_reason" in e for e in v.check_exclusions(df))


def test_event_in_two_splits_is_caught():
    df = good_rows()
    df.loc[1, "event_id"] = df.loc[0, "event_id"]  # same event, train and test
    assert any("more than one split" in e for e in v.check_event_split(df))


def test_future_column_without_label_prefix_is_caught():
    df = good_rows()
    df["p_at_t_plus_6h"] = 0.5  # future-derived, but no label_ prefix
    future_cols = ["p_at_t_plus_6h", "horizon_gap_s", "label_eligible"]
    assert any("p_at_t_plus_6h" in e for e in v.check_no_future_data(df, future_cols))


# --- Labels table (MM-70 columns) ---------------------------------------------
def good_labels() -> pd.DataFrame:
    """Two valid rows using the column names MM-70 really writes."""
    T = pd.Timestamp("2026-02-10 14:00", tz="UTC")
    return pd.DataFrame({
        "market_id": ["1001", "1002"],
        "T": [T, T],
        "p_at_t": [0.42, 0.88],
        "p_at_t_plus_6h": [0.47, 0.80],
        "delta_pp": [5.0, -8.0],
    })


def test_valid_labels_pass():
    assert v.validate_labels(good_labels()) == []


@pytest.mark.parametrize("col, bad_value", [
    ("p_at_t", -0.1), ("p_at_t_plus_6h", 4.2), ("delta_pp", 900.0),
])
def test_label_out_of_range_is_caught(col, bad_value):
    df = good_labels()
    df.loc[0, col] = bad_value
    assert any(e.startswith(f"{col}:") for e in v.validate_labels(df))


def test_label_names_match_label_schema():
    """Fails if MM-70 renames a column and the fallback names here go stale."""
    L = pytest.importorskip("label_schema")   # arrives with PR #4
    assert (L.P_AT_T, L.P_AT_HORIZON, L.DELTA_PP) == ("p_at_t", "p_at_t_plus_6h", "delta_pp")


# --- Mixed timezones ------------------------------------------------------------
@pytest.mark.parametrize("naive_col", ["last_trade_ts", "T"])
def test_one_naive_timestamp_is_reported_not_raised(naive_col):
    df = good_rows()
    df[naive_col] = df[naive_col].dt.tz_localize(None)
    df.loc[0, "price"] = 1.3                       # a second problem must still be reported
    errors = v.validate_hourly_features(df)
    assert any(e.startswith(f"{naive_col}:") and "UTC" in e for e in errors)
    assert any("outside [0, 1]" in e for e in errors)


def test_leakage_is_still_caught_when_one_column_is_naive():
    df = good_rows()
    df.loc[0, "last_trade_ts"] = df.loc[0, "T"] + pd.Timedelta(minutes=10)
    df["last_trade_ts"] = df["last_trade_ts"].dt.tz_localize(None)
    assert any("leakage" in e for e in v.check_no_future_data(df))
