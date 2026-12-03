# News provenance audit: sampling report

- Generated: 2026-11-29 00:01 UTC
- PolyBench file: `polymarket_analysis.db`; strict flag taken from /Users/sway/Downloads/labeled_snapshots.csv
- Seed: 42; repaired tolerance: 30 min
- Snapshots: 38,666 (0 with unreadable timestamps dropped); with news: 35,436

## Selection procedure
1. Keep snapshots whose `news_context` is longer than 20 characters.
2. Mark a snapshot as *repaired* if its timestamp is more than the tolerance later than the earliest timestamp of any snapshot with a higher id (ids are assigned in insert order; PolyBench's recovery code resets the timestamp when it re-fetches data).
3. Build three pools: repaired; settled at snapshot (not repaired); strict (price at T and >= 1 trade in (T, T+6h], has news, not settled, does not resolve in the window, not repaired).
4. Sort each pool by snapshot id, shuffle with the seed, and take records in that order, skipping any event already used. Order: repaired, settled, strict. Any shortfall in the first two is filled from strict.

## Pool sizes
- repaired: 0 news rows (all snapshots that look repaired: 0)
- settled: 5,343
- strict: 4,132

## Sample
- Records: 20 from 20 events; articles: 56
- By group: {'strict': 16, 'settled': 4}
- Snapshot dates: ['2026-02-06', '2026-02-07', '2026-02-08', '2026-02-09', '2026-02-11']

## Context for the write-up (all news rows)
- Articles per record: {1: 1926, 2: 4446, 3: 29064}
- Google News result rank of stored articles (1 = top result): {1: 20953, 2: 21204, 3: 21497, 4: 18869, 5: 15487}

## Pre-check flags in the sample (for a closer look only, not conclusions)
- Articles with an explicit date later than T: 16
- Articles naming the winning outcome (non Yes/No outcomes only): 4
- Articles that look like error or very short text: 4
