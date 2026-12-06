"""
sample_news_audit.py  -  Step 1 of the MM-74 / MM-17 news provenance audit.

What it does (read-only, nothing in your files is changed):
  1. Reads PolyBench snapshots that have news, plus their market, event and resolution.
  2. Reads labeled_snapshots.csv (made by explore_join.py) to know which rows are "strict"
     (a price at T and at least one trade between T and T+6h).
  3. Spots snapshots that look "repaired": PolyBench's recovery code re-fetched missing news
     or order books later and reset the timestamp to the repair time. Snapshot ids are given
     out in insert order, so a repaired row has an old id but a timestamp later than rows
     that were inserted after it.
  4. Picks a fixed random sample (same seed = same sample every time), at most one record
     per event, from three groups:
        strict   - rows that would actually train the model (strict, has news, not settled,
                   does not resolve inside the 6-hour window, not repaired)
        settled  - market had already settled when the snapshot was taken (worst case:
                   the news may state the outcome)
        repaired - rows whose timestamp was reset by the recovery code
  5. Splits each record's news_context into its articles (up to 3), and runs a cheap
     computer pre-check on each article (explicit dates later than T, result words).
     The pre-check only flags articles for a closer look. It decides nothing.

Outputs (in --out-dir):
  audit_records.csv   one row per sampled record (market, T, outcome, label info, group)
  audit_articles.csv  one row per article (headline, outlet, stored text, pre-check flags)
  sampling_report.md  the selection procedure and pool sizes, for the write-up

Usage (Mac):
  python3 scripts/sample_news_audit.py --polybench-db "/path/to/polymarket_analysis.db" \
      --labels labeled_snapshots.csv --out-dir audit
"""
import argparse
import json
import random
import re
import sqlite3
import sys
from datetime import datetime, timezone, date
from pathlib import Path

import pandas as pd

RESULT_WORDS = [
    "won", "wins", "defeated", "defeats", "beat", "beats", "final score", "victory",
    "elected", "was named", "announced", "confirmed", "resigned", "results", "clinched",
    "eliminated", "advances", "advanced", "settled", "ruled", "approved", "rejected",
]
MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9


# --------------------------------------------------------------------------- helpers
def parse_ts_utc(text):
    """'2026-02-08 14:30:00' -> datetime in UTC (any suffix is ignored)."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})", str(text))
    if not m:
        return None
    return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc)


def parse_json_list(raw):
    """Lists are stored as text, sometimes encoded twice."""
    value = raw
    for _ in range(2):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except Exception:
                return None
    return value if isinstance(value, list) else None


def to_bool(x):
    if isinstance(x, bool):
        return x
    return str(x).strip().lower() in ("true", "1", "t", "yes")


def split_articles(news_context):
    """news_context looks like '--- News Article 2: Headline - Outlet ---\\ntext ...'."""
    pattern = re.compile(
        r"--- News Article (\d+): (.*?) ---\n(.*?)(?=\n*--- News Article \d+: |\Z)", re.S)
    out = []
    for rank, title, body in pattern.findall(news_context or ""):
        title = title.strip()
        headline, outlet = (title.rsplit(" - ", 1) + [""])[:2] if " - " in title else (title, "")
        out.append({"rss_rank": int(rank), "stored_title": title, "headline": headline.strip(),
                    "outlet": outlet.strip(), "stored_text": body.strip()})
    return out


def find_dates(text, default_year):
    """Explicit calendar dates written in the text. Missing years get the snapshot's year."""
    found = []
    t = text or ""
    # Capitalised month names only, so the verb "may" or the word "mar" are not read as dates.
    month_names = "|".join(sorted({k.capitalize() for k in MONTHS}, key=len, reverse=True))
    patterns = [
        (rf"\b({month_names})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", "mdy"),
        (rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_names})\.?(?:,?\s+(\d{{4}}))?\b", "dmy"),
        (r"\b(\d{4})-(\d{2})-(\d{2})\b", "iso"),
        (r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", "us"),
    ]
    for pat, kind in patterns:
        for m in re.finditer(pat, t):
            try:
                if kind == "mdy":
                    mon, day, yr = MONTHS[m.group(1).lower()], int(m.group(2)), m.group(3)
                elif kind == "dmy":
                    day, mon, yr = int(m.group(1)), MONTHS[m.group(2).lower()], m.group(3)
                elif kind == "iso":
                    yr, mon, day = m.group(1), int(m.group(2)), int(m.group(3))
                else:
                    mon, day, yr = int(m.group(1)), int(m.group(2)), m.group(3)
                    if yr and len(yr) == 2:
                        yr = "20" + yr
                year = int(yr) if yr else default_year
                found.append((m.group(0), date(year, mon, day), bool(yr)))
            except (ValueError, KeyError):
                continue
    unique, seen = [], set()
    for item in found:
        if item[0] not in seen:
            seen.add(item[0])
            unique.append(item)
    return unique


def precheck(article, t_dt, winning_outcome):
    text = f"{article['stored_title']}\n{article['stored_text']}"
    lowered = text.lower()
    dates = find_dates(text, t_dt.year)
    # A date with no year that is far after T is more likely last year's date; still listed.
    after = [s for s, d, has_year in dates if d > t_dt.date()]
    words = [w for w in RESULT_WORDS if re.search(rf"\b{re.escape(w)}\b", lowered)]
    outcome_hit = False
    wo = "" if winning_outcome is None or pd.isna(winning_outcome) else str(winning_outcome).strip()
    if wo and wo.lower() not in ("yes", "no") and len(wo) >= 3:
        outcome_hit = wo.lower() in lowered
    return {
        "precheck_dates_found": "; ".join(s for s, _, _ in dates),
        "precheck_dates_after_T": "; ".join(after),
        "flag_date_after_T": bool(after),
        "precheck_result_words": "; ".join(words),
        "flag_winning_outcome_named": outcome_hit,
        "looks_like_error_text": text.strip().startswith("[") or len(article["stored_text"]) < 200,
    }


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--polybench-db", required=True)
    ap.add_argument("--labels", default="labeled_snapshots.csv",
                    help="CSV saved by explore_join.py (gives the strict flag)")
    ap.add_argument("--out-dir", default="audit")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--n-strict", type=int, default=12)
    ap.add_argument("--n-settled", type=int, default=4)
    ap.add_argument("--n-repaired", type=int, default=4)
    ap.add_argument("--repair-tolerance-min", type=float, default=30,
                    help="how many minutes later than a newer row a timestamp must be "
                         "before the row counts as repaired (default 30)")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(f"file:{args.polybench_db}?mode=ro", uri=True)

    # 1. All snapshots (needed for the repaired check), then keep those with news.
    snaps = pd.read_sql_query("""
        SELECT s.id AS snapshot_id, s.market_id, s.event_id, s.timestamp AS snapshot_timestamp,
               s.market_prices, s.news_context,
               (s.news_context IS NOT NULL AND LENGTH(s.news_context) > 20) AS has_news,
               (s.order_book_snapshot IS NOT NULL AND LENGTH(s.order_book_snapshot) > 20) AS has_order_book,
               m.question, m.description AS market_description, m.outcomes, m.end_date AS market_end_date,
               e.title AS event_title, e.tags AS event_tags
        FROM market_snapshots s
        LEFT JOIN markets m ON m.id = s.market_id
        LEFT JOIN events e ON e.id = s.event_id
    """, db)
    snaps["market_id"] = snaps["market_id"].astype(str)
    snaps["event_id"] = snaps["event_id"].astype(str)
    snaps["t_dt"] = snaps["snapshot_timestamp"].map(parse_ts_utc)
    bad_ts = snaps["t_dt"].isna().sum()
    snaps = snaps.dropna(subset=["t_dt"]).copy()

    # 2. Repaired check: is this timestamp later than the earliest timestamp of any row with a
    #    higher id (inserted after it)? suffix_min = min timestamp over all higher ids.
    snaps = snaps.sort_values("snapshot_id").reset_index(drop=True)
    epoch = snaps["t_dt"].map(lambda d: d.timestamp())
    suffix_min = epoch[::-1].cummin()[::-1].shift(-1)
    tol = args.repair_tolerance_min * 60
    snaps["later_than_newer_rows_min"] = ((epoch - suffix_min) / 60).round(1)
    snaps["looks_repaired"] = (epoch - suffix_min) > tol

    # 3. Resolutions (outcome and when PolyBench recorded it).
    res = pd.read_sql_query(
        "SELECT market_id, winning_outcome, resolution_source, resolved_at FROM resolutions", db)
    res["market_id"] = res["market_id"].astype(str)
    snaps = snaps.merge(res.drop_duplicates("market_id"), on="market_id", how="left")

    # 4. Labels from explore_join.py.
    label_cols = ["p_t", "p_t_age_s", "p_t6h", "p_t6h_age_s", "trades_in_window", "label_delta",
                  "settled_at_snapshot", "resolves_in_window"]
    if Path(args.labels).exists():
        lab = pd.read_csv(args.labels, dtype={"market_id": str, "event_id": str})
        keep = ["snapshot_id"] + [c for c in label_cols if c in lab.columns]
        snaps = snaps.merge(lab[keep], on="snapshot_id", how="left")
        for c in ("settled_at_snapshot", "resolves_in_window"):
            snaps[c] = snaps[c].map(to_bool) if c in snaps else False
        snaps["strict"] = snaps["label_delta"].notna() & (snaps["trades_in_window"].fillna(0) > 0)
        labels_note = f"strict flag taken from {args.labels}"
    else:
        print(f"WARNING: {args.labels} not found. Strict rows cannot be identified; "
              f"the 'strict' group will use all unsettled news rows instead.")
        for c in label_cols:
            snaps[c] = None
        pinned = snaps["market_prices"].map(
            lambda r: (lambda v: bool(v) and len(v) >= 2 and all(str(x) in ("0", "1") for x in v))(
                parse_json_list(r) or []))
        res_t = snaps["resolved_at"].map(parse_ts_utc)
        snaps["settled_at_snapshot"] = pinned | (res_t.notna() & (res_t <= snaps["t_dt"]))
        snaps["resolves_in_window"] = False
        snaps["strict"] = True
        labels_note = "labels file missing: strict = any unsettled news row (fallback)"

    news = snaps[snaps["has_news"].astype(bool)].copy()

    # 5. The three pools.
    pools = {
        "repaired": news[news["looks_repaired"]],
        "settled": news[news["settled_at_snapshot"] & ~news["looks_repaired"]],
        "strict": news[news["strict"] & ~news["settled_at_snapshot"] & ~news["resolves_in_window"]
                       & ~news["looks_repaired"]],
    }
    wanted = {"repaired": args.n_repaired, "settled": args.n_settled, "strict": args.n_strict}

    # 6. Sample: rarest group first, shuffle with a fixed seed, at most one record per event.
    rng = random.Random(args.seed)
    used_events, picked, shortfall = set(), [], 0
    for group in ["repaired", "settled", "strict"]:
        ids = sorted(pools[group]["snapshot_id"].tolist())
        rng.shuffle(ids)
        want = wanted[group] + (shortfall if group == "strict" else 0)
        got = 0
        for sid in ids:
            row = news.loc[news["snapshot_id"] == sid].iloc[0]
            if row["event_id"] in used_events:
                continue
            used_events.add(row["event_id"])
            picked.append((group, sid))
            got += 1
            if got >= want:
                break
        if got < want and group != "strict":
            shortfall += want - got

    # 7. Build the outputs.
    records, articles = [], []
    for i, (group, sid) in enumerate(picked, start=1):
        r = news.loc[news["snapshot_id"] == sid].iloc[0]
        audit_id = f"R{i:02d}"
        arts = split_articles(r["news_context"])
        records.append({
            "audit_id": audit_id, "group": group, "snapshot_id": int(sid),
            "market_id": r["market_id"], "event_id": r["event_id"],
            "event_title": r["event_title"], "question": r["question"],
            "outcomes": r["outcomes"], "market_end_date": r["market_end_date"],
            "event_tags": r["event_tags"],
            "t_utc": r["t_dt"].strftime("%Y-%m-%d %H:%M:%S"),
            "snapshot_timestamp_raw": r["snapshot_timestamp"],
            "looks_repaired": bool(r["looks_repaired"]),
            "later_than_newer_rows_min": r["later_than_newer_rows_min"],
            "settled_at_snapshot": bool(r["settled_at_snapshot"]),
            "resolves_in_window": bool(r["resolves_in_window"]),
            "strict": bool(r["strict"]),
            "market_prices_snapshot": r["market_prices"],
            "has_order_book": bool(r["has_order_book"]),
            "p_t": r["p_t"], "p_t6h": r["p_t6h"], "label_delta": r["label_delta"],
            "trades_in_window": r["trades_in_window"],
            "winning_outcome": r["winning_outcome"], "resolution_source": r["resolution_source"],
            "resolved_at": r["resolved_at"],
            "n_articles": len(arts),
            "market_description": r["market_description"],
        })
        for a in arts:
            pc = precheck(a, r["t_dt"], r["winning_outcome"])
            articles.append({"audit_id": audit_id, "article_key": f"{audit_id}-A{a['rss_rank']}",
                             "t_utc": r["t_dt"].strftime("%Y-%m-%d %H:%M:%S"),
                             "rss_rank": a["rss_rank"], "outlet": a["outlet"],
                             "headline": a["headline"], "stored_title": a["stored_title"],
                             "text_length": len(a["stored_text"]), **pc,
                             "stored_text": a["stored_text"]})

    rec_df, art_df = pd.DataFrame(records), pd.DataFrame(articles)
    rec_df.to_csv(out / "audit_records.csv", index=False)
    art_df.to_csv(out / "audit_articles.csv", index=False)

    # 8. Report (also printed).
    n_art = news["news_context"].map(lambda x: len(split_articles(x)))
    rank_counts = pd.Series([a["rss_rank"] for x in news["news_context"]
                             for a in split_articles(x)]).value_counts().sort_index()
    rep = news[news["looks_repaired"]]
    lines = [
        "# News provenance audit: sampling report",
        "",
        f"- Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- PolyBench file: `{Path(args.polybench_db).name}`; {labels_note}",
        f"- Seed: {args.seed}; repaired tolerance: {args.repair_tolerance_min:g} min",
        f"- Snapshots: {len(snaps):,} ({bad_ts} with unreadable timestamps dropped); "
        f"with news: {len(news):,}",
        "",
        "## Selection procedure",
        "1. Keep snapshots whose `news_context` is longer than 20 characters.",
        "2. Mark a snapshot as *repaired* if its timestamp is more than the tolerance later than "
        "the earliest timestamp of any snapshot with a higher id (ids are assigned in insert "
        "order; PolyBench's recovery code resets the timestamp when it re-fetches data).",
        "3. Build three pools: repaired; settled at snapshot (not repaired); strict "
        "(price at T and >= 1 trade in (T, T+6h], has news, not settled, does not resolve in "
        "the window, not repaired).",
        "4. Sort each pool by snapshot id, shuffle with the seed, and take records in that order, "
        "skipping any event already used. Order: repaired, settled, strict. Any shortfall in the "
        "first two is filled from strict.",
        "",
        "## Pool sizes",
        f"- repaired: {len(pools['repaired']):,} news rows "
        f"(all snapshots that look repaired: {int(snaps['looks_repaired'].sum()):,})",
        f"- settled: {len(pools['settled']):,}",
        f"- strict: {len(pools['strict']):,}",
        "",
        "## Sample",
        f"- Records: {len(rec_df)} from {rec_df['event_id'].nunique() if len(rec_df) else 0} events; "
        f"articles: {len(art_df)}",
        f"- By group: {rec_df['group'].value_counts().to_dict() if len(rec_df) else {}}",
        f"- Snapshot dates: {sorted(rec_df['t_utc'].str[:10].unique().tolist()) if len(rec_df) else []}",
        "",
        "## Context for the write-up (all news rows)",
        f"- Articles per record: {n_art.value_counts().sort_index().to_dict()}",
        f"- Google News result rank of stored articles (1 = top result): {rank_counts.to_dict()}",
    ]
    if len(rep):
        lines += ["- Repaired rows, minutes later than newer rows: "
                  f"median {rep['later_than_newer_rows_min'].median():,.0f}, "
                  f"max {rep['later_than_newer_rows_min'].max():,.0f}"]
    if len(art_df):
        lines += [
            "",
            "## Pre-check flags in the sample (for a closer look only, not conclusions)",
            f"- Articles with an explicit date later than T: {int(art_df['flag_date_after_T'].sum())}",
            f"- Articles naming the winning outcome (non Yes/No outcomes only): "
            f"{int(art_df['flag_winning_outcome_named'].sum())}",
            f"- Articles that look like error or very short text: "
            f"{int(art_df['looks_like_error_text'].sum())}",
        ]
    report = "\n".join(lines) + "\n"
    (out / "sampling_report.md").write_text(report)
    print(report)
    print(f"Saved: {out/'audit_records.csv'}, {out/'audit_articles.csv'}, {out/'sampling_report.md'}")


if __name__ == "__main__":
    sys.exit(main())
