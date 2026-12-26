"""
MarketMove hourly dataset pipeline  (Linear MM-68 + MM-69, epic MM-76)
Follows Nick's MarketMove Data Schema DRAFT v0.1 (MM-72).

WHAT IT DOES
    1. join      - match PolyBench markets (clob_token_ids: [0] = YES, [1] = NO) to
                   Polymarket-v1 trades on exact token ID. No fuzzy matching.
                   Trades on BOTH tokens are put on the YES axis with v1 p_event.
    2. snapshots - one row per market per hour T (YES side only). The price is the
                   p_event of the last trade on either token at or before T.      (MM-68)
    3. features  - market-state features at each T, built only from trades at or
                   before T.                                                       (MM-69)

INPUTS  (column names live in schema.py)
    --trades-standard   v1 daily_aligned        (Parquet file or folder, or a CSV file)
    --trades-multi      v1 daily_aligned_multi  (Parquet file or folder, or a CSV file)
    --metadata          PolyBench polymarket_analysis.db (markets + events tables),
                        or a CSV/Parquet export of the markets table

OUTPUTS  (written to --out)
    hourly_features.parquet   one row per (market_id, T), schema section 5
    summary.json              join funnel, excluded rows by reason, coverage, runtime

RUN
    pip install -r requirement.txt
    python data/pipeline.py --trades-standard v1/daily_aligned --trades-multi v1/daily_aligned_multi \
        --metadata polymarket_analysis.db \
        --start 2026-02-06T00:00:00Z --end 2026-02-13T00:00:00Z --out output/
    pytest data/test_pipeline.py
    Load trades from at least 1 day before --start: features look back up to 24h, and v1
    day files are split on UTC+8.

KEY CONVENTIONS (schema section 1)
    - IDs are always strings (token IDs are 73-78 digit numbers). Non-digit IDs such as
      "1.2e+76" are rejected, never repaired.
    - All timestamps are timezone-aware UTC. v1 block_timestamp is Unix seconds.
    - Prices 0-1. Price changes and volatility in percentage points (pp). Money in USD.
    - T is the top of each hour. A trade exactly at T counts as "at or before T".
    - Windows are (T - w, T]: they include T and exclude T - w.
    - Several trades in the same second: dollar-weighted average p_event.
    - Duplicate trades (no tx hash in v1) are removed on the key
      (token_id, timestamp, price, usdc_amount, maker, taker). Without maker/taker
      columns, identical rows are kept (they may be real) and counted.
    - Rows are marked, never silently dropped (schema section 7): eligible = False and
      excluded_reason = no_end_date | after_close | closes_within_6h | no_price | stale_price
      (first match wins). excluded_reason is null when eligible.
    - Split train/test by event_id (schema section 8).

LIMITATIONS
    - Schema is DRAFT v0.1; names may still change (only schema.py would change).
    - "Close" uses PolyBench's scheduled end_date (end_ts), not the actual resolution time.
    - Exchange-side records (Decision H): rows whose taker is one of EXCHANGE_TAKERS
      (from Munadir, MM-19) are removed before pricing and activity features. If the
      input also has an exchange_row column, it must agree with the taker rule or the
      pipeline stops with an error.
    - Not yet run on real data, so counts have not been compared with Sprint 1's 639,668.
    - No order-book features (historical order books are not available at arbitrary T).

SHARED WITH MM-70 (Decision G)
    from pipeline import prepare_market_trades, price_at
    markets, mt, _ = prepare_market_trades(trades_by_folder, meta)
    p6 = price_at(mt, rows["market_id"], rows["T"] + pd.Timedelta(hours=6))
    Same p_event conversion, same-second rule and "at or before" rule as the snapshots.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

import schema as S

SPRINT1_REFERENCE_COUNT = 639_668
WINDOWS_H = (1, 6, 24)          # trade-count / volume / history-flag windows
CHANGE_WINDOWS_H = (1, 6)       # price-change windows
VOL_WINDOWS_H = (6, 24)         # volatility lookbacks
CLOSE_BUFFER_H = 6              # closes_within_6h: end_ts <= T + 6h (inclusive)
STALE_AFTER_H = 1.0             # stale_price: no trade within this many hours of T (draft proposal)
_TS_UNIT = "ns"                 # one datetime resolution everywhere (merge_asof needs it)
KEY = S.MARKET_ID               # rows are per market

# Decision H / MM-19 (Munadir): a row is an exchange row if the taker is one of these.
# Before a full run, check data/exchange_rows.find_exchange_candidates() for new ones.
EXCHANGE_TAKERS = {
    "0xc5d563a36ae78145c45a50134d48a1215220f80a",
    "0x4bfb41d5b3570defd03c39a9a4d8de6bd8b8982e",
}


# ---------------------------------------------------------------------------
# Reading inputs
# ---------------------------------------------------------------------------
def _check_ids_not_numeric(df: pd.DataFrame, id_columns: list[str], where) -> None:
    for c in id_columns:
        if c in df.columns and pd.api.types.is_numeric_dtype(df[c]):
            raise TypeError(
                f"Column '{c}' in {where} is stored as a number; token IDs that large "
                "cannot survive as numbers. Re-export it as a string column."
            )


def read_table(path: str | Path, id_columns: list[str]) -> pd.DataFrame:
    """Read a CSV file, or a Parquet file or folder. ID columns stay strings."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, dtype={c: str for c in id_columns}, keep_default_na=False)
    df = pd.read_parquet(path)
    _check_ids_not_numeric(df, id_columns, path)
    return df


TRADE_COLUMNS = [S.TRADE_TOKEN_ID, S.TRADE_TIMESTAMP, S.TRADE_PRICE, S.TRADE_P_EVENT,
                 S.TRADE_OUTCOME_SEQ, S.TRADE_USDC, S.TRADE_MAKER, S.TRADE_TAKER,
                 S.TRADE_EXCHANGE_ROW]


def read_trades(path: str | Path, tokens: set[str] | None = None) -> pd.DataFrame:
    """Read v1 trades from a Parquet file or folder (or a CSV file), keeping memory low.

    Only the columns the pipeline uses are loaded, and when `tokens` is given only trades
    on those token IDs are kept (filtered while reading, before anything is in memory).
    A full v1 day has millions of trades, so this matters for full-week runs.
    """
    path = Path(path)
    if path.suffix.lower() == ".csv":
        df = read_table(path, [S.TRADE_TOKEN_ID])
        df = df[[c for c in TRADE_COLUMNS if c in df.columns]]
    else:
        import pyarrow.dataset as ds
        dataset = ds.dataset(path, format="parquet")
        names = set(dataset.schema.names)
        filt = ds.field(S.TRADE_TOKEN_ID).isin(sorted(tokens)) if tokens is not None else None
        df = dataset.to_table(columns=[c for c in TRADE_COLUMNS if c in names],
                              filter=filt).to_pandas()
        _check_ids_not_numeric(df, [S.TRADE_TOKEN_ID], path)
    if tokens is not None:
        df = df[df[S.TRADE_TOKEN_ID].astype("string").str.strip().isin(tokens)]
    return df.reset_index(drop=True)


def polybench_tokens(meta: pd.DataFrame) -> set[str]:
    """Every token ID listed in PolyBench clob_token_ids (used to filter v1 while reading)."""
    out = set()
    for x in meta[S.META_TOKEN_IDS]:
        out.update(t.strip() for t in (_parse_json_list(x) or []))
    return out


def read_polybench(path: str | Path) -> pd.DataFrame:
    """PolyBench markets (+ events.tags when reading the .db). IDs come back as strings."""
    path = Path(path)
    ids = [S.META_MARKET_ID, S.META_EVENT_ID, S.META_TOKEN_IDS]
    if path.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
        return read_table(path, ids)
    with sqlite3.connect(path) as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if S.PB_EVENTS_TABLE in tables:
            q = (f'SELECT m.*, e."{S.META_TAGS}" AS "{S.META_TAGS}" FROM "{S.PB_MARKETS_TABLE}" m '
                 f'LEFT JOIN "{S.PB_EVENTS_TABLE}" e ON e."{S.META_EVENTS_ID}" = m."{S.META_EVENT_ID}"')
        else:
            q = f'SELECT * FROM "{S.PB_MARKETS_TABLE}"'
        df = pd.read_sql_query(q, con)
    for c in ids:   # SQLite may hand back ints; str() of an int is exact
        if c in df.columns:
            df[c] = df[c].map(lambda v: v if v is None or isinstance(v, str) else str(v))
    return df


def normalize_id(values: pd.Series) -> pd.Series:
    """Strip whitespace and keep IDs as strings. Non-digit IDs become <NA> (rejected)."""
    s = values.astype("string").str.strip()
    return s.where(s.str.fullmatch(r"\d+").fillna(False))


def to_utc(values: pd.Series) -> pd.Series:
    """Unix seconds/ms or date strings -> tz-aware UTC. Unparseable values become NaT."""
    if pd.api.types.is_numeric_dtype(values):
        unit = "ms" if values.dropna().abs().max() > 1e11 else "s"
        out = pd.to_datetime(values, unit=unit, utc=True, errors="coerce")
    else:
        out = pd.to_datetime(values, utc=True, errors="coerce", format="mixed")
    return out.dt.as_unit(_TS_UNIT)


def parse_end_ts(values: pd.Series) -> pd.Series:
    """PolyBench end_date: mixed ISO variants. Strict ISO8601 parsing; nulls stay null.
    A value that is present but not ISO8601 raises instead of being silently dropped."""
    s = values.where(values.notna() & (values.astype(str).str.strip() != ""), None)
    return pd.to_datetime(s, utc=True, format="ISO8601").dt.as_unit(_TS_UNIT)


def _parse_json_list(x) -> list | None:
    if isinstance(x, (list, tuple, np.ndarray)):
        return [str(v) for v in x]
    try:
        out = json.loads(x)
        return [str(v) for v in out] if isinstance(out, list) else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# 1. Clean trades (schema section 3)
# ---------------------------------------------------------------------------
def _exchange_flag(raw: pd.DataFrame) -> pd.Series:
    """Derive the flag from taker. If the input also carries exchange_row, they must agree."""
    if S.TRADE_TAKER in raw.columns:
        taker = raw[S.TRADE_TAKER].astype("string").str.strip().str.lower()
        derived = taker.isin(EXCHANGE_TAKERS).fillna(False).astype(bool)
        if S.TRADE_EXCHANGE_ROW in raw.columns:
            given = raw[S.TRADE_EXCHANGE_ROW].astype("boolean").fillna(False).astype(bool)
            if not given.equals(derived):
                raise AssertionError(
                    f"exchange_row disagrees with the taker rule on "
                    f"{int((given != derived).sum())} rows. Either the file's flag is stale "
                    f"or EXCHANGE_TAKERS is missing an address; run "
                    f"exchange_rows.find_exchange_candidates().")
        return derived
    if S.TRADE_EXCHANGE_ROW in raw.columns:
        return raw[S.TRADE_EXCHANGE_ROW].astype("boolean").fillna(False).astype(bool)
    return pd.Series(False, index=raw.index)


def clean_trades(raw_by_folder: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, dict]:
    """Combine the v1 folders; return clean trades and a report.

    Output columns: token_id, ts, price, p_event, outcome_seq (NaN if the v1 column is
    absent), usdc, maker, taker, folder
    """
    parts, report = [], {}
    for folder, raw in raw_by_folder.items():
        report[f"trades_in_{folder}"] = len(raw)
        get = lambda c: raw[c] if c in raw.columns else pd.Series(pd.NA, index=raw.index)
        parts.append(pd.DataFrame({
            "token_id": normalize_id(raw[S.TRADE_TOKEN_ID]),
            "ts": to_utc(raw[S.TRADE_TIMESTAMP]),
            "price": pd.to_numeric(raw[S.TRADE_PRICE], errors="coerce"),
            "p_event": pd.to_numeric(get(S.TRADE_P_EVENT), errors="coerce"),
            "outcome_seq": pd.to_numeric(get(S.TRADE_OUTCOME_SEQ), errors="coerce"),
            "usdc": pd.to_numeric(raw[S.TRADE_USDC], errors="coerce"),
            "maker": get(S.TRADE_MAKER).astype("string"),
            "taker": get(S.TRADE_TAKER).astype("string"),
            "exchange_row": _exchange_flag(raw),
            "folder": folder,
        }))
    df = pd.concat(parts, ignore_index=True)
    report["trades_in"] = len(df)

    # Decision H: exchange-side records are removed before anything else (prices and activity),
    # only when the input carries the exchange_row flag. This is separate from dedup below.
    report["exchange_rows_removed"] = int(df["exchange_row"].sum())
    df = df[~df["exchange_row"]].drop(columns="exchange_row")
    checks = {
        "bad_token_id": df["token_id"].isna(),
        "bad_timestamp": df["ts"].isna(),
        "price_outside_0_1": ~df["price"].between(0, 1),
        "p_event_outside_0_1": df["p_event"].notna() & ~df["p_event"].between(0, 1),
        "usdc_not_positive": ~(df["usdc"] > 0),
    }
    bad = pd.Series(False, index=df.index)
    for reason, mask in checks.items():
        report[f"rejected_{reason}"] = int((mask & ~bad).sum())   # first failing reason only
        bad |= mask
    df = df[~bad]

    has_maker_taker = df["maker"].notna().any() and df["taker"].notna().any()
    key = ["token_id", "ts", "price", "usdc", "maker", "taker"]
    if has_maker_taker:
        before = len(df)
        df = df.drop_duplicates(key)
        report["duplicates_removed"] = before - len(df)
    else:
        report["duplicates_removed"] = 0
        report["identical_rows_kept_no_maker_taker"] = int(df.duplicated().sum())
    df = df.sort_values(["token_id", "ts", "price", "usdc", "maker", "taker", "folder"],
                        kind="mergesort", na_position="last").reset_index(drop=True)
    report["trades_clean"] = len(df)
    return df, report


# ---------------------------------------------------------------------------
# 2. Markets + join (schema section 4)
# ---------------------------------------------------------------------------
def build_markets(meta: pd.DataFrame, trades: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Return (markets, market_trades, funnel).

    markets: market_id, event_id, token_yes, token_no, question, category, end_ts, source_folder
    market_trades: market_id, ts, p (YES-axis price), usdc, folder - trades on BOTH tokens
    """
    funnel = {"markets_in": len(meta)}
    recs, no_tokens, bad = [], 0, 0
    for rec in meta.to_dict("records"):
        toks = _parse_json_list(rec.get(S.META_TOKEN_IDS))
        if toks is not None and len(toks) == 0:
            no_tokens += 1
            continue
        if not toks or len(toks) != 2:
            bad += 1
            continue
        tags = _parse_json_list(rec.get(S.META_TAGS)) if S.META_TAGS in rec else None
        tags = tags or None                      # schema: real nulls, never [] placeholders
        recs.append({
            S.MARKET_ID: rec.get(S.META_MARKET_ID), S.EVENT_ID: rec.get(S.META_EVENT_ID),
            S.TOKEN_YES: toks[0], S.TOKEN_NO: toks[1], S.QUESTION: rec.get(S.META_QUESTION),
            S.CATEGORY: tags, S.END_TS: rec.get(S.META_END_DATE),
        })
    funnel["markets_excluded_no_tokens"] = no_tokens
    funnel["markets_rejected_not_two_tokens"] = bad
    m = pd.DataFrame(recs, columns=[S.MARKET_ID, S.EVENT_ID, S.TOKEN_YES, S.TOKEN_NO,
                                    S.QUESTION, S.CATEGORY, S.END_TS])
    for c in (S.TOKEN_YES, S.TOKEN_NO):
        m[c] = normalize_id(m[c])
    bad_id = m[S.TOKEN_YES].isna() | m[S.TOKEN_NO].isna()
    funnel["markets_rejected_bad_token_id"] = int(bad_id.sum())
    m = m[~bad_id]
    all_toks = pd.concat([m[S.TOKEN_YES], m[S.TOKEN_NO]])
    shared = set(all_toks[all_toks.duplicated(keep=False)])
    amb = m[S.TOKEN_YES].isin(shared) | m[S.TOKEN_NO].isin(shared)
    funnel["markets_rejected_token_in_multiple_markets"] = int(amb.sum())
    m = m[~amb].copy()
    for c in (S.MARKET_ID, S.EVENT_ID):
        m[c] = m[c].astype("string")
    m[S.END_TS] = parse_end_ts(m[S.END_TS])
    funnel["markets_valid"] = len(m)
    funnel["markets_no_end_date"] = int(m[S.END_TS].isna().sum())

    # put every trade on the YES axis and attach it to its market
    side = pd.concat([
        pd.DataFrame({"token_id": m[S.TOKEN_YES], KEY: m[S.MARKET_ID], "is_yes": True}),
        pd.DataFrame({"token_id": m[S.TOKEN_NO], KEY: m[S.MARKET_ID], "is_yes": False}),
    ])
    t = trades.merge(side, on="token_id", how="inner")
    fallback = t["price"].where(t["is_yes"], 1 - t["price"])      # only if p_event is missing
    t["p"] = t["p_event"].fillna(fallback)
    funnel["trades_matched"] = len(t)
    funnel["trades_matched_no_side"] = int((~t["is_yes"]).sum())
    # Decision A check: YES token trades should have outcome_seq 1, NO token trades 2
    expected = t["is_yes"].map({True: 1, False: 2})
    funnel["trades_outcome_seq_mismatch"] = int((t["outcome_seq"].notna()
                                                 & (t["outcome_seq"] != expected)).sum())
    funnel["trade_tokens_without_market"] = int(trades["token_id"].nunique() - t["token_id"].nunique())
    mt = t[[KEY, "ts", "p", "usdc", "folder"]].sort_values(
        [KEY, "ts", "p", "usdc", "folder"], kind="mergesort").reset_index(drop=True)

    folders = mt.groupby(KEY)["folder"].agg(lambda f: f.iloc[0] if f.nunique() == 1 else "both")
    m[S.SOURCE_FOLDER] = m[S.MARKET_ID].map(folders)
    funnel["markets_without_trades"] = int(m[S.SOURCE_FOLDER].isna().sum())
    m = m.dropna(subset=[S.SOURCE_FOLDER])
    funnel["markets_matched"] = len(m)
    for f in (S.FOLDER_STANDARD, S.FOLDER_MULTI, "both"):
        funnel[f"markets_matched_{f}"] = int((m[S.SOURCE_FOLDER] == f).sum())
    return m.sort_values(S.MARKET_ID).reset_index(drop=True), mt, funnel


# ---------------------------------------------------------------------------
# 3. Hourly snapshots (MM-68, schema sections 5 and 7)
# ---------------------------------------------------------------------------
def _price_per_second(mt: pd.DataFrame) -> pd.DataFrame:
    """One YES price per (market, second): dollar-weighted average p_event."""
    g = mt.assign(pu=mt["p"] * mt["usdc"]).groupby([KEY, "ts"], sort=True)
    out = g.agg(pu=("pu", "sum"), usdc=("usdc", "sum")).reset_index()
    out["price"] = out["pu"] / out["usdc"]
    return out[[KEY, "ts", "price"]]


def _asof(left: pd.DataFrame, left_time: str, right: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """For each left row, the latest right row with ts <= left_time for the same market."""
    l = left[[KEY, left_time]].copy()
    l["_row"] = np.arange(len(l))
    l = l.sort_values(left_time, kind="mergesort")
    r = right[[KEY, "ts", *cols]].sort_values("ts", kind="mergesort")
    out = pd.merge_asof(l, r, left_on=left_time, right_on="ts", by=KEY,
                        direction="backward", allow_exact_matches=True)
    return out.sort_values("_row")[["ts", *cols]].reset_index(drop=True)


def price_at(mt: pd.DataFrame, market_ids, times) -> pd.DataFrame:
    """SHARED PRICE FUNCTION (Decision G) - use this for both T and T+6h.

    For each (market_id, time) pair, return the YES-side price of the last trade on either
    token at or before that time, using exactly the same rules as the hourly snapshots:
    p_event for YES-axis prices, dollar-weighted average for same-second trades, and a trade
    exactly at the time counts.

    mt:         market trades from prepare_market_trades() (or build_markets())
    market_ids: sequence of market_id strings
    times:      sequence of tz-aware UTC timestamps, same length
    Returns a DataFrame (same order as the inputs) with columns:
        price, last_trade_ts, last_trade_age_s
    Rows with no trade at or before the time get null price.
    """
    q = pd.DataFrame({KEY: pd.Series(list(market_ids), dtype="string"),
                      "_t": pd.Series(pd.to_datetime(list(times), utc=True)).dt.as_unit(_TS_UNIT)})
    hit = _asof(q, "_t", _price_per_second(mt), ["price"])
    return pd.DataFrame({
        S.PRICE: hit["price"].values,
        S.LAST_TRADE_TS: hit["ts"],
        S.LAST_TRADE_AGE_S: (q["_t"] - hit["ts"]).dt.total_seconds().values,
    })


def prepare_market_trades(trades_by_folder: dict[str, pd.DataFrame], meta: pd.DataFrame):
    """Clean v1 trades and put them on the YES axis per market.

    Returns (markets, market_trades, report). Pass market_trades to price_at().
    """
    trades, trade_report = clean_trades(trades_by_folder)
    markets, mt, funnel = build_markets(meta, trades)
    return markets, mt, {"trades": trade_report, "join_funnel": funnel}


def _utc(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def build_snapshots(mt: pd.DataFrame, markets: pd.DataFrame, start, end,
                    stale_after_hours: float | None = STALE_AFTER_H) -> tuple[pd.DataFrame, dict]:
    """One row per (market, hourly T). Nothing is dropped; ineligible rows are marked."""
    start, end = _utc(start), _utc(end)
    grid = pd.date_range(start.ceil("h"), end.floor("h"), freq="h").as_unit(_TS_UNIT)
    snap = markets.merge(pd.DataFrame({S.T: grid}), how="cross")
    snap = snap.sort_values([S.MARKET_ID, S.T]).reset_index(drop=True)
    report = {"hours_in_window": len(grid), "rows": len(snap)}

    last = price_at(mt, snap[S.MARKET_ID], snap[S.T]).set_axis(snap.index)
    snap[S.LAST_TRADE_TS] = last[S.LAST_TRADE_TS]   # keep as Series so the UTC timezone survives
    snap[S.PRICE] = last[S.PRICE]
    snap[S.LAST_TRADE_AGE_S] = last[S.LAST_TRADE_AGE_S]

    reason = pd.Series(pd.NA, index=snap.index, dtype="string")
    rules = [
        (S.EXCL_NO_END_DATE, snap[S.END_TS].isna()),
        (S.EXCL_AFTER_CLOSE, snap[S.T] > snap[S.END_TS]),
        (S.EXCL_CLOSES_6H, (snap[S.END_TS] - snap[S.T]) <= pd.Timedelta(hours=CLOSE_BUFFER_H)),
        (S.EXCL_NO_PRICE, snap[S.LAST_TRADE_TS].isna()),
    ]
    if stale_after_hours is not None:
        rules.append((S.EXCL_STALE, snap[S.LAST_TRADE_AGE_S] > stale_after_hours * 3600))
    for name, mask in rules:
        reason = reason.mask(reason.isna() & mask.fillna(False), name)
    snap[S.EXCLUDED_REASON] = reason
    snap[S.ELIGIBLE] = reason.isna()

    cols = [S.MARKET_ID, S.EVENT_ID, S.TOKEN_YES, S.TOKEN_NO, S.T, S.QUESTION, S.CATEGORY,
            S.SOURCE_FOLDER, S.PRICE, S.LAST_TRADE_TS, S.LAST_TRADE_AGE_S, S.END_TS,
            S.ELIGIBLE, S.EXCLUDED_REASON]
    snap = snap[cols]
    for c in S.ID_COLUMNS:
        snap[c] = snap[c].astype("string")

    report["eligible_rows"] = int(snap[S.ELIGIBLE].sum())
    report["excluded_counts"] = {r: int((snap[S.EXCLUDED_REASON] == r).sum()) for r in S.EXCLUDED_REASONS}
    report["rows_by_folder"] = snap[S.SOURCE_FOLDER].value_counts().sort_index().to_dict()
    report["eligible_by_folder"] = (snap.loc[snap[S.ELIGIBLE], S.SOURCE_FOLDER]
                                    .value_counts().sort_index().to_dict())
    report["markets_with_rows"] = int(snap[S.MARKET_ID].nunique())
    report["events_with_rows"] = int(snap[S.EVENT_ID].nunique())
    return snap, report


# ---------------------------------------------------------------------------
# 4. Market-state features (MM-69, schema section 5)
# ---------------------------------------------------------------------------
def add_features(snap: pd.DataFrame, mt: pd.DataFrame) -> pd.DataFrame:
    """Add features at each T. Every value uses only trades with ts <= T (both tokens).

    price_dist_from_half      |price - 0.5|  (MM-69 asks for this; not yet in the draft)
    chg_{w}h_pp               100 * (price(T) - price(T - w))   NaN if no trade at or before T - w
    volatility_{L}h           sample std (pp) of the L hourly price changes over (T - L, T];
                              NaN unless a price exists at every hour T - L ... T
    trades_{w}h               number of trades on either token with ts in (T - w, T]
    volume_usd_{w}h           dollars traded on either token with ts in (T - w, T]
    hours_to_end              (end_ts - T) in hours
    insufficient_history_{w}h True if the market's first trade is after T - w
    """
    out = snap.copy()
    prices = _price_per_second(mt)

    cum = mt[[KEY, "ts", "usdc"]].copy()
    g = cum.groupby(KEY, sort=False)
    cum["cum_n"] = g.cumcount() + 1
    cum["cum_usd"] = g["usdc"].cumsum()
    cum = cum.drop_duplicates([KEY, "ts"], keep="last")      # value includes all trades at ts

    first_trade = mt.groupby(KEY)["ts"].min()
    out_first = out[KEY].map(first_trade)

    def price_hours_back(hours_back: int) -> pd.Series:
        keys = out[[KEY]].copy()
        keys["_t"] = out[S.T] - pd.Timedelta(hours=hours_back)
        return _asof(keys, "_t", prices, ["price"])["price"]

    def cum_at(times: pd.Series) -> pd.DataFrame:
        keys = out[[KEY]].copy()
        keys["_t"] = times
        return _asof(keys, "_t", cum, ["cum_n", "cum_usd"])[["cum_n", "cum_usd"]].fillna(0)

    out["price_dist_from_half"] = (out[S.PRICE] - 0.5).abs()

    max_back = max(max(VOL_WINDOWS_H), max(CHANGE_WINDOWS_H))
    p = {0: out[S.PRICE].reset_index(drop=True)}
    for k in range(1, max_back + 1):
        p[k] = price_hours_back(k)

    for w in CHANGE_WINDOWS_H:
        out[f"chg_{w}h_pp"] = (100 * (p[0] - p[w])).values

    for L in VOL_WINDOWS_H:
        diffs = 100 * np.column_stack([(p[k] - p[k + 1]).values for k in range(L)])
        vol = np.full(len(out), np.nan)
        complete = ~np.isnan(diffs).any(axis=1)
        if L > 1:
            vol[complete] = np.std(diffs[complete], axis=1, ddof=1)
        out[f"volatility_{L}h"] = vol

    now = cum_at(out[S.T])
    for w in WINDOWS_H:
        then = cum_at(out[S.T] - pd.Timedelta(hours=w))
        out[f"trades_{w}h"] = (now["cum_n"] - then["cum_n"]).astype("int64").values
        out[f"volume_usd_{w}h"] = (now["cum_usd"] - then["cum_usd"]).values

    out["hours_to_end"] = (out[S.END_TS] - out[S.T]).dt.total_seconds() / 3600
    for w in WINDOWS_H:
        out[f"insufficient_history_{w}h"] = (
            out_first.isna() | (out_first > out[S.T] - pd.Timedelta(hours=w))).values

    # end_ts is only needed to compute hours_to_end; it is not a hourly_features column.
    # Schema order: eligibility columns last.
    tail = [S.ELIGIBLE, S.EXCLUDED_REASON]
    return out[[c for c in out.columns if c not in tail + [S.END_TS]] + tail]


# ---------------------------------------------------------------------------
# 5. Run everything
# ---------------------------------------------------------------------------
def run(trades_by_folder: dict[str, pd.DataFrame], meta: pd.DataFrame, start, end,
        stale_after_hours: float | None = STALE_AFTER_H) -> tuple[pd.DataFrame, dict]:
    t0 = time.perf_counter()
    markets, mt, prep = prepare_market_trades(trades_by_folder, meta)
    trade_report, funnel = prep["trades"], prep["join_funnel"]
    snap, snap_report = build_snapshots(mt, markets, start, end, stale_after_hours)
    feats = add_features(snap, mt)
    summary = {
        "schema": "MarketMove Data Schema DRAFT v0.1",
        "window": {"start": str(start), "end": str(end)},
        "stale_after_hours": stale_after_hours,
        "trades": trade_report,
        "join_funnel": funnel,
        "rows": snap_report,
        "columns": list(feats.columns),
        "sprint1_reference_count": SPRINT1_REFERENCE_COUNT,
        "note": "Sprint 1 count was per token; this table is per market (YES only). "
                "Compare eligible_rows and rows only on the full Feb-2026 week of real data.",
        "runtime_s": round(time.perf_counter() - t0, 3),
    }
    return feats, summary


def write_outputs(feats: pd.DataFrame, summary: dict, out_dir) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    feats.to_parquet(out_dir / "hourly_features.parquet", index=False)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--trades-standard", help="v1 daily_aligned (file or folder)")
    p.add_argument("--trades-multi", help="v1 daily_aligned_multi (file or folder)")
    p.add_argument("--metadata", required=True, help="polymarket_analysis.db, or markets CSV/Parquet")
    p.add_argument("--start", required=True, help="UTC, e.g. 2026-02-06T00:00:00Z")
    p.add_argument("--end", required=True, help="UTC, inclusive")
    p.add_argument("--out", required=True)
    p.add_argument("--stale-after-hours", type=float, default=STALE_AFTER_H,
                   help="mark stale_price if no trade within this many hours of T "
                        "(default 1; 0 or less turns it off)")
    a = p.parse_args(argv)
    if not (a.trades_standard or a.trades_multi):
        p.error("give --trades-standard and/or --trades-multi (normally both)")
    meta = read_polybench(a.metadata)
    tokens = polybench_tokens(meta)          # only load trades for PolyBench markets
    trades = {}
    if a.trades_standard:
        trades[S.FOLDER_STANDARD] = read_trades(a.trades_standard, tokens)
    if a.trades_multi:
        trades[S.FOLDER_MULTI] = read_trades(a.trades_multi, tokens)
    stale = a.stale_after_hours if a.stale_after_hours and a.stale_after_hours > 0 else None
    feats, summary = run(trades, meta, a.start, a.end, stale)
    write_outputs(feats, summary, a.out)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
