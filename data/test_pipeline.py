"""
Tests for data/pipeline.py  (run:  pytest data/test_pipeline.py)

Fake data shaped like Polymarket-v1 (asset_id, block_timestamp, price, p_event,
usdc_amount, maker, taker; two folders) and PolyBench (markets + events tables).
Token IDs are 77-digit strings, so any accidental conversion to a number breaks the tests.
"""

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import pipeline as P  # noqa: E402
import schema as S  # noqa: E402


def tok(d: str) -> str:
    return d * 77


A_YES, A_NO = tok("1"), tok("2")      # market A: standard, closes Feb 1 18:00
B_YES, B_NO = tok("3"), tok("4")      # market B: multi, event 502
C_YES, C_NO = tok("5"), tok("6")      # market C: multi, same event 502, only NO side trades
D_YES, D_NO = tok("7"), tok("8")      # market D: standard, no end date
SHARED = tok("9")                      # token listed in two markets -> both rejected

START = "2026-02-01T00:00:00Z"
END = "2026-02-02T00:00:00Z"


def _secs(t: str) -> int:
    return int(pd.Timestamp(t).value // 10**9)


def _market(mid, eid, toks, end, q="?"):
    return {S.META_MARKET_ID: mid, S.META_EVENT_ID: eid, S.META_QUESTION: q,
            S.META_TOKEN_IDS: json.dumps(toks), S.META_OUTCOMES: json.dumps(["Yes", "No"][:len(toks)]),
            S.META_END_DATE: end}


def make_fake_data(seed: int = 0):
    rng = np.random.default_rng(seed)
    meta = pd.DataFrame([
        _market("1001", "501", [A_YES, A_NO], "2026-02-01T18:00:00Z", "Will A happen?"),
        _market("1002", "502", [B_YES, B_NO], "2026-03-01T00:00:00Z", "Will B happen?"),
        _market("1006", "502", [C_YES, C_NO], "2026-03-01T00:00:00.000Z", "Will C happen?"),
        _market("1007", "507", [D_YES, D_NO], None, "Will D happen?"),
        _market("1003", "503", [SHARED, tok("0")], "2026-03-01T00:00:00Z"),
        _market("1004", "504", [SHARED, "1" + "0" * 76], "2026-03-01T00:00:00Z"),
        {**_market("1005", "505", [], "2026-03-01T00:00:00Z"), S.META_TOKEN_IDS: "not json"},
        _market("1008", "508", [], "2026-03-01T00:00:00Z"),
    ])
    tags = {"501": ["politics"], "502": ["sports", "nba"]}           # event 507 has no tags
    meta[S.META_TAGS] = meta[S.META_EVENT_ID].map(lambda e: json.dumps(tags.get(e, [])))

    base = _secs("2026-01-31T12:00:00Z")
    pool = iter(rng.permutation(36 * 3600))          # unique seconds across the whole fixture
    n_taker = iter(range(10**6))

    def trade(token, s, price, usdc, yes, maker="m0", taker=None):
        return {S.TRADE_TOKEN_ID: token, S.TRADE_TIMESTAMP: int(s), S.TRADE_PRICE: price,
                S.TRADE_P_EVENT: price if yes else round(1 - price, 10),
                S.TRADE_OUTCOME_SEQ: 1 if yes else 2, S.TRADE_USDC: usdc,
                S.TRADE_MAKER: maker, S.TRADE_TAKER: taker or f"t{next(n_taker)}"}

    def random_trades(token, n, yes):
        secs = sorted(next(pool) for _ in range(n))
        return [trade(token, base + s, float(np.clip(0.5 + rng.normal(0, 0.1), 0.01, 0.99)),
                      float(rng.integers(1, 500)), yes) for s in secs]

    standard = random_trades(A_YES, 60, True) + random_trades(A_NO, 40, False) + random_trades(D_YES, 20, True)
    multi = random_trades(B_YES, 80, True) + random_trades(SHARED, 10, True)
    multi += [   # market C: only the NO token trades
        trade(C_NO, _secs("2026-02-01T13:30:00Z"), 0.30, 10.0, False),
        trade(C_NO, _secs("2026-02-01T14:00:00Z"), 0.35, 20.0, False),       # exactly on the hour
        trade(C_NO, _secs("2026-02-01T16:10:00Z"), 0.40, 40.0, False, "m1", "x1"),
        trade(C_NO, _secs("2026-02-01T16:10:00Z"), 0.50, 50.0, False, "m2", "x2"),
        trade(C_NO, _secs("2026-02-01T16:10:00Z"), 0.50, 50.0, False, "m2", "x3"),
        trade(C_NO, _secs("2026-02-01T16:10:00Z"), 0.50, 50.0, False, "m2", "x3"),  # true duplicate
    ]
    standard += [   # bad rows
        trade("1.2e+76", base, 0.5, 1.0, True),
        trade(A_YES, base, 1.5, 1.0, True),
        trade(A_YES, base, 0.5, 0.0, True),
        trade(tok("5")[:-1] + "0", base, 0.5, 1.0, True),                     # no market
    ]
    out = {}
    for folder, rows in ((S.FOLDER_STANDARD, standard), (S.FOLDER_MULTI, multi)):
        df = pd.DataFrame(rows)
        df[S.TRADE_TOKEN_ID] = df[S.TRADE_TOKEN_ID].astype("string")
        out[folder] = df
    return out, meta


@pytest.fixture(scope="module")
def fake():
    return make_fake_data()


@pytest.fixture(scope="module")
def result(fake):
    return P.run(*fake, START, END)


@pytest.fixture(scope="module")
def mt(fake):
    trades, meta = fake
    return P.build_markets(meta, P.clean_trades(trades)[0])[1]


def row(df, market, t):
    r = df[(df[S.MARKET_ID] == market) & (df[S.T] == pd.Timestamp(t))]
    assert len(r) == 1, f"expected one row for market {market} at {t}"
    return r.iloc[0]


# --- IDs, time, reading -----------------------------------------------------
def test_ids_stay_lossless_strings(result):
    f = result[0]
    for c in S.ID_COLUMNS:
        assert pd.api.types.is_string_dtype(f[c])
    assert set(f[S.TOKEN_YES]) == {A_YES, B_YES, C_YES, D_YES}
    assert set(f[S.TOKEN_NO]) == {A_NO, B_NO, C_NO, D_NO}


def test_T_is_utc_top_of_hour(result):
    f = result[0]
    assert str(f[S.T].dt.tz) == "UTC" and (f[S.T] == f[S.T].dt.floor("h")).all()
    assert str(f[S.LAST_TRADE_TS].dt.tz) == "UTC"


def test_csv_round_trip_keeps_ids(tmp_path, fake):
    path = tmp_path / "trades.csv"
    fake[0][S.FOLDER_STANDARD].to_csv(path, index=False)
    assert A_YES in set(P.read_table(path, [S.TRADE_TOKEN_ID])[S.TRADE_TOKEN_ID])


def test_numeric_id_column_in_parquet_is_refused(tmp_path):
    path = tmp_path / "bad.parquet"
    pd.DataFrame({S.TRADE_TOKEN_ID: [1.0, 2.0]}).to_parquet(path)
    with pytest.raises(TypeError):
        P.read_table(path, [S.TRADE_TOKEN_ID])


def _write_db(path, meta):
    events = pd.DataFrame({S.META_EVENTS_ID: meta[S.META_EVENT_ID], S.META_TAGS: meta[S.META_TAGS]})
    with sqlite3.connect(path) as con:
        meta.drop(columns=[S.META_TAGS]).to_sql(S.PB_MARKETS_TABLE, con, index=False)
        events.drop_duplicates(S.META_EVENTS_ID).to_sql(S.PB_EVENTS_TABLE, con, index=False)


def test_reads_parquet_folder_and_polybench_db(tmp_path, fake):
    trades, meta = fake
    d = tmp_path / "daily_aligned"
    d.mkdir()
    df = trades[S.FOLDER_STANDARD]
    df.iloc[:50].to_parquet(d / "2026_02_05.parquet", index=False)
    df.iloc[50:].to_parquet(d / "2026_02_06.parquet", index=False)
    assert len(P.read_table(d, [S.TRADE_TOKEN_ID])) == len(df)

    db = tmp_path / "polymarket_analysis.db"
    _write_db(db, meta)
    back = P.read_polybench(db)
    assert len(back) == len(meta)
    assert json.loads(back.set_index(S.META_MARKET_ID).loc["1002", S.META_TAGS]) == ["sports", "nba"]


def test_read_trades_keeps_only_needed_columns_and_polybench_tokens(tmp_path, fake):
    trades, meta = fake
    d = tmp_path / "daily_aligned_multi"
    d.mkdir()
    df = trades[S.FOLDER_MULTI].copy()
    df["category_refined"] = "extra column v1 has"          # v1 has ~25 columns we don't need
    df.iloc[:40].to_parquet(d / "2026_02_05.parquet", index=False)
    df.iloc[40:].to_parquet(d / "2026_02_06.parquet", index=False)

    tokens = P.polybench_tokens(meta)
    got = P.read_trades(d, tokens)
    assert "category_refined" not in got.columns
    assert set(got[S.TRADE_TOKEN_ID]) <= tokens
    assert len(got) == df[S.TRADE_TOKEN_ID].isin(tokens).sum()
    assert C_NO in set(got[S.TRADE_TOKEN_ID]) and all(len(t) == 77 for t in got[S.TRADE_TOKEN_ID])
    # same pipeline result as reading everything
    full, _ = P.run(trades, meta, START, END)
    filtered, _ = P.run({S.FOLDER_STANDARD: P.read_trades(_write(tmp_path, trades[S.FOLDER_STANDARD]), tokens),
                         S.FOLDER_MULTI: got}, meta, START, END)
    pd.testing.assert_frame_equal(full, filtered)


def _write(tmp_path, df):
    p = tmp_path / "std.parquet"
    df.to_parquet(p, index=False)
    return p


# --- Trades + join ----------------------------------------------------------
def test_bad_trades_rejected_and_true_duplicates_removed(result):
    t = result[1]["trades"]
    assert t["rejected_bad_token_id"] == 1
    assert t["rejected_price_outside_0_1"] == 1
    assert t["rejected_usdc_not_positive"] == 1
    assert t["duplicates_removed"] == 1           # same token/time/price/usdc/maker/taker


def test_join_funnel(result):
    f = result[1]["join_funnel"]
    assert f["markets_in"] == 8
    assert f["markets_excluded_no_tokens"] == 1
    assert f["markets_rejected_not_two_tokens"] == 1
    assert f["markets_rejected_token_in_multiple_markets"] == 2   # no guessing
    assert f["markets_valid"] == 4 and f["markets_matched"] == 4
    assert f["markets_matched_standard"] == 2 and f["markets_matched_multi"] == 2
    assert f["markets_no_end_date"] == 1
    assert f["trades_outcome_seq_mismatch"] == 0


def test_one_yes_row_per_market_per_hour(result):
    f = result[0]
    assert not f.duplicated([S.MARKET_ID, S.T]).any()
    assert len(f) == 4 * 25                                  # 4 markets x 25 hours
    assert set(f[S.MARKET_ID]) == {"1001", "1002", "1006", "1007"}


def test_metadata_category_and_folder(result):
    r = row(result[0], "1006", "2026-02-01T14:00:00Z")
    assert list(r[S.CATEGORY]) == ["sports", "nba"]
    assert row(result[0], "1007", "2026-02-01T10:00:00Z")[S.CATEGORY] is None   # [] -> null
    assert r[S.EVENT_ID] == "502" and r[S.SOURCE_FOLDER] == S.FOLDER_MULTI
    assert row(result[0], "1001", "2026-02-01T10:00:00Z")[S.SOURCE_FOLDER] == S.FOLDER_STANDARD


def test_outcome_seq_mismatch_is_counted(fake):
    trades, meta = fake
    bad = {f: df.copy() for f, df in trades.items()}
    s = bad[S.FOLDER_MULTI]
    s.loc[s[S.TRADE_TOKEN_ID] == C_NO, S.TRADE_OUTCOME_SEQ] = 1      # NO token labelled as YES
    _, summary = P.run(bad, meta, START, END)
    assert summary["join_funnel"]["trades_outcome_seq_mismatch"] == 5   # 6 C trades, 1 duplicate removed


# --- Prices -----------------------------------------------------------------
def test_no_side_trades_give_yes_price(result):
    r = row(result[0], "1006", "2026-02-01T14:00:00Z")     # NO traded at 0.35 exactly at T
    assert r[S.PRICE] == pytest.approx(0.65) and r[S.LAST_TRADE_AGE_S] == 0


def test_same_second_trades_dollar_weighted(result):
    # p_event 0.60 x $40, 0.50 x $50, 0.50 x $50 (duplicate removed)
    r = row(result[0], "1006", "2026-02-01T17:00:00Z")
    assert r[S.PRICE] == pytest.approx((0.6 * 40 + 0.5 * 50 + 0.5 * 50) / 140)


def test_price_is_last_trade_on_either_token(result, mt):
    f = result[0]
    for _, r in f[f[S.MARKET_ID].isin(["1001", "1002"]) & f[S.PRICE].notna()].sample(30, random_state=1).iterrows():
        prior = mt[(mt[S.MARKET_ID] == r[S.MARKET_ID]) & (mt["ts"] <= r[S.T])]
        assert r[S.PRICE] == pytest.approx(prior.iloc[-1]["p"])
        assert r[S.LAST_TRADE_TS] == prior.iloc[-1]["ts"]


# --- Eligibility (schema section 7) ------------------------------------------
def test_excluded_reasons(result):
    f = result[0]
    reason = lambda m, t: row(f, m, t)[S.EXCLUDED_REASON]
    r11 = reason("1001", "2026-02-01T11:00:00Z")                         # 7h before close
    assert pd.isna(r11) or r11 not in (S.EXCL_AFTER_CLOSE, S.EXCL_CLOSES_6H)
    assert reason("1001", "2026-02-01T12:00:00Z") == S.EXCL_CLOSES_6H      # exactly 6h (schema 6a)
    assert reason("1001", "2026-02-01T13:00:00Z") == S.EXCL_CLOSES_6H
    assert reason("1001", "2026-02-01T18:00:00Z") == S.EXCL_CLOSES_6H      # at close
    assert reason("1001", "2026-02-01T19:00:00Z") == S.EXCL_AFTER_CLOSE
    assert reason("1006", "2026-02-01T13:00:00Z") == S.EXCL_NO_PRICE       # first trade 13:30
    assert pd.isna(reason("1006", "2026-02-01T15:00:00Z"))                # last trade exactly 1h ago
    assert reason("1006", "2026-02-01T16:00:00Z") == S.EXCL_STALE          # last trade 2h ago
    assert pd.isna(reason("1006", "2026-02-01T17:00:00Z"))
    assert (f.loc[f[S.MARKET_ID] == "1007", S.EXCLUDED_REASON] == S.EXCL_NO_END_DATE).all()


def test_eligible_matches_excluded_reason(result):
    f, s = result[0], result[1]["rows"]
    assert (f[S.ELIGIBLE] == f[S.EXCLUDED_REASON].isna()).all()
    assert s["eligible_rows"] + sum(s["excluded_counts"].values()) == s["rows"]
    assert (f.loc[f[S.EXCLUDED_REASON] == S.EXCL_NO_PRICE, S.PRICE].isna()).all()


def test_stale_rule_can_be_turned_off(fake):
    _, s = P.run(*fake, START, END, stale_after_hours=None)
    assert s["rows"]["excluded_counts"][S.EXCL_STALE] == 0


# --- Features ---------------------------------------------------------------
def test_feature_values_by_hand(result, mt):
    f = result[0]
    T = pd.Timestamp("2026-02-01T10:00:00Z")
    r = row(f, "1001", T)
    m = mt[mt[S.MARKET_ID] == "1001"]                    # both tokens, YES axis
    p = lambda h: m[m.ts <= T - pd.Timedelta(hours=h)].iloc[-1]["p"]
    assert r["chg_1h_pp"] == pytest.approx(100 * (p(0) - p(1)))
    assert r["chg_6h_pp"] == pytest.approx(100 * (p(0) - p(6)))
    assert r["price_dist_from_half"] == pytest.approx(abs(p(0) - 0.5))
    win = m[(m.ts > T - pd.Timedelta(hours=6)) & (m.ts <= T)]
    assert r["trades_6h"] == len(win)
    assert r["volume_usd_6h"] == pytest.approx(win["usdc"].sum())
    hourly = [p(k) for k in range(7)]
    assert r["volatility_6h"] == pytest.approx(100 * np.std(np.diff(hourly), ddof=1))
    assert r["hours_to_end"] == pytest.approx(8.0)


def test_missing_history_is_explicit(result):
    f = result[0]
    r = row(f, "1006", "2026-02-01T14:00:00Z")          # first trade 13:30
    assert r["insufficient_history_1h"] and r["insufficient_history_6h"]
    assert np.isnan(r["chg_1h_pp"]) and np.isnan(r["volatility_6h"])
    assert r["trades_1h"] == 2 and r["volume_usd_1h"] == pytest.approx(30.0)
    r2 = row(f, "1006", "2026-02-01T15:00:00Z")
    assert not r2["insufficient_history_1h"] and r2["insufficient_history_6h"]


def test_column_names_follow_draft(result):
    cols = set(result[0].columns)
    for c in ["market_id", "event_id", "token_yes", "token_no", "T", "question", "category",
              "source_folder", "price", "last_trade_ts", "last_trade_age_s", "chg_1h_pp",
              "chg_6h_pp", "volatility_6h", "volatility_24h", "trades_1h", "trades_6h",
              "trades_24h", "volume_usd_1h", "volume_usd_6h", "volume_usd_24h", "hours_to_end",
              "insufficient_history_1h", "insufficient_history_6h", "insufficient_history_24h",
              "eligible", "excluded_reason"]:
        assert c in cols, c
    assert not any(c.startswith("label_") for c in cols)
    assert "end_ts" not in cols


# --- Shared price function (Decision G) + exchange rows (Decision H) ----------
def test_price_at_matches_snapshot_prices(result, fake):
    feats = result[0]
    _, mt, _ = P.prepare_market_trades(*fake)
    got = P.price_at(mt, feats[S.MARKET_ID], feats[S.T])
    pd.testing.assert_series_equal(got[S.PRICE], feats[S.PRICE].reset_index(drop=True),
                                   check_names=False)
    pd.testing.assert_series_equal(got[S.LAST_TRADE_TS], feats[S.LAST_TRADE_TS].reset_index(drop=True),
                                   check_names=False)


def test_price_at_t_plus_6h_uses_yes_axis(fake):
    """Luke's example: last trade at T+6h is a NO trade at 0.30 -> YES price 0.70."""
    _, mt, _ = P.prepare_market_trades(*fake)
    T = pd.Timestamp("2026-02-01T08:00:00Z")
    out = P.price_at(mt, ["1006"], [T + pd.Timedelta(hours=6)])     # C's NO trade at 14:00 = 0.35
    assert out[S.PRICE].iloc[0] == pytest.approx(0.65)
    assert out[S.LAST_TRADE_AGE_S].iloc[0] == 0
    before = P.price_at(mt, ["1006"], ["2026-02-01T13:00:00Z"])      # before C's first trade
    assert pd.isna(before[S.PRICE].iloc[0])


def test_exchange_rows_are_removed_when_flagged(fake):
    trades, meta = fake
    flagged = {f: df.copy() for f, df in trades.items()}
    m = flagged[S.FOLDER_MULTI]
    # flag C's 14:00 NO trade as exchange-side: the 14:00 price must fall back to the 13:30 trade
    is_ex = (m[S.TRADE_TOKEN_ID] == C_NO) & (m[S.TRADE_TIMESTAMP] == _secs("2026-02-01T14:00:00Z"))
    m.loc[is_ex, S.TRADE_TAKER] = "0xC5d563A36AE78145C45a50134d48A1215220f80a"  # exchange taker (MM-19)
    m[S.TRADE_EXCHANGE_ROW] = is_ex  # flag must agree with the taker rule
    feats, summary = P.run(flagged, meta, START, END)
    assert summary["trades"]["exchange_rows_removed"] == 1
    r = row(feats, "1006", "2026-02-01T14:00:00Z")
    assert r[S.PRICE] == pytest.approx(0.70) and r["trades_1h"] == 1


# --- No future information + reproducibility ----------------------------------
def test_no_future_information(fake):
    """Change every trade after a cutoff; nothing at or before the cutoff may change."""
    trades, meta = fake
    cut = pd.Timestamp("2026-02-01T12:00:00Z")
    base, _ = P.run(trades, meta, START, END)

    tampered = {}
    for folder, df in trades.items():
        df = df.copy()
        future = pd.to_datetime(df[S.TRADE_TIMESTAMP], unit="s", utc=True) > cut
        df.loc[future, [S.TRADE_PRICE, S.TRADE_P_EVENT]] = 0.99
        df.loc[future, S.TRADE_USDC] = 99999.0
        extra = df[future].head(10).copy()
        extra[S.TRADE_TAKER] = extra[S.TRADE_TAKER] + "_new"
        df = df.drop(df[future].index[::3])
        tampered[folder] = pd.concat([df, extra], ignore_index=True)

    after, _ = P.run(tampered, meta, START, END)
    pd.testing.assert_frame_equal(base[base[S.T] <= cut].reset_index(drop=True),
                                  after[after[S.T] <= cut].reset_index(drop=True))


def test_deterministic_output(tmp_path, fake):
    trades, meta = fake
    for i, name in enumerate(("run1", "run2")):
        shuffled = {f: df.sample(frac=1, random_state=i) for f, df in trades.items()}
        feats, summary = P.run(shuffled, meta.sample(frac=1, random_state=i), START, END)
        P.write_outputs(feats, summary, tmp_path / name)
    a = (tmp_path / "run1" / "hourly_features.parquet").read_bytes()
    assert a == (tmp_path / "run2" / "hourly_features.parquet").read_bytes()


def test_cli_runs_with_polybench_db(tmp_path, fake):
    trades, meta = fake
    trades[S.FOLDER_STANDARD].to_csv(tmp_path / "std.csv", index=False)
    trades[S.FOLDER_MULTI].to_csv(tmp_path / "multi.csv", index=False)
    _write_db(tmp_path / "polymarket_analysis.db", meta)
    P.main(["--trades-standard", str(tmp_path / "std.csv"), "--trades-multi", str(tmp_path / "multi.csv"),
            "--metadata", str(tmp_path / "polymarket_analysis.db"), "--start", START, "--end", END,
            "--out", str(tmp_path / "out")])
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["rows"]["rows"] == 100
    assert summary["rows"]["eligible_rows"] > 0


def test_exchange_rows_flagged_from_taker():
    """MM-19: a trade whose taker is an exchange address is removed before pricing."""
    import pandas as pd
    import pipeline as P
    import schema as S

    tok = "1" * 76
    raw = pd.DataFrame({
        S.TRADE_TOKEN_ID: [tok, tok],
        S.TRADE_TIMESTAMP: [1770336000, 1770336000],
        S.TRADE_PRICE: [0.40, 0.90],
        S.TRADE_USDC: [10.0, 10.0],
        S.TRADE_MAKER: ["0xmaker1", "0xmaker2"],
        S.TRADE_TAKER: ["0xsomeuser", "0xC5d563A36AE78145C45a50134d48A1215220f80a"],
    })
    df, report = P.clean_trades({S.FOLDER_STANDARD: raw})
    assert report["exchange_rows_removed"] == 1
    assert len(df) == 1
    assert df["price"].iloc[0] == 0.40


def test_exchange_flag_disagreement_raises():
    """If the input's exchange_row disagrees with the taker rule, stop instead of trusting it."""
    import pandas as pd
    import pytest
    import pipeline as P
    import schema as S

    tok = "1" * 76
    raw = pd.DataFrame({
        S.TRADE_TOKEN_ID: [tok, tok],
        S.TRADE_TIMESTAMP: [1770336000, 1770336000],
        S.TRADE_PRICE: [0.40, 0.90],
        S.TRADE_USDC: [10.0, 10.0],
        S.TRADE_MAKER: ["0xmaker1", "0xmaker2"],
        S.TRADE_TAKER: ["0xsomeuser", "0xC5d563A36AE78145C45a50134d48A1215220f80a"],
        S.TRADE_EXCHANGE_ROW: [False, False],  # stale flag: misses the exchange taker
    })
    with pytest.raises(AssertionError, match="disagrees with the taker rule"):
        P.clean_trades({S.FOLDER_STANDARD: raw})
