"""
Tests for data/labels.py and data/exchange_rows.py  (run:  pytest data/test_labels.py)

Fake data shaped like Polymarket-v1 and PolyBench, built through the real pipeline, so
the labels are tested against the same snapshots the pipeline produces. Token IDs are
77-digit strings: any accidental conversion to a number breaks the tests.

The markets are designed to hit one failure mode each:
    M1  dense trading throughout            -> usable labels
    M2  trading stops early                 -> stale_horizon_price, no_trade_in_horizon
    M3  first trade only at 05:30           -> no_price_at_t (the Sprint 1 "80 token" class)
    M4  closes inside the horizon           -> resolves_within_horizon
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import exchange_rows as X  # noqa: E402
import label_schema as L  # noqa: E402
import labels as LB  # noqa: E402
import pipeline as P  # noqa: E402
import schema as S  # noqa: E402

START = pd.Timestamp("2026-02-01T00:00:00Z")
END = pd.Timestamp("2026-02-01T18:00:00Z")      # grid runs 6h past the rows we assert on

M1_YES, M1_NO = "1" * 77, "2" * 77
M2_YES, M2_NO = "3" * 77, "4" * 77
M3_YES, M3_NO = "5" * 77, "6" * 77
M4_YES, M4_NO = "7" * 77, "8" * 77


def _secs(t) -> int:
    return int(pd.Timestamp(t).value // 10**9)


def _trades(token, times, prices, usdc=100.0, taker="0xtrader"):
    return pd.DataFrame({
        S.TRADE_TOKEN_ID: [token] * len(times),
        S.TRADE_TIMESTAMP: [_secs(t) for t in times],
        S.TRADE_PRICE: list(prices),
        S.TRADE_P_EVENT: list(prices),          # YES-side tokens: p_event == price
        S.TRADE_OUTCOME_SEQ: [1] * len(times),
        S.TRADE_USDC: [usdc] * len(times),
        S.TRADE_MAKER: [f"0xmaker{i}" for i in range(len(times))],
        S.TRADE_TAKER: [taker] * len(times),
    })


def _market(mid, eid, toks, end):
    return {S.META_MARKET_ID: mid, S.META_EVENT_ID: eid, S.META_QUESTION: f"Will {mid}?",
            S.META_TOKEN_IDS: json.dumps(toks), S.META_OUTCOMES: json.dumps(["Yes", "No"]),
            S.META_END_DATE: end, S.META_TAGS: json.dumps(["test"])}


def make_fake_data(extra_trades: pd.DataFrame | None = None):
    meta = pd.DataFrame([
        _market("M1", "E1", [M1_YES, M1_NO], "2026-03-01T00:00:00Z"),
        _market("M2", "E2", [M2_YES, M2_NO], "2026-03-01T00:00:00Z"),
        _market("M3", "E3", [M3_YES, M3_NO], "2026-03-01T00:00:00Z"),
        _market("M4", "E4", [M4_YES, M4_NO], "2026-02-01T09:00:00Z"),   # closes inside horizon
    ])

    # M1: a trade every 10 minutes from a day before the window to well past its end.
    m1_times = pd.date_range("2026-01-31T00:00:00Z", "2026-02-02T00:00:00Z", freq="10min")
    m1_prices = 0.5 + 0.2 * np.sin(np.arange(len(m1_times)) / 7.0)

    # M2: trades stop at 04:00 and never resume.
    m2_times = pd.date_range("2026-01-31T12:00:00Z", "2026-02-01T04:00:00Z", freq="30min")
    m2_prices = np.linspace(0.30, 0.44, len(m2_times))

    # M3: nothing at all until 05:30, so early rows have no price at T.
    m3_times = pd.date_range("2026-02-01T05:30:00Z", "2026-02-02T00:00:00Z", freq="20min")
    m3_prices = np.linspace(0.60, 0.72, len(m3_times))

    # M4: trades throughout; the market itself closes at 09:00.
    m4_times = pd.date_range("2026-01-31T12:00:00Z", "2026-02-02T00:00:00Z", freq="15min")
    m4_prices = np.full(len(m4_times), 0.80)

    parts = [_trades(M1_YES, m1_times, m1_prices), _trades(M2_YES, m2_times, m2_prices),
             _trades(M3_YES, m3_times, m3_prices), _trades(M4_YES, m4_times, m4_prices)]
    if extra_trades is not None:
        parts.append(extra_trades)
    return {S.FOLDER_STANDARD: pd.concat(parts, ignore_index=True)}, meta


def build(extra_trades=None, stale_after_hours=None, **label_kwargs):
    """Snapshots + labels from the fake data. Snapshot staleness off by default so the
    label rules are tested on their own, not filtered upstream."""
    trades_by_folder, meta = make_fake_data(extra_trades)
    markets, mt, _ = P.prepare_market_trades(trades_by_folder, meta)
    snap, _ = P.build_snapshots(mt, markets, START, END, stale_after_hours)
    snap = P.add_features(snap, mt)
    return snap, mt, LB.build_labels(snap, mt, **label_kwargs)


@pytest.fixture(scope="module")
def built():
    return build()


def row(frame, market_id, t):
    hit = frame[(frame[S.MARKET_ID] == market_id) & (frame[S.T] == pd.Timestamp(t))]
    assert len(hit) == 1, f"expected exactly one row for {market_id} at {t}, got {len(hit)}"
    return hit.iloc[0]


# ---------------------------------------------------------------------------
# The interface point: both ends of the delta come from the same function
# ---------------------------------------------------------------------------
def test_horizon_price_equals_the_snapshot_price_six_hours_later(built):
    """The strongest consistency check there is. If MM-70 priced T+6h differently from the
    way MM-68 prices T, the delta would be measuring the method instead of the market."""
    snap, _, labels = built
    at_t = snap.set_index([S.MARKET_ID, S.T])[S.PRICE]
    checked = 0
    for r in labels.itertuples():
        key = (getattr(r, S.MARKET_ID), getattr(r, L.T_PLUS_H))
        if key not in at_t.index:
            continue                       # horizon falls outside the snapshot grid
        later, here = at_t.loc[key], getattr(r, L.P_AT_HORIZON)
        assert (pd.isna(later) and pd.isna(here)) or later == pytest.approx(here)
        checked += 1
    assert checked > 50, "the fixture should overlap the grid on plenty of rows"


def test_pricing_is_not_reimplemented():
    """labels.py must not grow its own price function; it has to call pipeline.price_at."""
    source = (Path(__file__).parent / "labels.py").read_text()
    assert "from pipeline import" in source and "price_at" in source
    assert "def price_at" not in source


# ---------------------------------------------------------------------------
# No trade after T+6h may touch a label
# ---------------------------------------------------------------------------
def test_trades_after_the_horizon_do_not_change_labels(built):
    """Mutation test. Replay with wild trades added after T+6h; every row whose horizon is
    before the mutation must come out identical."""
    _, _, base = built
    cutoff = pd.Timestamp("2026-02-01T12:00:00Z")
    noise_times = pd.date_range("2026-02-01T12:00:01Z", "2026-02-02T00:00:00Z", freq="5min")
    noise = pd.concat([
        _trades(M1_YES, noise_times, np.full(len(noise_times), 0.01), usdc=99999.0),
        _trades(M2_YES, noise_times, np.full(len(noise_times), 0.99), usdc=99999.0),
    ], ignore_index=True)
    _, _, mutated = build(extra_trades=noise)

    cols = [L.P_AT_HORIZON, L.HORIZON_GAP_S, L.DELTA_PP, L.LABEL_CLASS,
            L.TRADES_IN_HORIZON, L.LABEL_ELIGIBLE, L.LABEL_EXCLUDED_REASON]
    unaffected = base[L.T_PLUS_H] <= cutoff
    assert unaffected.sum() > 20
    pd.testing.assert_frame_equal(base.loc[unaffected, cols].reset_index(drop=True),
                                  mutated.loc[unaffected.values, cols].reset_index(drop=True))


def test_a_trade_exactly_at_the_horizon_counts_and_one_at_T_does_not():
    """Boundary rule: the horizon window is (T, T+6h]. A trade exactly at T+6h is inside
    it, a trade exactly at T is not."""
    t = pd.Timestamp("2026-02-01T06:00:00Z")
    # M3's own trades start at 05:30, so at T=06:00 it has a price and few other trades.
    _, _, labels = build()
    r = row(labels, "M3", t)
    assert r[L.T_PLUS_H] == pd.Timestamp("2026-02-01T12:00:00Z")

    # Add one trade exactly on the horizon mark at a price nothing else is near.
    spike = _trades(M3_YES, [pd.Timestamp("2026-02-01T12:00:00Z")], [0.111])
    _, _, with_spike = build(extra_trades=spike)
    assert row(with_spike, "M3", t)[L.P_AT_HORIZON] == pytest.approx(0.111)
    assert row(with_spike, "M3", t)[L.HORIZON_GAP_S] == 0

    # A trade exactly at T belongs to the past, so it must not be counted in the horizon.
    before = row(labels, "M3", t)[L.TRADES_IN_HORIZON]
    at_t = _trades(M3_YES, [t], [0.222])
    _, _, with_at_t = build(extra_trades=at_t)
    assert row(with_at_t, "M3", t)[L.TRADES_IN_HORIZON] == before


# ---------------------------------------------------------------------------
# Exclusions
# ---------------------------------------------------------------------------
def test_stale_horizon_price_is_rejected(built):
    """M2 stops trading at 04:00. At T=00:00 the horizon is 06:00, so the last trade is
    two hours short of the mark."""
    _, _, labels = built
    r = row(labels, "M2", "2026-02-01T00:00:00Z")
    assert r[L.HORIZON_GAP_S] == 7200
    assert r[L.TRADES_IN_HORIZON] > 0                    # trades happened, just not near the mark
    assert r[L.LABEL_EXCLUDED_REASON] == L.LBL_STALE_HORIZON
    assert not r[L.LABEL_ELIGIBLE]
    assert pd.isna(r[L.DELTA_PP])


def test_no_trade_inside_the_horizon_is_rejected(built):
    """M2 at T=05:00: the last trade (04:00) is before T, so the price at T+6h is just the
    price at T carried forward. That move is a measurement of nothing."""
    _, _, labels = built
    r = row(labels, "M2", "2026-02-01T05:00:00Z")
    assert r[L.TRADES_IN_HORIZON] == 0
    assert r[L.LABEL_EXCLUDED_REASON] == L.LBL_NO_TRADE_IN_HORIZON


def test_market_resolving_inside_the_horizon_is_rejected(built):
    """M4 closes at 09:00, which is inside the horizon of T=04:00."""
    _, _, labels = built
    r = row(labels, "M4", "2026-02-01T04:00:00Z")
    assert bool(r[L.RESOLVES_IN_HORIZON])
    assert r[L.LABEL_EXCLUDED_REASON] == L.LBL_RESOLVES_IN_HORIZON
    assert not row(labels, "M4", "2026-02-01T02:00:00Z")[L.RESOLVES_IN_HORIZON]


def test_no_price_at_t_beats_every_other_reason(built):
    """The Sprint 1 2,314 vs 2,394 bug. M3's first trade is at 05:30, so at T=00:00 there
    is no starting price even though the horizon price at 06:00 is perfectly fresh."""
    _, _, labels = built
    r = row(labels, "M3", "2026-02-01T00:00:00Z")
    assert pd.isna(r[L.P_AT_T])
    assert pd.notna(r[L.P_AT_HORIZON])
    assert r[L.HORIZON_GAP_S] <= L.DEFAULT_MAX_HORIZON_GAP_S     # fresh at the horizon end
    assert r[L.LABEL_EXCLUDED_REASON] == L.LBL_NO_PRICE_AT_T     # still rejected
    assert pd.isna(r[L.DELTA_PP])


def test_the_reconciliation_counts_that_exact_class(built):
    _, _, labels = built
    report = LB.coverage_report(labels)
    gap_class = report["reconciliation"]["fresh_horizon_price_but_no_price_at_t"]
    assert gap_class["30min"] > 0
    # Those rows are counted in the gap class and excluded from usable rows.
    thirty = report["thresholds"]["30min"]
    assert thirty["excluded_counts"][L.LBL_NO_PRICE_AT_T] >= gap_class["30min"]
    assert thirty["usable_rows"] + sum(thirty["excluded_counts"].values()) == report["rows"]


def test_every_row_is_kept_with_a_reason(built):
    snap, _, labels = built
    assert len(labels) == len(snap)
    eligible = labels[L.LABEL_ELIGIBLE]
    assert labels.loc[eligible, L.LABEL_EXCLUDED_REASON].isna().all()
    assert labels.loc[~eligible, L.LABEL_EXCLUDED_REASON].notna().all()
    assert set(labels[L.LABEL_EXCLUDED_REASON].dropna()) <= set(L.LABEL_EXCLUDED_REASONS)


# ---------------------------------------------------------------------------
# The labels themselves
# ---------------------------------------------------------------------------
def test_delta_is_the_difference_between_the_two_ends(built):
    _, _, labels = built
    u = labels[labels[L.LABEL_ELIGIBLE]]
    assert len(u) > 20
    expected = 100 * (u[L.P_AT_HORIZON] - u[L.P_AT_T])
    assert np.allclose(u[L.DELTA_PP], expected)


def test_dead_band_is_exclusive_at_the_edge():
    delta = pd.Series([-1.01, -1.0, 0.0, 1.0, 1.01, np.nan])
    got = LB.classify(delta, 1.0)
    assert list(got[:5]) == [L.DOWN, L.FLAT, L.FLAT, L.FLAT, L.UP]
    assert pd.isna(got.iloc[5])


def test_significant_move_is_a_separate_flag(built):
    """+/-5 pp is a flag, not the primary cutoff: Sprint 1 measured 86% FLAT at that band."""
    _, _, labels = build(significant_pp=5.0, dead_band_pp=1.0)
    u = labels[labels[L.LABEL_ELIGIBLE]]
    expected = u[L.DELTA_PP].abs() >= 5.0
    assert (u[L.SIGNIFICANT_MOVE].astype(bool) == expected).all()
    assert labels.loc[~labels[L.LABEL_ELIGIBLE], L.SIGNIFICANT_MOVE].isna().all()


def test_logodds_stays_finite_at_a_resolved_price():
    """A resolved market sits at exactly 0 or 1, where the raw log-odds is infinite."""
    assert np.isfinite(LB._logit(pd.Series([0.0, 1.0]))).all()


def test_arbitrary_hourly_T_not_just_polybench_snapshot_times(built):
    """MM-70 acceptance: the builder works at any eligible hourly T, not only the fixed
    timestamps Sprint 1 used."""
    _, _, labels = built
    hours = sorted(labels[S.T].dt.hour.unique())
    assert hours == list(range(24))[:len(hours)] or len(hours) >= 18
    assert (labels[L.T_PLUS_H] - labels[S.T] == pd.Timedelta(hours=6)).all()


# ---------------------------------------------------------------------------
# Reporting and the join
# ---------------------------------------------------------------------------
def test_coverage_only_grows_as_the_cap_loosens(built):
    _, _, labels = built
    report = LB.coverage_report(labels)
    got = [report["thresholds"][k]["usable_rows"] for k in ("15min", "30min", "60min")]
    assert got == sorted(got)
    assert all(k in report["thresholds"] for k in ("15min", "30min", "60min"))


def test_coverage_never_counts_a_row_it_cannot_label(built):
    """The failure Sprint 1 actually hit: a coverage table filtered on one end only."""
    _, _, labels = built
    report = LB.coverage_report(labels)
    for cap_name, cap in (("15min", 900), ("30min", 1800), ("60min", 3600)):
        usable = report["thresholds"][cap_name]["usable_rows"]
        both_ends = (labels[L.P_AT_T].notna() & labels[L.P_AT_HORIZON].notna()
                     & (labels[L.HORIZON_GAP_S] <= cap))
        assert usable <= int(both_ends.sum())


def test_attach_labels_joins_one_to_one(built):
    snap, _, labels = built
    joined = LB.attach_labels(snap, labels)
    assert len(joined) == len(snap)
    assert all(c in joined.columns for c in L.FUTURE_DERIVED_COLUMNS)
    assert S.PRICE in joined.columns and L.P_AT_T not in joined.columns   # no duplicated price


def test_future_derived_columns_are_declared(built):
    """MM-71 drops this list from the features. Anything computed after T has to be in it."""
    _, _, labels = built
    prediction_time = {S.MARKET_ID, S.EVENT_ID, S.T, L.T_PLUS_H, L.P_AT_T}
    assert set(labels.columns) - prediction_time == set(L.FUTURE_DERIVED_COLUMNS)


def test_ids_survive_as_strings(built):
    _, _, labels = built
    assert labels[S.MARKET_ID].dtype == "string"
    assert labels[S.EVENT_ID].dtype == "string"


def test_summary_is_json_serialisable(built):
    _, _, labels = built
    json.dumps({"coverage": LB.coverage_report(labels),
                "sweep": LB.dead_band_sweep(labels)}, default=str)


# ---------------------------------------------------------------------------
# exchange_rows.py
# ---------------------------------------------------------------------------
def test_exchange_rows_flagged_by_taker_address():
    df = pd.DataFrame({S.TRADE_TAKER: [X.EXCHANGE_TAKERS[0], X.EXCHANGE_TAKERS[1],
                                       X.EXCHANGE_TAKERS[0].lower(), "0xsomebody", None]})
    assert list(X.flag_exchange_rows(df)) == [True, True, True, False, False]


def test_exchange_row_filter_removes_the_mirror_side():
    """One fill, recorded twice. After filtering, the trader's row is the one left."""
    fill = {S.TRADE_TOKEN_ID: "9" * 77, S.TRADE_TIMESTAMP: 1770000000,
            S.TRADE_PRICE: 0.4, S.TRADE_USDC: 50.0, S.TRADE_MAKER: "0xmaker"}
    df = pd.DataFrame([{**fill, S.TRADE_TAKER: "0xtrader"},
                       {**fill, S.TRADE_TAKER: X.EXCHANGE_TAKERS[0]}])
    kept = df[~X.flag_exchange_rows(df)]
    assert len(kept) == 1 and kept.iloc[0][S.TRADE_TAKER] == "0xtrader"


def _book(takers, makers):
    return pd.DataFrame({S.TRADE_TAKER: takers, S.TRADE_MAKER: makers})


def test_audit_finds_an_exchange_address_the_list_does_not_know():
    """The real safety net: the address list will go out of date, the audit will not.
    An exchange account takes fills constantly and never posts a resting order."""
    n = X.MIN_TAKER_ROWS
    df = _book(takers=["0xNewExchange"] * n + [f"0xtrader{i}" for i in range(n)],
               makers=[f"0xtrader{i}" for i in range(n)] + ["0xmarketmaker"] * n)
    found = X.find_exchange_candidates(df)
    assert list(found["address"]) == ["0xnewexchange"]
    assert not found["known"].iloc[0]
    with pytest.raises(AssertionError, match="EXCHANGE_TAKERS"):
        X.check_exchange_takers(df)
    assert len(X.check_exchange_takers(df, raise_on_unknown=False)["unknown"]) == 1


def test_audit_does_not_flag_a_busy_trader_who_also_makes():
    """A trader active enough to take many fills posts resting orders too."""
    n = X.MIN_TAKER_ROWS + 10
    df = _book(takers=["0xbusy"] * n + ["0xother"] * n,
               makers=["0xother"] * n + ["0xbusy"] * n)
    assert X.find_exchange_candidates(df).empty
    assert X.check_exchange_takers(df)["unknown"] == []


def test_audit_ignores_an_address_with_too_few_fills():
    """Taking twice and never making is not evidence of anything."""
    df = _book(takers=["0xquiet", "0xquiet"], makers=["0xa", "0xb"])
    assert X.find_exchange_candidates(df).empty


def test_audit_recognises_the_known_addresses(built):
    n = X.MIN_TAKER_ROWS
    df = _book(takers=[X.EXCHANGE_TAKERS[0]] * n, makers=[f"0xt{i}" for i in range(n)])
    found = X.find_exchange_candidates(df)
    assert len(found) == 1 and bool(found["known"].iloc[0])
    assert X.check_exchange_takers(df)["unknown"] == []     # known, so no alarm


def test_flagging_needs_the_taker_column():
    with pytest.raises(KeyError):
        X.flag_exchange_rows(pd.DataFrame({"price": [0.5]}))
    with pytest.raises(KeyError):
        X.find_exchange_candidates(pd.DataFrame({S.TRADE_TAKER: ["0xa"]}))


# ---------------------------------------------------------------------------
# The snapshot-only pricing path (build_labels with mt=None)
# ---------------------------------------------------------------------------
def test_snapshot_path_gives_the_same_labels_as_the_trade_path(built):
    """The claim horizon_from_snapshots makes, tested directly rather than argued.

    Reading the horizon price out of the row at T+6h must produce the same labels as
    pricing T+6h from the trades, because the row at T+6h is what price_at() wrote.
    Every row the hourly grid can reach is compared, nulls included. If this ever
    fails, the two paths have diverged and the cheap one must not be used.
    """
    snap, _, from_trades = built
    from_snaps = LB.build_labels(snap, None)

    assert list(from_trades.columns) == list(from_snaps.columns)
    reachable = from_snaps[L.P_AT_HORIZON].notna()
    assert reachable.sum() > 50, "the fixture should reach the grid on plenty of rows"

    for col in (L.P_AT_HORIZON, L.HORIZON_GAP_S, L.DELTA_PP, L.DELTA_LOGODDS):
        pd.testing.assert_series_equal(
            from_trades.loc[reachable, col].reset_index(drop=True),
            from_snaps.loc[reachable, col].reset_index(drop=True),
            check_dtype=False, rtol=1e-9,
            obj=f"{col} differs between the trade path and the snapshot path")

    # Exact dtype on purpose: a tz-naive horizon_trade_ts once got through here because
    # this column was not compared.
    pd.testing.assert_series_equal(
        from_trades.loc[reachable, L.HORIZON_TRADE_TS].reset_index(drop=True),
        from_snaps.loc[reachable, L.HORIZON_TRADE_TS].reset_index(drop=True))

    for col in (L.LABEL_CLASS, L.LABEL_ELIGIBLE, L.LABEL_EXCLUDED_REASON):
        a = from_trades.loc[reachable, col].reset_index(drop=True)
        b = from_snaps.loc[reachable, col].reset_index(drop=True)
        assert a.equals(b), f"{col} differs between the trade path and the snapshot path"


def test_horizon_gap_is_the_age_of_the_price_at_the_horizon_row(built):
    """horizon_gap_s is her last_trade_age_s read at the T+6h row.

    These are two names for one quantity: the seconds from the last trade to the mark.
    Hers is measured at that row's own T, which is our T+6h. Stated as a test because
    the two columns live in different files under different names and nothing else
    would catch them drifting.
    """
    snap, _, labels = built
    age = snap.set_index([S.MARKET_ID, S.T])[S.LAST_TRADE_AGE_S]
    checked = 0
    for r in labels.itertuples():
        key = (getattr(r, S.MARKET_ID), getattr(r, L.T_PLUS_H))
        if key not in age.index:
            continue
        theirs, mine = age.loc[key], getattr(r, L.HORIZON_GAP_S)
        assert (pd.isna(theirs) and pd.isna(mine)) or theirs == pytest.approx(mine)
        checked += 1
    assert checked > 50


def test_backward_six_hour_window_at_the_horizon_is_the_forward_horizon(built):
    """trades_6h at the T+6h row counts exactly the trades in (T, T+6h].

    Her windows exclude the start and include the end, so the 6 hours ending at T+6h
    is the horizon interval. That is what lets the snapshot path report horizon
    activity without touching a trade. It only holds while her window length matches
    the horizon, which is why horizon_from_snapshots keys off horizon_hours.
    """
    snap, _, labels = built
    counts = snap.set_index([S.MARKET_ID, S.T])["trades_6h"]
    checked = 0
    for r in labels.itertuples():
        key = (getattr(r, S.MARKET_ID), getattr(r, L.T_PLUS_H))
        if key not in counts.index:
            continue
        theirs, mine = counts.loc[key], getattr(r, L.TRADES_IN_HORIZON)
        assert (pd.isna(theirs) and pd.isna(mine)) or int(theirs) == int(mine)
        checked += 1
    assert checked > 50


def test_snapshot_path_leaves_unreachable_rows_unlabelled(built):
    """The last 6 hours of the window have no T+6h row, so they get no label.

    They must come back excluded rather than silently labelled from a nearby row.
    """
    snap, _, _ = built
    out = LB.build_labels(snap, None)
    last = out[S.T] > out[S.T].max() - pd.Timedelta(hours=L.HORIZON_HOURS)
    assert last.any()
    assert out.loc[last, L.P_AT_HORIZON].isna().all()
    assert not out.loc[last, L.LABEL_ELIGIBLE].fillna(False).any()
    assert out.loc[last, L.LABEL_EXCLUDED_REASON].notna().all()


def test_snapshot_path_does_not_shift_the_join_the_wrong_way(built):
    """A sign error on the 6 hour shift would read the price 6 hours BEFORE T.

    That version would still run, still look sane and be wrong everywhere, so the
    direction is pinned: the horizon price must match the later row, not the earlier.
    """
    snap, _, _ = built
    out = LB.build_labels(snap, None)
    at = snap.set_index([S.MARKET_ID, S.T])[S.PRICE]
    mismatched = 0
    for r in out.itertuples():
        earlier = (getattr(r, S.MARKET_ID),
                   getattr(r, S.T) - pd.Timedelta(hours=L.HORIZON_HOURS))
        here = getattr(r, L.P_AT_HORIZON)
        if earlier not in at.index or pd.isna(here) or pd.isna(at.loc[earlier]):
            continue
        if at.loc[earlier] != pytest.approx(here):
            mismatched += 1
    assert mismatched > 0, "horizon price is matching the row 6h BEFORE T; shift is inverted"


def test_default_staleness_cap_is_sixty_minutes():
    """Confirmed by Nick for MM-72 on Dec 25 and measured on the full week. Pinned so a
    change to the dataset size has to be deliberate."""
    assert L.DEFAULT_MAX_HORIZON_GAP_S == 60 * 60


def test_snapshot_path_rejects_a_duplicated_market_hour(built):
    """Two rows for one (market_id, T) means two candidate horizon prices. Fail, don't pick."""
    snap, _, _ = built
    with pytest.raises(pd.errors.MergeError):
        LB.build_labels(pd.concat([snap, snap.iloc[[-1]]], ignore_index=True), None)
