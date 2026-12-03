# MM-78 Sprint 2 findings: historical news provenance (E3)

**Author:** Ryan (E3, News & Semantics) · **Sprint:** 2 (Nov 21 – Dec 4, 2026) · **Evidence:** [`mm-78-evidence.csv`](mm-78-evidence.csv)
**For:** Nick, Kristina, Munadir, Luke

> **Bottom line:** we can't verify that any of PolyBench's historical news was available at prediction time T.
> - The articles were *published* before T (54 of 56).
> - PolyBench's stored copies were *downloaded later*. 6 of 20 audited records contain page content from after T, and the other 14 can't be dated.
>
> **Recommendation:** don't use PolyBench news for leakage-safe training or evaluation, and start a prospective news logger now. This is an evidence-based negative result, which the Definition of Done counts as complete.

---

## 1. Objective & scope

**Epic MM-78** (News Intelligence & AI Agent Research) has two child tickets:

| Ticket | Goal | Status in this PR |
|---|---|---|
| **MM-74** Determine Historical News Data Feasibility | Can historical news be verified as available at or before T? Recommend historical use or prospective collection. | **Done.** Also completes the Sprint 1 audit in **MM-17**, which was marked Done without attached evidence. |
| **MM-75** Research and Prototype a Structured News-Feature AI Agent | Prototype relevance, stance and confidence extraction | **Not covered.** No extractor was built or run, so there are no extractor scores in this PR. MM-75 stays open (see section 5). |

**In scope:**
- Audit about 20 news–market records
- Recover publication times and compare them with T
- Classify each record as verified before T, after T, or uncertain
- Judge historical vs prospective feasibility
- Explain what this means for the news-only and fused models

**Out of scope (Sprint 3):** model training, tuning, trained comparisons and fusion.

## 2. Methodology & setup

### Data
- **PolyBench** `polymarket_analysis.db`, from the OneDrive link in the PolyBench README, downloaded in November 2026. No file fingerprint was recorded.
  - 38,666 snapshots, of which 35,436 have news.
  - Exactly one snapshot per market, taken Feb 6–12, 2026.
  - T is `market_snapshots.timestamp` (UTC).
- **`labeled_snapshots.csv`**, from Sprint 1's `explore_join.py` (PolyBench joined to Polymarket-v1 trades on token ID). We used it only to know which rows are *strict*: a price at T and at least 1 trade in (T, T+6h].
- **Web sources,** all looked up on **Nov 28, 2026**:
  - Google News RSS search
  - live article pages
  - the Wayback Machine CDX API
  - hand web searches

### Sample selection (`sample_news_audit.py`)
- **Three pools of news rows:**
  - **strict:** 4,132 rows (strict, not settled at T, not resolving inside the 6h window)
  - **settled:** 5,343 markets already settled at T (the worst case for outcome leakage)
  - **repaired:** 0 rows. These are rows whose timestamp is out of insert order, which is how PolyBench's repair code would show up. None existed.
- **Fixed random seed 42.** Each pool is sorted by snapshot ID, shuffled, and taken in order, with **at most one record per event** because markets in the same event share articles. The rarest pool is picked first.
- **Result:** 20 records (16 strict, 4 settled) and **56 articles**. They cover sports, politics and elections, geopolitics, Oscars, crypto, weather and esports, with snapshot dates Feb 6, 7, 8, 9 and 11.

### How each article was checked (`recover_pub_dates.py`, then hand checks)

| Method | Parameter or rule |
|---|---|
| Google News exact-headline search | Accept the top result only if its title is ≥ 0.85 similar (difflib). A Google time of exactly hh:00:00 is treated as **day** precision. |
| Article link decoding | `googlenewsdecoder` (0.2.2 was the version on PyPI that day) |
| Article page code | JSON-LD `datePublished` / `dateModified`, `<meta article:published_time>`, `<time datetime>`, and similar. A time with no timezone is treated as day precision. |
| Same-article confirmation | A 100-character snippet from the middle of the stored text must appear on the live page. Only for stored text ≥ 300 characters. |
| Match grading | `confirmed` (text found) / `same_headline` (identical headline and outlet) / `syndicated_copy` / `different_article` / `no_match`. **Dates count only for the first two.** |
| Wayback Machine | Earliest capture of the decoded URL |
| Byline in stored text | Read by hand; used as a cross-check and to fill gaps |
| Hand web search / content dating | For the 13 articles with no reliable match |
| Status rule | **verified_before_T** if a trusted date is ≤ T. If only the day is known, the day must be ≥ 1 full day before T's date. **after_T** if a trusted date is > T. **uncertain** otherwise. A record is verified only if all its articles are. |

### Content and download-time check (`judgments.py`)
- **No ML model was trained and no LLM extractor was run.** An AI reviewer (Claude) read all 56 stored texts against a fixed checklist, with a short evidence phrase recorded for each judgment:
  - Does the article body describe events after T?
  - Does it state or imply the outcome?
  - Relevance to the market question: relevant / partly / irrelevant
  - Real article or junk
  - Is it about a different match or event?
- **Download-time check:** we looked for page elements that reveal *when* the page was downloaded (site menus, related-story links, article-age banners). Each one's date was checked against outside sources.
- **Merging:** `build_final.py` combines everything into the evidence table. Each column is described in section 6.

### Environment
Python 3.13 on macOS, with pandas and googlenewsdecoder. The sampler and the build script use only local files. The lookup script needs internet access.

## 3. Key findings & evidence summary

Column names below refer to [`mm-78-evidence.csv`](mm-78-evidence.csv).

**1. Publication time is fine.** 54 of 56 articles were published before T, **0 after T**, and 2 are uncertain (`publication_status`). Records: 18 verified and 2 uncertain (`record_publication_status`).
- Where the final dates came from (`publication_evidence`): article page code 28, Google News date (same headline and outlet) 12, byline in stored text 10, hand search / content dating 3, Wayback 1.
- The 2 uncertain: R04-A5, a fan-site article with no date anywhere, and R07-A5, a constantly changing esports tracker page whose stored text is junk.

**2. Download time fails (the main finding).** **6 of 20 records** (4 strict, 2 settled) contain page content that only existed after T (`has_post_t_page_content`, `post_t_evidence`, `downloaded_no_earlier_than_utc`).

| Record | T (UTC) | After-T content in the stored page | Downloaded no earlier than |
|---|---|---|---|
| R11, R19 (Super Bowl halftime) | Feb 7 13:14 / 07:15 | The Athletic topic strip: "Seahawks Dominate Patriots… Kenneth Walker III MVP… 2027 Super Bowl Odds" (game played Feb 8) | Feb 9 |
| R14 (Oscars Film Editing) | Feb 7 06:48 | Gold Derby related story about the Feb 22 BAFTA results | Feb 22 |
| R07 (LPL winner) | Feb 7 02:46 | Sheep Esports links to a Feb 12 and a late-February article | about Feb 20 |
| R03 (LoL kills over/under) | Feb 8 11:36 | Link to the same late-February article | about Feb 20 |
| R01 (French election) | Feb 6 19:20 | Guardian "more than 4 months old" banner on an Oct 7 article (only true from Feb 7) | Feb 7 |

- The after-T content is in **page extras, not the article bodies** (`body_describes_events_after_t` = no for all 56). It can still leak results: the R11/R19 strip states who won the Super Bowl.
- **The other 14 records:** no dated clue was found, so `capture_status` = uncertain.
- **Likely cause (unconfirmed):** the news was collected or re-collected after the snapshots, with a "published before the snapshot date" search filter. PolyBench's public repair routine (`recover_snapshot_data` in `batch/unified_batch.py`) does exactly that. It also resets the timestamp, which this file doesn't show, so the code that built the file may differ from the public code.
- **Final provenance per record** (`record_available_at_t_status`): **6 after_T, 14 uncertain, 0 verified.**

**3. Mostly old news** (`stored_version_age_at_t_hours`, `stored_version_age_bucket`, for the 54 dated articles):

| Under 6h | 6–24h | 1–7 days | 7–30 days | Over 30 days |
|---|---|---|---|---|
| 2 | 3 | 6 | 15 | 28 |

- Median age is **43 days**. The average is 79 days, pulled up by a few very old pages.
- Only **5 of 44** dated articles in strict rows were under 24h old. The freshest were two Wolves vs Chelsea previews, about 3h and 5h before T.

**4. Often off-topic or misleading** (`relevance`, `text_quality`, `about_different_event`, `living_or_updated_page`):
- 11 relevant, 34 partly relevant, 11 irrelevant. Only 7 of 20 records have at least one relevant article.
- **4 junk articles:** esports pages holding only 90–200 characters of page menu.
- **7 articles are about a different match**, usually an earlier meeting of the same teams. Example: "Liverpool 1-1 Sunderland" is the Dec 3 result, stored under a Feb 11 market.
- **12 living pages** (standings, odds, prediction lists) have changed since. Re-downloading today gives different text.
- **Outcome:** none stated in strict rows. 2 articles in a settled record imply it (`states_outcome`), which is legitimate because that market had already settled.

**5. The first automated pass was wrong in 4 places** (`first_pass_status` vs `publication_status`).
- Headline matching alone produced **3 false "after T"** results (R06-A3, R20-A3, R20-A4) and **1 false "verified"** (R07-A5), all from template headlines matching a *different* article.
- Match grading and hand checks fixed them. 5 more first-pass "uncertain" articles were dated by hand.

## 4. Limitations, edge cases & leakage risks

**Timestamps and metadata**
- PolyBench stores **no publication time, no URL and no retrieval time** for its articles.
- **`market_snapshots.timestamp` is not the news download time.** At least 30% of the sample was downloaded later.
- Google News dates are sometimes rounded to the day, and sometimes show the *update* date rather than first publication (R11-A5 and R19-A4 were corrected with the byline).
- Many pages give only a day and no time zone, so they get a ±1-day margin.
- **Syndicated copies** (AOL, Hartford Courant) point Google to the original article, not the copy PolyBench stored.
- `resolutions.resolved_at` is still unexplained (from Sprint 1).

**Extractors and tools that fell short**
- **PolyBench's scraper** keeps text from the `<article>`/`<main>` area. It strips nav, header and footer, but keeps whatever extras sit inside the article area (topic strips, related links, banners, live tickers). It also keeps the **3 longest** of the top 5 results, not the most relevant, and searches by **event title**, which is sometimes cut off ("French election called by...?").
- **Headline search** fails on template headlines (previews, "where to watch"). Confirming the match by text is essential.
- **The regex date pre-check** gave many false alarms: dates with no year assumed to be 2026, scheduled future events like "Feb. 8", and day-first dates (01/09/2025 read as Jan 9). It's only useful for flagging, not for deciding.

**Leakage risks found**
- Page content from after T inside stored text, including outcome information (Super Bowl result).
- **Hindsight selection:** the articles were chosen by a search run after T, even when each was published before T.
- **Stale articles that look current:** June 2025 US–Iran strikes under a 2026 engagement market, and an earlier match's 1-1 score under a new match.
- **Shared articles across events:** R11 and R19 stored byte-for-byte identical pages, so train/test splits must stay grouped by event.
- **Possibly order books too:** if the same repair process ran, `order_book_snapshot` may also postdate T. Not checked.

**Audit limits**
- **Small sample** (20 records). The 30% "downloaded after T" rate could plausibly be anywhere from about 15% to 52%.
- **The 14 "uncertain" records may also be late.** Download time can only be proven when a page contains a dated clue.
- **Approximate cut-off dates:** the late-February esports article has no exact date, and the Guardian banner rule assumes it counts whole months.
- **One reviewer.** Content judgments came from one AI reviewer and weren't double-checked by a person. The reviewer may know some 2026 outcomes, so judgments were based on the stored text only.
- **Web lookups depend on live sites,** so rerunning them later can give different matches. The judgments are frozen in `judgments.py` and `manual_lookups.csv`.

## 5. Actionable recommendations for Sprint 3

**Decisions**
1. **PolyBench news: exploratory use only.** Don't use it for leakage-safe training or evaluation. Any historical pilot must use article text only, require a verified publication time ≤ T, drop junk and different-event articles, and be labelled "exploratory, not leakage-safe".
2. **Start a prospective news logger now (needs Luke's sign-off and an owner; the logger is listed under E1).** Run it hourly to match the snapshots.
   - Save for every article: query, `retrieved_at` (UTC), publication time and precision, URL, outlet, title, search rank, raw page plus a hash, and cleaned text.
   - Never overwrite anything.
   - Starting in early December gives about 10 weeks of data before the Feb 12 research freeze.
3. **Sprint 3 news-model planning shouldn't assume historical news is available for training.** The market-only baseline and dataset v0 are unaffected.

**Next steps by owner**
- **Ryan (E3):**
  - Do MM-75 on synthetic examples, using the 56 audited articles as realistic test cases for behaviour (not as evidence of predictive value).
  - Scan all 35,436 news rows for after-T clues, to estimate how widespread the problem is.
  - Ask the PolyBench authors when and how `news_context` was collected.
  - Optional: a spike on a historical source that records first-seen times (GDELT is one candidate; untested).
- **Nick (E1 / contracts):** add the timestamp convention and eligibility rules below to `DATA_SCHEMA.md` and the validators (MM-72).
- **Munadir (E1):** keep PolyBench news out of dataset v0 and the hourly snapshots (MM-71), because there's no reliable download time.
- **Kristina / Nick (E2):** check whether `order_book_snapshot` was also downloaded after T. Compare the order-book midpoint with trade prices at T and at later dates.

**Eligibility rule (proposed):** a news item can be used at time T only if all of these are true:
1. Publication time verified ≤ T. If only the day is known, it must be ≥ 1 day before T's date.
2. `retrieved_at` ≤ T.
3. The text is used exactly as retrieved, never re-downloaded.
4. Article body only, with page extras stripped.
5. On topic and real text: not a different event, and at least 300 characters.

**PolyBench fails rule 2 for every record.**

**Shared E3 contract (Context 3) — proposed changes, not merged.** These need team review before anyone builds on them:

| Field | Change | Why |
|---|---|---|
| `retrieved_at` (input) | **Add**, required, UTC | Publication time alone doesn't prove availability |
| `publication_precision` (input) | **Add**: `minute` / `day` | Day-only dates need a ±1-day margin |
| `source_url`, `outlet` (input) | **Add** | Needed to re-check provenance; PolyBench didn't store them |
| `news_context` (input) | **Clarify:** article body only, page extras stripped | Page extras carried after-T content |
| `publication_status`, `capture_status` (output) | **Add**, each `verified_before_T` / `after_T` / `uncertain` | Publication and download time can disagree |
| `provenance_status` (output) | **Keep the name; redefine** as the stricter of the two statuses above | Backward compatible, and conservative |
| `retrieval_delta_seconds` (output) | **Add**: `t_utc - retrieved_at` | Mirrors `time_delta_seconds` |
| `unknown_flags` (output) | **Add values** `capture_time_unknown`, `captured_after_T`, `different_event`, `junk_text`, `syndicated_copy`, `living_page` | Seen in this audit |

## 6. Evidence file: column guide (`mm-78-evidence.csv`, 56 rows, one per article)

| Column | Meaning |
|---|---|
| `article_id`, `record_id` | Article ID (e.g. R11-A5) and record ID (R01–R20) |
| `sample_group` | `strict` or `settled` |
| `market_question`, `event_title`, `t_utc` | Market, event and snapshot time T (UTC) |
| `outlet`, `headline`, `google_news_rank`, `stored_text_chars` | Article as stored by PolyBench (rank 1–5 in its Google search) |
| `first_pass_status` | Status suggested by the first automated pass, before match grading |
| `publication_status` | Final: `verified_before_T` / `after_T` / `uncertain` |
| `published_utc`, `published_precision`, `publication_evidence` | Publication time used, its precision, and how it was found |
| `google_match_level` | `confirmed` / `same_headline` / `syndicated_copy` / `different_article` / `no_match` |
| `age_at_t_hours`, `age_bucket` | Age at T from first publication |
| `stored_version_utc`, `stored_version_evidence`, `stored_version_age_at_t_hours`, `stored_version_age_bucket` | Age of the version stored (latest update before T, if shown) |
| `has_post_t_page_content`, `post_t_evidence`, `downloaded_no_earlier_than_utc` | Download-time evidence and the earliest possible download time |
| `capture_status` | `after_T` if after-T content was found, otherwise `uncertain` |
| `body_describes_events_after_t`, `states_outcome` | Content check |
| `relevance`, `text_quality`, `about_different_event`, `living_or_updated_page` | Content check |
| `byline_in_stored_text`, `content_evidence`, `notes` | Supporting evidence phrases and notes |
| `article_url` | Decoded article link (when found) |
| `record_publication_status`, `record_available_at_t_status` | Record-level roll-ups (repeated on each article row) |

## 7. How to reproduce

```bash
python3 scripts/sample_news_audit.py --polybench-db <path>/polymarket_analysis.db --labels labeled_snapshots.csv --out-dir audit   # seed 42
python3 -m pip install googlenewsdecoder
python3 scripts/recover_pub_dates.py --audit-dir audit    # web lookups (results depend on live sites)
python3 scripts/recover_pub_dates.py --audit-dir audit --rescore  # match grading -> evidence_table_v2.csv
# hand checks: audit/manual_lookups.csv · content and download-time judgments: scripts/judgments.py
python3 scripts/build_final.py                            # -> audit_evidence_final.csv, audit_records_final.csv
```

`mm-78-evidence.csv` is `audit_evidence_final.csv` with clean column names, record-level statuses and the first-pass status added.
