"""MarketMove data validators (MM-72).

Checks a DataFrame against the rules in docs/DATA_SCHEMA.md, Section 9.
Each check returns a list of error strings (empty list = passed).
Use `validate_hourly_features(df)` or `validate_labels(df)` to run them all.
"""
from __future__ import annotations

import pandas as pd

ID_COLS = ["market_id", "event_id", "token_yes", "token_no"]
TOKEN_COLS = ["token_yes", "token_no"]
# Label column names come from label_schema.py (MM-70) so the two can't drift apart.
# That file arrives with PR #4; until it is merged, use the same names directly.
try:
    import label_schema as L
    P_AT_T, P_AT_HORIZON, DELTA_PP = L.P_AT_T, L.P_AT_HORIZON, L.DELTA_PP
except ModuleNotFoundError:
    P_AT_T, P_AT_HORIZON, DELTA_PP = "p_at_t", "p_at_t_plus_6h", "delta_pp"

PRICE_COLS = ["price", P_AT_T, P_AT_HORIZON]
CHG_COLS = ["chg_1h_pp", "chg_6h_pp", DELTA_PP]
COUNT_COLS = ["trades_1h", "trades_6h", "trades_24h",
              "volume_usd_1h", "volume_usd_6h", "volume_usd_24h"]
PLACEHOLDERS = {"{}", "[]", ""}


def check_ids_are_text(df: pd.DataFrame) -> list[str]:
    """Rule 1: ID columns are strings; token IDs are digits only, length 60-80."""
    errors = []
    for col in [c for c in ID_COLS if c in df.columns]:
        non_str = df[col].dropna().map(lambda v: not isinstance(v, str))
        if non_str.any():
            errors.append(f"{col}: {int(non_str.sum())} value(s) are not text (IDs must be strings)")
    for col in [c for c in TOKEN_COLS if c in df.columns]:
        s = df[col].dropna().astype(str)
        bad = ~s.str.fullmatch(r"\d{60,80}")
        if bad.any():
            errors.append(f"{col}: {int(bad.sum())} token ID(s) are not 60-80 digits")
    return errors


def check_timestamps_utc(df: pd.DataFrame, ts_cols=("T", "last_trade_ts")) -> list[str]:
    """Rule 2: timestamps are timezone-aware UTC; T is exactly on the hour."""
    errors = []
    for col in [c for c in ts_cols if c in df.columns]:
        if not pd.api.types.is_datetime64_any_dtype(df[col]):
            errors.append(f"{col}: not a datetime column")
            continue
        tz = getattr(df[col].dt, "tz", None)
        if tz is None or str(tz) != "UTC":
            errors.append(f"{col}: must be timezone-aware UTC (found tz={tz})")
    if "T" in df.columns and pd.api.types.is_datetime64_any_dtype(df["T"]):
        off_hour = df["T"].dropna() != df["T"].dropna().dt.floor("h")
        if off_hour.any():
            errors.append(f"T: {int(off_hour.sum())} value(s) are not on the hour")
    return errors


def check_price_ranges(df: pd.DataFrame) -> list[str]:
    """Rule 3: prices in [0, 1]; pp changes in [-100, 100]."""
    errors = []
    for col in [c for c in PRICE_COLS if c in df.columns]:
        bad = df[col].dropna().pipe(lambda s: (s < 0) | (s > 1))
        if bad.any():
            errors.append(f"{col}: {int(bad.sum())} price(s) outside [0, 1]")
    for col in [c for c in CHG_COLS if c in df.columns]:
        bad = df[col].dropna().pipe(lambda s: (s < -100) | (s > 100))
        if bad.any():
            errors.append(f"{col}: {int(bad.sum())} change(s) outside [-100, 100] pp")
    return errors


def check_no_future_data(df: pd.DataFrame, future_cols=None) -> list[str]:
    """Rule 4: last_trade_ts <= T. Rule 5: no future-derived columns in features.

    `future_cols` should be label_schema.FUTURE_DERIVED_COLUMNS (MM-70), the
    authoritative list. Some future columns don't start with "label_"
    (e.g. p_at_t_plus_6h, horizon_gap_s), so the prefix alone isn't enough.
    """
    errors = []
    if {"last_trade_ts", "T"} <= set(df.columns):
        # Compare in UTC so a tz-naive column can't crash the run. Rule 2 reports the
        # missing timezone; this rule still checks for leakage.
        last_trade = pd.to_datetime(df["last_trade_ts"], utc=True, errors="coerce")
        t = pd.to_datetime(df["T"], utc=True, errors="coerce")
        future = (last_trade > t).fillna(False)
        if future.any():
            errors.append(f"last_trade_ts: {int(future.sum())} row(s) use a trade after T (leakage)")
    bad = {c for c in df.columns if c.startswith("label_")}
    if future_cols:
        bad |= set(future_cols) & set(df.columns)
    if bad:
        errors.append(f"features contain future-derived columns: {sorted(bad)}")
    return errors


def check_unique_key(df: pd.DataFrame, key=("market_id", "T")) -> list[str]:
    """Rule 6: row key (market_id, T) is unique (YES-only rows)."""
    key = [k for k in key if k in df.columns]
    if not key:
        return []
    dupes = df.duplicated(subset=key, keep=False)
    return [f"{int(dupes.sum())} row(s) share a duplicate key {tuple(key)}"] if dupes.any() else []


def check_counts_nonnegative(df: pd.DataFrame) -> list[str]:
    """Rule 7: counts and volumes are >= 0."""
    errors = []
    for col in [c for c in COUNT_COLS if c in df.columns]:
        bad = (df[col] < 0).fillna(False)
        if bad.any():
            errors.append(f"{col}: {int(bad.sum())} negative value(s)")
    return errors


def check_no_placeholders(df: pd.DataFrame) -> list[str]:
    """Rule 8: no placeholder 'missing' values like {}, [], or empty strings."""
    errors = []
    for col in df.select_dtypes(include=["object", "string"]).columns:
        bad = df[col].map(lambda v: isinstance(v, str) and v.strip() in PLACEHOLDERS)
        if bad.any():
            errors.append(f"{col}: {int(bad.sum())} placeholder value(s) like {{}} / [] / '' (use null)")
    return errors


def check_exclusions(df: pd.DataFrame) -> list[str]:
    """Rule 9: non-eligible rows have an excluded_reason; eligible rows don't."""
    if not {"eligible", "excluded_reason"} <= set(df.columns):
        return []
    errors = []
    missing = (~df["eligible"].astype(bool)) & df["excluded_reason"].isna()
    extra = df["eligible"].astype(bool) & df["excluded_reason"].notna()
    if missing.any():
        errors.append(f"{int(missing.sum())} excluded row(s) have no excluded_reason")
    if extra.any():
        errors.append(f"{int(extra.sum())} eligible row(s) have an excluded_reason")
    return errors


def check_event_split(df: pd.DataFrame, split_col="split") -> list[str]:
    """Rule 10: all markets of an event are in the same split."""
    if not {"event_id", split_col} <= set(df.columns):
        return []
    n_splits = df.groupby("event_id")[split_col].nunique()
    leaky = n_splits[n_splits > 1]
    return [f"{len(leaky)} event(s) appear in more than one split (leakage)"] if len(leaky) else []


FEATURE_CHECKS = [check_ids_are_text, check_timestamps_utc, check_price_ranges,
                  check_no_future_data, check_unique_key, check_counts_nonnegative,
                  check_no_placeholders, check_exclusions, check_event_split]


def validate_hourly_features(df: pd.DataFrame, future_cols=None) -> list[str]:
    """Run every feature-table check. Returns all errors (empty list = valid).

    Pass future_cols=label_schema.FUTURE_DERIVED_COLUMNS when it's available.
    """
    errors = []
    for check in FEATURE_CHECKS:
        errors += check(df, future_cols) if check is check_no_future_data else check(df)
    return errors


def validate_labels(df: pd.DataFrame) -> list[str]:
    """Run the checks that apply to the labels table."""
    errors = []
    errors += check_ids_are_text(df)
    errors += check_timestamps_utc(df, ts_cols=("T",))
    errors += check_price_ranges(df)
    errors += check_unique_key(df)
    errors += check_no_placeholders(df)
    return errors
