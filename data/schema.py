"""
Schema for the MarketMove data pipeline (MM-68 / MM-69).

Every column name the pipeline reads or writes lives in this file.
Follows Nick's MarketMove Data Schema DRAFT v0.1 (MM-72, Nov 27, 2026).
When the schema is locked, only this file should need to change.
"""

# ---------------------------------------------------------------------------
# INPUT 1: Polymarket-v1 trades (Hugging Face TimeSeventeen/Polymarket-v1)
#   Read BOTH folders: daily_aligned/ (standard) and daily_aligned_multi/ (multi).
#   Day files are split on UTC+8, so always filter on the timestamp, not the file name.
# ---------------------------------------------------------------------------
TRADE_TOKEN_ID = "asset_id"         # token traded; 73-78 digit number -> MUST stay a string
TRADE_TIMESTAMP = "block_timestamp" # Unix seconds, UTC
TRADE_PRICE = "price"               # raw price of the traded token, 0..1
TRADE_P_EVENT = "p_event"           # YES-axis probability, 0..1 (used for all prices)
TRADE_OUTCOME_SEQ = "outcome_seq"   # 1 = YES, 2 = NO
TRADE_USDC = "usdc_amount"          # dollar notional
TRADE_MAKER = "maker"               # with taker, part of the dedup key (no tx hash in v1)
TRADE_TAKER = "taker"
TRADE_EXCHANGE_ROW = "exchange_row" # optional flag (Decision H); rows flagged True are removed.
                                    # Derivation still to come from Munadir (MM-19).

FOLDER_STANDARD = "standard"
FOLDER_MULTI = "multi"

# ---------------------------------------------------------------------------
# INPUT 2: PolyBench (polymarket_analysis.db, SQLite)
#   markets table joined to events table for tags.
# ---------------------------------------------------------------------------
PB_MARKETS_TABLE = "markets"
PB_EVENTS_TABLE = "events"
META_MARKET_ID = "id"               # markets.id
META_EVENT_ID = "event_id"          # markets.event_id
META_QUESTION = "question"          # markets.question
META_TOKEN_IDS = "clob_token_ids"   # JSON list; [0] = YES, [1] = NO
META_OUTCOMES = "outcomes"          # JSON list aligned with token ids
META_END_DATE = "end_date"          # markets.end_date (mixed ISO formats)
META_EVENTS_ID = "id"               # events.id
META_TAGS = "tags"                  # events.tags (JSON list) -> category

# ---------------------------------------------------------------------------
# OUTPUT: hourly_features (one row per market per hour, YES side only)
#   Row key: (market_id, T)
# ---------------------------------------------------------------------------
MARKET_ID = "market_id"
EVENT_ID = "event_id"
TOKEN_YES = "token_yes"
TOKEN_NO = "token_no"
T = "T"                             # top of the hour, UTC
QUESTION = "question"
CATEGORY = "category"               # list[string] from events.tags
SOURCE_FOLDER = "source_folder"     # "standard" | "multi"
PRICE = "price"                     # p_event of the last trade on either token at or before T
LAST_TRADE_TS = "last_trade_ts"
LAST_TRADE_AGE_S = "last_trade_age_s"
END_TS = "end_ts"
ELIGIBLE = "eligible"               # True if the row can be used for training
EXCLUDED_REASON = "excluded_reason" # null when eligible

ID_COLUMNS = [MARKET_ID, EVENT_ID, TOKEN_YES, TOKEN_NO]

# excluded_reason values, in the order they are checked (first match wins)
EXCL_NO_END_DATE = "no_end_date"
EXCL_AFTER_CLOSE = "after_close"
EXCL_CLOSES_6H = "closes_within_6h"
EXCL_NO_PRICE = "no_price"
EXCL_STALE = "stale_price"
EXCLUDED_REASONS = [EXCL_NO_END_DATE, EXCL_AFTER_CLOSE, EXCL_CLOSES_6H, EXCL_NO_PRICE, EXCL_STALE]
# Markets with empty clob_token_ids ("no_tokens") never get rows; they are counted in the summary.
