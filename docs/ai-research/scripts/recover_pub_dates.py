"""
recover_pub_dates.py  -  Step 2 of the MM-74 / MM-17 news provenance audit.

For every article picked by sample_news_audit.py, try to find when it was published, using
three independent methods, then compare with the snapshot time T:

  A. Google News: search the exact headline. Google's result carries a publish date and
     a link to the article.
  B. The article's own page: most news pages hide their publish date (and last-update date)
     in the page code (JSON-LD "datePublished", <meta property="article:published_time">,
     <time datetime=...>). Needs the real article link, decoded from Google's link with the
     googlenewsdecoder package (pip install googlenewsdecoder). Without it, B and C are skipped.
  C. The Wayback Machine (archive.org): the earliest date the page was saved. That proves the
     page existed by then.

It then SUGGESTS a status for each article (verified_before_T / after_T / uncertain) with the
reason. Suggestions are checked by a person in the next step; nothing here is final.

Read-only on your data. It only makes web requests (politely, one at a time).

Usage (Mac, from the MarketMove folder):
  python3 scripts/recover_pub_dates.py --audit-dir audit
Output: audit/evidence_table.csv  (one row per article)
"""
import argparse
import html as htmllib
import json
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree

import pandas as pd

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
PUBLISHED_KEYS = ["article:published_time", "og:article:published_time", "datepublished",
                  "pubdate", "publishdate", "publish-date", "publish_date", "parsely-pub-date",
                  "sailthru.date", "dc.date.issued", "dc.date", "date", "article.published",
                  "cxenseparse:recs:publishtime", "originalpublicationdate"]
MODIFIED_KEYS = ["article:modified_time", "og:updated_time", "datemodified", "last-modified",
                 "lastmod", "article.updated"]

try:  # python.org builds on macOS often lack root certificates; certifi fixes that
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    SSL_CTX = ssl.create_default_context()

try:
    from googlenewsdecoder import gnewsdecoder
except Exception:
    gnewsdecoder = None


# --------------------------------------------------------------------------- web helpers
def fetch(url, timeout=20, max_bytes=3_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en"})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        raw = resp.read(max_bytes)
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.status, resp.geturl(), raw.decode(charset, errors="replace")


def clean_query_text(s):
    return re.sub(r"[\"“”]", "", s or "").strip()


# --------------------------------------------------------------------------- date parsing
def parse_date(value):
    """Return (datetime_utc, precision) where precision is 'time' or 'day', or (None, None).
    A time with no timezone is treated as day precision, since we cannot place it exactly."""
    if value is None:
        return None, None
    s = str(value).strip()
    if not s:
        return None, None
    if re.fullmatch(r"\d{10}(\.\d+)?", s):  # epoch seconds
        return datetime.fromtimestamp(float(s), timezone.utc), "time"
    if re.fullmatch(r"\d{13}", s):  # epoch milliseconds
        return datetime.fromtimestamp(int(s) / 1000, timezone.utc), "time"
    iso = s.replace("Z", "+00:00")
    iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)  # +0000 -> +00:00
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:  # no timezone (or date only): we can only trust the day
            return dt.replace(tzinfo=timezone.utc), "day"
        return dt.astimezone(timezone.utc), "time"
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)  # 'Mon, 08 Dec 2025 08:00:00 GMT'
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc), "day"
        return dt.astimezone(timezone.utc), "time"
    except Exception:
        pass
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc), "day"
        except ValueError:
            return None, None
    return None, None


def fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


# --------------------------------------------------------------------------- method A
def google_news_lookup(stored_title, headline, outlet):
    """Search Google News for the exact headline; return the best-matching result."""
    tries = [f"\"{clean_query_text(headline)}\"", f"{clean_query_text(headline)} {outlet}".strip()]
    best = None
    for q in tries:
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
               + "&hl=en-US&gl=US&ceid=US:en")
        try:
            _, _, body = fetch(url)
            root = ElementTree.fromstring(body)
        except Exception as e:
            best = best or {"google_error": f"{type(e).__name__}: {e}"[:200]}
            time.sleep(2)
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            src = item.find("source")
            source_name = (src.text or "").strip() if src is not None else ""
            score = SequenceMatcher(None, stored_title.lower(), title.lower()).ratio()
            if outlet and source_name.lower() == outlet.lower():
                score += 0.05
            if best is None or "google_match_score" not in best or score > best["google_match_score"]:
                pub, _ = parse_date(item.findtext("pubDate"))
                best = {"google_title": title, "google_source": source_name,
                        "google_source_url": src.get("url") if src is not None else None,
                        "google_link": (item.findtext("link") or "").strip(),
                        "google_pub_utc": pub, "google_pubdate_raw": item.findtext("pubDate"),
                        "google_match_score": round(score, 3), "google_query": q}
        time.sleep(1.5)
        if best and best.get("google_match_score", 0) >= 0.85:
            break
    return best or {}


# --------------------------------------------------------------------------- method B
def extract_page_dates(page_html):
    """Find published / modified dates in a news page's code. Returns a dict."""
    found_pub, found_mod = [], []
    # JSON-LD blocks
    for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>",
                            page_html, flags=re.S | re.I):
        try:
            data = json.loads(htmllib.unescape(block.strip()))
        except Exception:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for k, v in node.items():
                    kl = k.lower()
                    if kl in ("datepublished", "datecreated") and isinstance(v, str):
                        found_pub.append(("json-ld " + k, v))
                    elif kl == "datemodified" and isinstance(v, str):
                        found_mod.append(("json-ld " + k, v))
                    elif isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(node, list):
                stack.extend(node)
    # <meta ...> tags (attribute order varies, so read each tag's attributes)
    for tag in re.findall(r"<meta\b[^>]*>", page_html, flags=re.I):
        attrs = dict((a.lower(), b) for a, _, b in
                     re.findall(r'([\w:.\-]+)\s*=\s*(["\'])(.*?)\2', tag, flags=re.S))
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        content = attrs.get("content")
        if not key or not content:
            continue
        if key in PUBLISHED_KEYS:
            found_pub.append(("meta " + key, content))
        elif key in MODIFIED_KEYS:
            found_mod.append(("meta " + key, content))
    # first <time datetime="...">
    m = re.search(r"<time\b[^>]*\bdatetime\s*=\s*[\"']([^\"']+)[\"']", page_html, flags=re.I)
    time_tag = m.group(1) if m else None

    def first_parsed(items):
        for field, raw in items:
            dt, prec = parse_date(raw)
            if dt:
                return field, raw, dt, prec
        return None, None, None, None

    pf, praw, pdt, pprec = first_parsed(found_pub)
    if pdt is None and time_tag:
        pdt, pprec = parse_date(time_tag)
        if pdt:
            pf, praw = "time tag", time_tag
    mf, mraw, mdt, _ = first_parsed(found_mod)
    return {"page_published_field": pf, "page_published_raw": praw, "page_published_utc": pdt,
            "page_published_precision": pprec, "page_modified_field": mf,
            "page_modified_utc": mdt, "time_tag_raw": time_tag}


def visible_text(page_html):
    t = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", page_html, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", htmllib.unescape(t)).lower()


def stored_text_on_page(stored_text, page_html):
    """Does a 100-character piece from the middle of our stored text still appear on the page?"""
    s = re.sub(r"\s+", " ", str(stored_text or "")).lower()
    if len(s) < 300:
        return None
    piece = s[len(s) // 2: len(s) // 2 + 100]
    return piece in visible_text(page_html)


# --------------------------------------------------------------------------- method C
def wayback_first_capture(url):
    api = ("https://web.archive.org/cdx/search/cdx?output=json&limit=1&fl=timestamp,statuscode&url="
           + urllib.parse.quote(url, safe=""))
    try:
        _, _, body = fetch(api, timeout=30)
        rows = json.loads(body) if body.strip() else []
        if len(rows) >= 2:
            return datetime.strptime(rows[1][0], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc), None
        return None, None
    except Exception as e:
        return None, f"wayback {type(e).__name__}: {e}"[:200]


# --------------------------------------------------------------------------- match grading
def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def headline_variants(title):
    """A title and the same title with its last ' - ...' segment removed
    (Google appends the outlet; some stored headlines carry an extra '- The Athletic')."""
    t = str(title or "")
    out = {norm(t)}
    if " - " in t:
        out.add(norm(t.rsplit(" - ", 1)[0]))
    return out


def same_outlet(a, b):
    a, b = norm(a).replace(" ", ""), norm(b).replace(" ", "")
    return bool(a and b and (a in b or b in a))


def match_level(stored_headline, stored_outlet, google_title, google_source, text_found):
    """How sure are we that Google's result is the article PolyBench stored?
      confirmed        - our stored text appears on the live page
      same_headline    - identical headline from the same outlet (name variants allowed)
      syndicated_copy  - identical headline from a different outlet (we found the original,
                         not the copy PolyBench stored, so its date is not the copy's date)
      different_article / no_match - a similar-looking but different article, or nothing
    """
    if text_found is True or str(text_found).lower() == "true":
        return "confirmed"
    if not google_title or (isinstance(google_title, float) and pd.isna(google_title)):
        return "no_match"
    g_core = str(google_title).rsplit(" - ", 1)[0] if " - " in str(google_title) else str(google_title)
    if headline_variants(stored_headline) & headline_variants(g_core):
        return "same_headline" if same_outlet(stored_outlet, google_source) else "syndicated_copy"
    return "different_article"


# --------------------------------------------------------------------------- status rules
def judge(dt, prec, t):
    """before / after / too_close for one date against T."""
    if dt is None:
        return None
    if prec == "time":
        return "before" if dt <= t else "after"
    # day precision: allow a full day either side for time zones
    if dt.date() <= (t - timedelta(days=1)).date():
        return "before"
    if dt.date() >= (t + timedelta(days=1)).date():
        return "after"
    return "too_close"


def suggest_status(row, t):
    level = row.get("match_level")
    if level == "syndicated_copy":
        return "uncertain", ("syndicated copy: Google found the original, published "
                             f"{fmt(row.get('google_pub_utc'))}, not the copy PolyBench stored")
    if level in ("different_article", "no_match"):
        return "uncertain", "no reliable match for this article"
    votes = {}
    g = row.get("google_pub_utc")
    if g is not None:
        # Google sometimes rounds to the hour; treat an exact :00:00 time as day precision
        votes["google"] = judge(g, "day" if (g.minute == 0 and g.second == 0) else "time", t)
    if row.get("page_published_utc") is not None:
        votes["page"] = judge(row["page_published_utc"], row.get("page_published_precision"), t)
    w = row.get("wayback_first_utc")
    archive_before = w is not None and w <= t
    vals = [v for v in votes.values() if v]
    if "after" in vals and "before" in vals:
        return "uncertain", f"sources disagree {votes}"
    if "after" in vals and not archive_before:
        return "after_T", f"publication date after T {votes}"
    if "after" in vals and archive_before:
        return "uncertain", f"date says after T but archive copy exists before T {votes}"
    if "before" in vals:
        return "verified_before_T", f"publication date before T {votes}"
    if archive_before:
        return "verified_before_T", "archived before T (no usable publication date)"
    if "too_close" in vals:
        return "uncertain", f"date too close to T to call {votes}"
    return "uncertain", "no publication date found"


def freshness(hours):
    if hours is None or pd.isna(hours):
        return None
    if hours < 0:
        return "after T"
    for limit, name in [(6, "<6h"), (24, "6-24h"), (24 * 7, "1-7d"), (24 * 30, "7-30d")]:
        if hours < limit:
            return name
    return ">30d"


# --------------------------------------------------------------------------- grading
def to_dt(s):
    if s is None or (isinstance(s, float) and pd.isna(s)) or str(s).strip() in ("", "nan", "None"):
        return None
    if isinstance(s, datetime):
        return s
    return datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def grade_row(raw, a):
    """Turn the raw lookups for one article into a graded evidence-table row."""
    t = to_dt(a["t_utc"])
    tf = raw.get("text_found")
    tf = None if tf is None or (isinstance(tf, float) and pd.isna(tf)) else (str(tf).lower() == "true")
    level = match_level(a["headline"], a.get("outlet"), raw.get("google_title"),
                        raw.get("google_source"), tf)
    raw = dict(raw, match_level=level)
    status, reason = suggest_status(raw, t)
    usable = level in ("confirmed", "same_headline")
    g, p, mod = raw.get("google_pub_utc"), raw.get("page_published_utc"), raw.get("page_modified_utc")
    best = (p or g) if usable else None
    age_h = round((t - best).total_seconds() / 3600, 1) if best else None
    updated = usable and bool(
        (g and p and abs((g - p).total_seconds()) > 2 * 86400)   # Google and page disagree
        or (mod and mod > t)                                      # page changed after T
        or (level == "same_headline" and tf is False))            # live text differs from stored
    return {
        "article_key": a["article_key"], "audit_id": a["audit_id"], "t_utc": a["t_utc"],
        "outlet": a.get("outlet"), "headline": a["headline"],
        "match_level": level,
        "google_title": raw.get("google_title"), "google_source": raw.get("google_source"),
        "google_match_score": raw.get("google_match_score"),
        "google_pub_utc": fmt(g), "google_pubdate_raw": raw.get("google_pubdate_raw"),
        "article_url": raw.get("article_url"), "page_http_status": raw.get("page_http_status"),
        "page_published_utc": fmt(p),
        "page_published_precision": raw.get("page_published_precision"),
        "page_published_field": raw.get("page_published_field"),
        "page_published_raw": raw.get("page_published_raw"),
        "page_modified_utc": fmt(mod), "modified_after_T": bool(mod and mod > t),
        "stored_text_found_on_page": tf,
        "wayback_first_utc": fmt(raw.get("wayback_first_utc")),
        "updated_or_living_page": updated,
        "suggested_status": status, "status_reason": reason,
        "age_hours_at_T": age_h, "freshness": freshness(age_h),
        "errors": raw.get("errors_text", ""),
    }


def print_summary(ev, path):
    print("\nHOW SURE WE ARE THAT GOOGLE FOUND THE SAME ARTICLE")
    print(ev["match_level"].value_counts().to_string())
    print("\nSUGGESTED STATUS (to be checked by a person)")
    print(ev["suggested_status"].value_counts().to_string())
    print("\nHOW OLD THE NEWS WAS AT T (reliable matches only)")
    print(ev["freshness"].value_counts(dropna=False).to_string())
    print(f"\nArticles whose page was updated or differs from what PolyBench stored: "
          f"{int(ev['updated_or_living_page'].sum())}")
    print(f"\nSaved: {path}")


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audit-dir", default="audit")
    ap.add_argument("--skip-wayback", action="store_true")
    ap.add_argument("--rescore", action="store_true",
                    help="no web requests: re-grade an existing evidence_table.csv "
                         "and save evidence_table_v2.csv")
    args = ap.parse_args()
    folder = Path(args.audit_dir)
    arts = pd.read_csv(folder / "audit_articles.csv")

    if args.rescore:
        old = pd.read_csv(folder / "evidence_table.csv").set_index("article_key")
        rows = []
        for _, a in arts.iterrows():
            o = old.loc[a["article_key"]]
            raw = {k: (None if (isinstance(o.get(k), float) and pd.isna(o.get(k))) else o.get(k))
                   for k in ["google_title", "google_source", "google_match_score",
                             "google_pubdate_raw", "article_url", "page_http_status",
                             "page_published_precision", "page_published_field",
                             "page_published_raw"]}
            for k in ["google_pub_utc", "page_published_utc", "page_modified_utc", "wayback_first_utc"]:
                raw[k] = to_dt(o.get(k))
            raw["text_found"] = o.get("stored_text_found_on_page")
            raw["errors_text"] = "" if pd.isna(o.get("errors")) else o.get("errors")
            rows.append(grade_row(raw, a))
        ev = pd.DataFrame(rows)
        ev.to_csv(folder / "evidence_table_v2.csv", index=False)
        print_summary(ev, folder / "evidence_table_v2.csv")
        return

    if gnewsdecoder is None:
        print("NOTE: googlenewsdecoder is not installed, so article pages and the Wayback Machine "
              "are skipped (Google News dates only).\n      To include them: "
              "python3 -m pip install googlenewsdecoder\n")
    cache, rows = {}, []
    for i, a in arts.iterrows():
        key = a["stored_title"]
        print(f"[{i + 1}/{len(arts)}] {a['article_key']}: {str(a['headline'])[:70]}")
        if key not in cache:
            info = {"errors": []}
            info.update(google_news_lookup(a["stored_title"], a["headline"], a.get("outlet") or ""))
            if info.get("google_error"):
                info["errors"].append(info.pop("google_error"))
            url = None
            if gnewsdecoder and info.get("google_link") and info.get("google_match_score", 0) >= 0.85:
                try:
                    d = gnewsdecoder(info["google_link"], interval=1)
                    if d.get("success") or d.get("status"):
                        url = d.get("decoded_url")
                    else:
                        info["errors"].append(f"decode: {d.get('message')}"[:200])
                except Exception as e:
                    info["errors"].append(f"decode {type(e).__name__}: {e}"[:200])
            info["article_url"] = url
            if url:
                try:
                    status, final_url, page = fetch(url)
                    info["page_http_status"], info["page_final_url"] = status, final_url
                    info.update(extract_page_dates(page))
                    info["_page"] = page
                except Exception as e:
                    info["errors"].append(f"page {type(e).__name__}: {e}"[:200])
                if not args.skip_wayback:
                    info["wayback_first_utc"], err = wayback_first_capture(url)
                    if err:
                        info["errors"].append(err)
                time.sleep(1)
            cache[key] = info
        raw = dict(cache[key])
        page = raw.pop("_page", None)
        raw["text_found"] = stored_text_on_page(a["stored_text"], page) if page else None
        raw["errors_text"] = " | ".join(raw.get("errors", []))
        rows.append(grade_row(raw, a))

    ev = pd.DataFrame(rows)
    ev.to_csv(folder / "evidence_table.csv", index=False)
    print_summary(ev, folder / "evidence_table.csv")


if __name__ == "__main__":
    sys.exit(main())
