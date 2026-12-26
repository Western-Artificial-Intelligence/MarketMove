"""
Exchange-side record detection for Polymarket-v1 trades (Decision H).

WHY THIS EXISTS
    Every fill in the v1 OrderFilled files appears twice: once for the trader and once
    for the exchange's own side of the same fill, about 40% of all rows. Counting both
    double counts trade counts and volume. They are not duplicates in the dedup sense
    (maker and taker differ), so the dedup key in pipeline.clean_trades does not remove
    them. They have to be filtered by flag.

    pipeline.clean_trades already drops rows where `exchange_row` is True, but nothing
    computed that flag, so it only worked on files that already carried it. This module
    computes it.

THE RULE
    A row is an exchange row exactly when `taker` is one of two known addresses.
    Reverse-engineered from trades_for_MM-19.parquet (1,790,834 rows, Feb 6-13 2026),
    against the exchange_row flag Kristina had set by hand from the cleaned
    daily_aligned data. Verified on every row: 719,799 flagged, zero false positives,
    zero false negatives. Neither address ever appears as `maker`.

THE RISK, AND THE AUDIT THAT COVERS IT
    Those are the two addresses present in one week. A longer run may use others, and a
    missing address fails silently: counts and volume just come out too high.

    find_exchange_candidates() is the audit. An exchange address takes the other side of
    fills constantly and never places a resting order, so it appears as `taker` many
    times and as `maker` never. On the Feb 6-13 sample, of 2,574 addresses with at least
    50 taker rows, exactly two never appear as a maker, and they are exactly the two
    known exchange addresses. No false positives at that threshold and none missed.
    Run it on each new batch; if it returns an address not in EXCHANGE_TAKERS, add it.

WHAT WAS TRIED FIRST AND DROPPED
    The first version of this audit looked for fills that still had more than one row on
    (token, timestamp, price, size) after filtering, on the theory that a leftover pair
    means a missed exchange address. Measured on the real sample, that does not work:
      - the two known exchange addresses only produce such a pair for 29% of their rows,
        so it would miss most of a missed address;
      - 0.56% of fills trip it legitimately. One taker order sweeping several resting
        maker orders produces several rows that share token, second, price and size and
        differ only in the maker. Those are real distinct fills.
    Kept here because the shape of that failure is the reason the maker/taker test is the
    right one: the real signature is an address's role, not a coincidence in one second.

USE
    from exchange_rows import flag_exchange_rows, check_exchange_takers
    check_exchange_takers(df)                    # audit before trusting the list
    df["exchange_row"] = flag_exchange_rows(df)  # then filter, in pipeline.clean_trades
"""

from __future__ import annotations

import pandas as pd

import schema as S

# Addresses observed taking the exchange side of a fill. Compared lower-cased, because v1
# is not consistent about checksum casing.
EXCHANGE_TAKERS = (
    "0xC5d563A36AE78145C45a50134d48A1215220f80a",   # 369,674 rows in Feb 6-13
    "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E",   # 350,125 rows in Feb 6-13
)
_EXCHANGE_TAKERS_LOWER = frozenset(a.lower() for a in EXCHANGE_TAKERS)

# An address needs at least this many taker rows before "never a maker" means anything.
# Someone who traded twice and happened to take both times is not evidence of anything.
MIN_TAKER_ROWS = 50


def _lower(values: pd.Series) -> pd.Series:
    return values.astype("string").str.strip().str.lower()


def flag_exchange_rows(df: pd.DataFrame, taker_column: str = S.TRADE_TAKER) -> pd.Series:
    """True where the row is the exchange's own side of a fill.

    Plain bool Series aligned to df.index. A null taker is False: an unknown taker is not
    evidence of an exchange row.
    """
    if taker_column not in df.columns:
        raise KeyError(
            f"'{taker_column}' is not in the trades; the exchange-row rule is a taker-address "
            "rule and cannot be applied without it."
        )
    return _lower(df[taker_column]).isin(_EXCHANGE_TAKERS_LOWER).fillna(False).astype(bool)


def find_exchange_candidates(
    df: pd.DataFrame,
    min_taker_rows: int = MIN_TAKER_ROWS,
    taker_column: str = S.TRADE_TAKER,
    maker_column: str = S.TRADE_MAKER,
) -> pd.DataFrame:
    """Addresses that take many fills and never make one.

    That is what an exchange account looks like and what a trader does not: a trader who
    is active enough to take 50 fills will have posted a resting order at some point.

    Returns one row per candidate, most active first: address, taker_rows, known
    (whether it is already in EXCHANGE_TAKERS).
    """
    for col in (taker_column, maker_column):
        if col not in df.columns:
            raise KeyError(f"'{col}' is not in the trades; the audit needs both sides.")

    takers = _lower(df[taker_column]).value_counts()
    makers = set(_lower(df[maker_column]).dropna())
    active = takers[takers >= min_taker_rows]
    candidates = active[~active.index.isin(makers)]
    return pd.DataFrame({
        "address": candidates.index,
        "taker_rows": candidates.values.astype(int),
        "known": [a in _EXCHANGE_TAKERS_LOWER for a in candidates.index],
    }).sort_values("taker_rows", ascending=False).reset_index(drop=True)


def check_exchange_takers(
    df: pd.DataFrame,
    min_taker_rows: int = MIN_TAKER_ROWS,
    raise_on_unknown: bool = True,
) -> dict:
    """Audit a batch of trades for exchange addresses EXCHANGE_TAKERS does not know.

    Returns {"candidates", "unknown", "known_present", "rows_flagged", "pct_rows_flagged"}.
    Raises AssertionError when raise_on_unknown and a candidate is not in the known list,
    because silently under-filtering inflates every trade count and volume downstream.
    """
    candidates = find_exchange_candidates(df, min_taker_rows)
    unknown = candidates[~candidates["known"]]
    flagged = flag_exchange_rows(df)
    report = {
        "rows": int(len(df)),
        "rows_flagged": int(flagged.sum()),
        "pct_rows_flagged": round(float(flagged.mean()), 4) if len(df) else 0.0,
        "min_taker_rows": min_taker_rows,
        "candidates": candidates.to_dict("records"),
        "known_present": [r["address"] for r in candidates.to_dict("records") if r["known"]],
        "unknown": unknown.to_dict("records"),
    }
    if raise_on_unknown and len(unknown):
        raise AssertionError(
            f"{len(unknown)} address(es) take at least {min_taker_rows} fills and never make "
            "one, which is what an exchange account looks like, but they are not in "
            f"EXCHANGE_TAKERS: {list(unknown['address'])}. Leaving them unflagged inflates "
            "every trade count and volume figure. Add them to EXCHANGE_TAKERS, or pass "
            "raise_on_unknown=False once you have confirmed they are real traders."
        )
    return report
