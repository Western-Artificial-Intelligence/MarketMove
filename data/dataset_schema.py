"""
Column vocabulary for the MM-71 assembled dataset.

WHY THIS FILE EXISTS
    MM-71's central acceptance criterion is that the feature columns contain no
    future-derived information. That is not something a comment can guarantee, so it is
    enforced structurally: every column of the assembled frame must be declared below in
    exactly one role, and assemble.partition_columns() raises on any column it cannot
    place. A column added upstream by MM-68/69 or MM-70 therefore cannot drift silently
    into the feature set; the build fails until somebody classifies it.

    Same convention as schema.py and label_schema.py: no column name appears as a string
    literal anywhere else.

THE ROLES
    IDENTIFIER   keys and lineage. Never fed to a model.
    DESCRIPTIVE  human-readable context (question text, category). Not fed to a model as
                 is, kept so a row can be read and so the Replay demo has something to
                 show. category is a modelling input later (Decision: categories stay a
                 column, one model across all of them) but it is a list, not a number, so
                 it is encoded downstream rather than here.
    FEATURE      known at or before T. This is the model input set for Sprint 3.
    LABEL        the prediction target. Derived from data after T by construction.
    AUDIT        future-derived bookkeeping. Kept so a label can be explained and
                 re-checked, and deliberately separated from FEATURE so it cannot be
                 handed to a model by accident.
    QUALITY      inclusion / exclusion / provenance metadata, known at or before T.
    SPLIT        train / validation / test assignment added by MM-71.

A NAMING TRAP WORTH KNOWING
    chg_6h_pp, volatility_6h, trades_6h and volume_usd_6h are BACKWARD looking: the six
    hours ending at T. The MM-70 horizon is the six hours AFTER T. Same number, opposite
    direction. They are features, not leaks. The forward quantities are all named
    *_horizon or *_t_plus_6h, which is what check_no_leakage() keys on.

FOLDING INTO MM-72
    This file and label_schema.py both exist because schema.py was owned by an open PR
    when they were written. Nick's MM-72 contract should absorb all three.
"""

from __future__ import annotations

import label_schema as L
import schema as S

# ---------------------------------------------------------------------------
# The observation key
# ---------------------------------------------------------------------------
# Kristina's grain: one row per market per hour, YES side. (market_id, T) identifies an
# observation and is what MM-70 joins on. OBSERVATION_ID is that pair as one string, so
# splits, manifests and bug reports can name a row without carrying two columns around.
OBSERVATION_KEY = [S.MARKET_ID, S.T]
OBSERVATION_ID = "observation_id"       # f"{market_id}@{T:%Y-%m-%dT%H:%M:%SZ}"

# ---------------------------------------------------------------------------
# Columns MM-71 adds
# ---------------------------------------------------------------------------
SPLIT = "split"                 # "train" | "validation" | "test"
SPLIT_GROUP = "split_group"     # the unit splits are assigned to; see assemble.split_group
DATASET_USABLE = "dataset_usable"   # eligible at T AND label_eligible. Sprint 3 filters on this.

TRAIN, VALIDATION, TEST = "train", "validation", "test"
SPLITS = [TRAIN, VALIDATION, TEST]

# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
IDENTIFIER_COLUMNS = [
    OBSERVATION_ID,
    S.MARKET_ID,
    S.EVENT_ID,
    S.TOKEN_YES,
    S.TOKEN_NO,
    S.T,
]

DESCRIPTIVE_COLUMNS = [
    S.QUESTION,
    S.CATEGORY,
    S.SOURCE_FOLDER,
]

# Everything here is computable from trades at or before T. Order is the order a reader
# should meet them in, not an importance ranking.
FEATURE_COLUMNS = [
    S.PRICE,                    # YES probability at T. Also model 1, the trivial baseline.
    "price_dist_from_half",     # |price - 0.5|; how decided the market already is
    S.LAST_TRADE_AGE_S,         # seconds from the last trade to T. Freshness, and a feature.
    "chg_1h_pp",                # backward: (T-1h, T]
    "chg_6h_pp",                # backward: (T-6h, T]. Not the MM-70 horizon. See module docstring.
    "volatility_6h",            # backward
    "volatility_24h",           # backward
    "trades_1h",
    "trades_6h",
    "trades_24h",
    "volume_usd_1h",
    "volume_usd_6h",
    "volume_usd_24h",
    "hours_to_end",             # from PolyBench's scheduled end_date, which is unreliable.
]

LABEL_COLUMNS = list(L.LABEL_COLUMNS)           # delta_pp, delta_logodds, label_class, significant_move

AUDIT_COLUMNS = [
    L.T_PLUS_H,                 # T + 6h. Arithmetic on T, but it belongs with the horizon block.
    *L.AUDIT_COLUMNS,           # p_at_t_plus_6h, horizon_trade_ts, horizon_gap_s,
                                # trades_in_horizon, volume_usd_in_horizon, resolves_within_horizon
]

QUALITY_COLUMNS = [
    S.ELIGIBLE,                 # Kristina's: usable snapshot at T
    S.EXCLUDED_REASON,
    L.LABEL_ELIGIBLE,           # mine: a six-hour label could be built
    L.LABEL_EXCLUDED_REASON,
    DATASET_USABLE,             # both of the above
    S.LAST_TRADE_TS,            # provenance for price at T
    S.END_TS,                   # scheduled close, when the input carries it
    "insufficient_history_1h",
    "insufficient_history_6h",
    "insufficient_history_24h",
]

SPLIT_COLUMNS = [SPLIT, SPLIT_GROUP]

ROLES = {
    "identifier": IDENTIFIER_COLUMNS,
    "descriptive": DESCRIPTIVE_COLUMNS,
    "feature": FEATURE_COLUMNS,
    "label": LABEL_COLUMNS,
    "audit": AUDIT_COLUMNS,
    "quality": QUALITY_COLUMNS,
    "split": SPLIT_COLUMNS,
}

# Roles a model must never see. check_no_leakage() enforces the first two against
# FEATURE_COLUMNS; the third is here because an identifier is a row name, not evidence.
ROLES_WITHHELD_FROM_FEATURES = ["label", "audit", "identifier"]

# Substrings that mark a column as reaching past T. A feature whose name contains one of
# these fails the leakage check. Chosen so the backward *_6h / *_24h features do not match.
FORWARD_LOOKING_MARKERS = ["t_plus", "horizon", "label", "delta", "significant_move"]

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
# Event-grouped, by hash of the group key rather than by shuffling. See assemble.py for
# why: a hash is stable as the dataset grows, a shuffle is not.
DEFAULT_SPLIT_FRACTIONS = {TRAIN: 0.70, VALIDATION: 0.15, TEST: 0.15}
DEFAULT_SPLIT_SALT = "marketmove-mm71-v1"

# Bumped by hand when the construction changes in a way that makes an old file
# incomparable. The per-run content hash in the manifest identifies the data itself.
SCHEMA_VERSION = "mm71-v0.1"
