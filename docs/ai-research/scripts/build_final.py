"""
build_final.py - merge every piece of MM-74 / MM-17 audit evidence into two tables.

Inputs (audit folder): audit_records.csv, audit_articles.csv, evidence_table_v2.csv,
manual_lookups.csv; plus judgments.py next to this script (content check + post-T page evidence).
Usage (from the MarketMove folder): python3 scripts/build_final.py
Outputs: audit_evidence_final.csv (one row per article), audit_records_final.csv (one per record).

Two separate questions are answered for every article:
  1. Publication: was the article PUBLISHED before T?            -> publication_status
  2. Capture: was the text PolyBench STORED available at T?       -> capture_status
     A page can be published before T yet stored later, with page elements (menus, related
     links, banners) that only existed after T. Those elements prove a later download.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import judgments  # noqa: E402

AUD = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "audit"
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else AUD

UTC = timezone.utc
# Version dates shown inside the stored text (latest update at or before T), UTC.
CONTENT_UPDATES = {
    "R15-A2": ("2026-02-06 17:00:00", "'Updated Feb. 6, 2026 9 AM PT'"),
    "R11-A4": ("2026-02-06 20:44:00", "'UPDATED: February 6, 2026 at 3:44 PM EST'"),
    "R19-A4": ("2026-02-02 00:00:00", "'Updated Feb. 2, 2026' (day only)"),
    "R11-A5": ("2026-02-02 00:00:00", "'Updated Feb. 2, 2026' (day only)"),
    "R09-A4": ("2026-01-15 15:53:00", "'Updated Jan. 15, 2026 10:53 a.m. ET'"),
    "R19-A5": ("2026-01-19 05:03:00", "'Updated Jan 19, 2026, 12:03 AM ET'"),
    "R12-A2": ("2026-02-01 20:29:00", "'Updated 20:29, 1 FEB 2026'"),
    "R20-A3": ("2025-11-25 11:27:00", "'Last updated: 25 Nov 2025 11:27'"),
    "R05-A4": ("2025-11-22 18:14:00", "'Updated Nov 22, 2025, 1:14 p.m.' (ET)"),
}
# Article about a different match/event than the market (earlier meeting or other fixture).
DIFFERENT_EVENT = {"R04-A3", "R04-A4", "R12-A1", "R12-A3", "R17-A5", "R20-A3", "R20-A4"}
# Where the computer's date was overridden by better evidence.
OVERRIDES = {
    "R11-A5": ("2026-01-26 00:00:00", "day", "byline in stored text ('Jan. 26, 2026')",
               "Google's date (Feb 2) is the update; first published Jan 26"),
    "R19-A4": ("2026-01-26 00:00:00", "day", "byline in stored text ('Jan. 26, 2026')",
               "Google's date (Feb 2) is the update; first published Jan 26"),
    "R17-A2": ("2026-02-07 04:06:54", "time", "Wayback first capture (text says it was written the morning of Feb 7)",
               "published between 00:00 and 04:06 UTC on Feb 7; Google's date (Feb 6) is day-rounded"),
}


def dt(s):
    if s is None or (isinstance(s, float) and pd.isna(s)) or str(s).strip() in ("", "nan", "None"):
        return None
    return datetime.strptime(str(s)[:19] if len(str(s)) > 10 else str(s)[:10] + " 00:00:00",
                             "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def freshness(h):
    if h is None or pd.isna(h):
        return None
    if h < 0:
        return "after T"
    for lim, name in [(6, "<6h"), (24, "6-24h"), (168, "1-7d"), (720, "7-30d")]:
        if h < lim:
            return name
    return ">30d"


def main():
    recs = pd.read_csv(AUD / "audit_records.csv").set_index("audit_id")
    arts = pd.read_csv(AUD / "audit_articles.csv")
    ev = pd.read_csv(AUD / "evidence_table_v2.csv").set_index("article_key")
    man = pd.read_csv(AUD / "manual_lookups.csv").set_index("article_key")

    rows = []
    for _, a in arts.iterrows():
        k, aid = a["article_key"], a["audit_id"]
        e, rec = ev.loc[k], recs.loc[aid]
        t = dt(a["t_utc"])
        level = e["match_level"]
        # ---- publication date: best available evidence
        if k in OVERRIDES:
            pub, prec, method, pnote = OVERRIDES[k]
            pub = dt(pub)
            status = "verified_before_T" if pub <= t else "after_T"
        elif e["suggested_status"] == "verified_before_T":
            pnote = ""
            if pd.notna(e["page_published_utc"]):
                pub, prec, method = dt(e["page_published_utc"]), e["page_published_precision"], \
                    f"article page ({e['page_published_field']})"
            else:
                g = dt(e["google_pub_utc"])
                pub, prec, method = g, ("day" if g.minute == 0 and g.second == 0 else "time"), "Google News date"
            if level == "same_headline":
                method += "; same headline and outlet"
            elif level == "confirmed":
                method += "; stored text found on live page"
            status = "verified_before_T"
        elif k in man.index:
            m = man.loc[k]
            pub = dt(m["date_found"]) if pd.notna(m["date_found"]) else None
            prec = m["precision"] if pd.notna(m["precision"]) else None
            method = f"hand check: {m['method']}"
            pnote = m["note"]
            status = m["status"]
        else:
            pub, prec, method, pnote, status = None, None, "none", "", "uncertain"
        age = round((t - pub).total_seconds() / 3600, 1) if pub else None
        upd = CONTENT_UPDATES.get(k)
        upd_dt = dt(upd[0]) if upd else None
        version = upd_dt if (upd_dt and upd_dt <= t and (pub is None or upd_dt > pub)) else pub
        content_age = round((t - version).total_seconds() / 3600, 1) if version else None
        post = judgments.POST_T.get(k)
        jd = judgments.J[k]
        rows.append({
            "article_key": k, "audit_id": aid, "group": rec["group"], "question": rec["question"],
            "t_utc": a["t_utc"], "outlet": a["outlet"], "headline": a["headline"],
            "rss_rank": a["rss_rank"], "text_length": a["text_length"],
            "publication_status": status,
            "published_utc": pub.strftime("%Y-%m-%d %H:%M:%S") if pub else None,
            "published_precision": prec, "publication_evidence": method,
            "google_match_level": level,
            "age_at_T_hours": age, "freshness": freshness(age),
            "content_version_utc": upd[0] if upd else None,
            "content_version_evidence": upd[1] if upd else None,
            "content_age_at_T_hours": content_age, "content_freshness": freshness(content_age),
            "post_T_page_elements": bool(post),
            "post_T_evidence": post[1] if post else None,
            "downloaded_no_earlier_than_utc": post[0] if post else None,
            "capture_status": "after_T" if post else "uncertain",
            "body_describes_events_after_T": jd["after_T"],
            "states_outcome": jd["states_outcome"],
            "relevance": jd["relevance"], "text_quality": jd["quality"],
            "about_different_match_or_event": k in DIFFERENT_EVENT,
            "byline_in_text": jd["byline_in_text"],
            "living_or_updated_page": bool(e["updated_or_living_page"]) or bool(upd),
            "content_evidence": jd["evidence"],
            "notes": "; ".join(x for x in [pnote, jd["note"]] if isinstance(x, str) and x),
            "article_url": e["article_url"] if pd.notna(e["article_url"]) else None,
        })
    art = pd.DataFrame(rows)
    art.to_csv(OUT / "audit_evidence_final.csv", index=False)

    # ---- record-level roll-up (conservative)
    rr = []
    for aid, g in art.groupby("audit_id"):
        rec = recs.loc[aid]
        pub_roll = ("after_T" if (g.publication_status == "after_T").any() else
                    "verified_before_T" if (g.publication_status == "verified_before_T").all() else "uncertain")
        cap = "after_T" if g.post_T_page_elements.any() else "uncertain"
        lb = g.downloaded_no_earlier_than_utc.dropna()
        rr.append({
            "audit_id": aid, "group": rec["group"], "question": rec["question"], "t_utc": rec["t_utc"],
            "event_title": rec["event_title"], "n_articles": len(g),
            "publication_status": pub_roll,
            "capture_status": cap,
            "available_by_T_status": "after_T" if cap == "after_T" else "uncertain",
            "downloaded_no_earlier_than_utc": lb.max() if len(lb) else None,
            "n_relevant": int((g.relevance == "relevant").sum()),
            "n_partly": int((g.relevance == "partly").sum()),
            "n_irrelevant": int((g.relevance == "irrelevant").sum()),
            "n_junk": int((g.text_quality == "junk").sum()),
            "n_about_different_event": int(g.about_different_match_or_event.sum()),
            "freshest_content_age_hours": g.content_age_at_T_hours.min(),
            "any_outcome_stated_or_implied": bool(g.states_outcome.isin(["implied_before_T", "yes_before_T",
                                                                         "yes_after_T"]).any()),
        })
    rec_df = pd.DataFrame(rr)
    rec_df.to_csv(OUT / "audit_records_final.csv", index=False)

    # ---- printed summary
    print("ARTICLES:", len(art), "| RECORDS:", len(rec_df))
    print("\nPublication status (articles):", art.publication_status.value_counts().to_dict())
    print("Publication status (records):", rec_df.publication_status.value_counts().to_dict())
    print("Evidence used:", art.publication_evidence.str.split(";").str[0].value_counts().to_dict())
    print("\nCapture status (articles):", art.capture_status.value_counts().to_dict())
    print("Capture status (records):", rec_df.capture_status.value_counts().to_dict(),
          "| post-T records by group:", rec_df[rec_df.capture_status == "after_T"].group.value_counts().to_dict())
    print("Latest 'downloaded no earlier than':", rec_df.downloaded_no_earlier_than_utc.dropna().max())
    order = ["<6h", "6-24h", "1-7d", "7-30d", ">30d"]
    f = art.freshness.value_counts().reindex(order).fillna(0).astype(int).to_dict()
    cf = art.content_freshness.value_counts().reindex(order).fillna(0).astype(int).to_dict()
    print("\nFreshness by first publication:", f)
    print("Freshness by version stored (latest update before T):", cf)
    print("Median age (days) by publication:", round(art.age_at_T_hours.median() / 24, 1),
          "| by version:", round(art.content_age_at_T_hours.median() / 24, 1))
    s = art[art.group == "strict"]
    print("Strict-group median version age (days):", round(s.content_age_at_T_hours.median() / 24, 1),
          "| strict articles under 24h:", int((s.content_age_at_T_hours < 24).sum()), "of", len(s))
    print("\nRelevance:", art.relevance.value_counts().to_dict(), "| junk:", int((art.text_quality == "junk").sum()))
    print("About a different match/event:", int(art.about_different_match_or_event.sum()))
    print("States/implies outcome:", art.states_outcome.value_counts().to_dict())
    print("Body describes events after T:", art.body_describes_events_after_T.value_counts().to_dict())
    print("Living/updated pages:", int(art.living_or_updated_page.sum()))
    print("Records with at least one relevant article:", int((rec_df.n_relevant > 0).sum()), "of", len(rec_df))
    print(f"\nSaved {OUT/'audit_evidence_final.csv'} and {OUT/'audit_records_final.csv'}")


if __name__ == "__main__":
    main()
