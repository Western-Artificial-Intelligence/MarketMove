"""
Column names for the six-hour labels (MM-70).

Separate from schema.py on purpose, for now. schema.py is Kristina's and tracks Nick's
shared contract (MM-72); this file holds only the forward-looking columns MM-70 adds.
When Nick locks the contract these names should move into schema.py and this file should
disappear. Keeping them apart until then means MM-70 does not conflict with the open
MM-68/69 PR.

THE GRAIN
    One row per (market_id, T), the same grain as hourly_features. The label table holds
    the join keys plus forward-looking columns only, so it joins onto the snapshots
    rather than replacing them.

WHAT IS AND IS NOT A FEATURE
    Everything in FUTURE_DERIVED_COLUMNS is computed from trades after T. None of it may
    ever be used as a model input. That includes LABEL_ELIGIBLE and LABEL_EXCLUDED_REASON:
    whether a row got a usable label depends on trading that happened after the prediction
    moment, so they are row filters, not features. MM-71 drops this whole list from X.
"""

# --- join keys (defined in schema.py: MARKET_ID, T) ------------------------------------

# --- horizon ---------------------------------------------------------------------------
HORIZON_HOURS = 6
T_PLUS_H = "T_plus_6h"              # T + HORIZON_HOURS, UTC. Arithmetic on T, not future data.

# --- prices ----------------------------------------------------------------------------
P_AT_T = "p_at_t"                   # copy of hourly_features.price, carried so the delta is
                                    # checkable without the join. Prediction-time value.
P_AT_HORIZON = "p_at_t_plus_6h"     # YES price of the last trade at or before T+6h
HORIZON_TRADE_TS = "horizon_trade_ts"   # timestamp of that trade
HORIZON_GAP_S = "horizon_gap_s"     # seconds from that trade to the T+6h mark.
                                    # NOT the same as hourly_features.last_trade_age_s,
                                    # which is the age of the price at T.

# --- labels ----------------------------------------------------------------------------
DELTA_PP = "delta_pp"               # 100 * (p_at_t_plus_6h - p_at_t), percentage points
DELTA_LOGODDS = "delta_logodds"     # logit(p_at_t_plus_6h) - logit(p_at_t)
LABEL_CLASS = "label_class"         # UP / FLAT / DOWN under the declared dead band
SIGNIFICANT_MOVE = "significant_move"   # |delta_pp| >= significant_pp

UP, FLAT, DOWN = "UP", "FLAT", "DOWN"
LABEL_CLASSES = [UP, FLAT, DOWN]

# --- horizon activity (audit, never features) -------------------------------------------
TRADES_IN_HORIZON = "trades_in_horizon"         # real trades in (T, T+6h] on either token
VOLUME_USD_IN_HORIZON = "volume_usd_in_horizon"
RESOLVES_IN_HORIZON = "resolves_within_horizon"  # end_ts <= T + 6h

# --- eligibility -------------------------------------------------------------------------
LABEL_ELIGIBLE = "label_eligible"
LABEL_EXCLUDED_REASON = "label_excluded_reason"  # null when eligible

# Checked in this order, first match wins (same convention as schema.EXCLUDED_REASONS).
# no_price_at_t comes first on purpose: it is the Sprint 1 "80 token" bug. A row needs a
# price at BOTH ends to produce a delta, and the Sprint 1 staleness table only filtered
# the T+6h end, which is why it reported 2,394 where the funnel reported 2,314.
LBL_NO_PRICE_AT_T = "no_price_at_t"
LBL_RESOLVES_IN_HORIZON = "resolves_within_horizon"
LBL_NO_PRICE_AT_HORIZON = "no_price_at_horizon"
LBL_NO_TRADE_IN_HORIZON = "no_trade_in_horizon"
LBL_STALE_HORIZON = "stale_horizon_price"
LABEL_EXCLUDED_REASONS = [
    LBL_NO_PRICE_AT_T,
    LBL_RESOLVES_IN_HORIZON,
    LBL_NO_PRICE_AT_HORIZON,
    LBL_NO_TRADE_IN_HORIZON,
    LBL_STALE_HORIZON,
]

# --- column groups -----------------------------------------------------------------------
LABEL_COLUMNS = [DELTA_PP, DELTA_LOGODDS, LABEL_CLASS, SIGNIFICANT_MOVE]

AUDIT_COLUMNS = [P_AT_HORIZON, HORIZON_TRADE_TS, HORIZON_GAP_S,
                 TRADES_IN_HORIZON, VOLUME_USD_IN_HORIZON, RESOLVES_IN_HORIZON]

# Everything a model must never see. Eligibility is in here because it is decided by what
# happened after T.
FUTURE_DERIVED_COLUMNS = LABEL_COLUMNS + AUDIT_COLUMNS + [LABEL_ELIGIBLE, LABEL_EXCLUDED_REASON]

# Defaults. Provisional, set at the Nov 29 standup; Luke asked for the staleness cap to be
# tested rather than assumed.
DEFAULT_MAX_HORIZON_GAP_S = 60 * 60     # 60 minutes
# Was 30 minutes through Sprint 1 and the first MM-70 run. Luke asked for a looser
# cap to be tested; on the full Feb 6-13 week the assembled MM-71 dataset has 174,823
# usable rows at 60 minutes against 139,098 at 30, a gain of 26%, while the FLAT rate
# moves half a point and the median absolute move stays at 0.200 pp. Nick confirmed
# 60 for MM-72 on Dec 25. Coverage is still reported at 15 / 30 / 60 every run, so
# the 30-minute number stays available as a sensitivity check without a rerun.
DEFAULT_DEAD_BAND_PP = 1.0              # +/-1 pp -> UP / FLAT / DOWN
DEFAULT_SIGNIFICANT_PP = 5.0            # |move| >= 5 pp -> significant_move
COVERAGE_THRESHOLDS_S = (15 * 60, 30 * 60, 60 * 60)   # MM-70 acceptance: 15 / 30 / 60 min

# Prices are clipped to this before the log-odds transform, so a price of exactly 0 or 1
# (which happens once a market resolves) gives a finite number instead of an infinity.
LOGODDS_EPS = 1e-6
