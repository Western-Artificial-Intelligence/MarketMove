# Sprint 1 MM-19 prototype

The scripts that produced the Sprint 1 six-hour label numbers everyone has been quoting:
the 9,485 token funnel, the staleness curve, the VWAP comparison and the ten worked
examples. Kept for provenance, because those figures are cited in the write-up, in the
MM-70 ticket and in the paper plan, and they should be reproducible rather than taken on
trust.

**These are not the current implementation.** `data/labels.py` supersedes all of it. Use
that. Differences that matter:

| | Sprint 1 (here) | MM-70 (`data/labels.py`) |
| --- | --- | --- |
| Grain | One row per token | One row per market per hour, YES side |
| Pricing | Its own `last_at_or_before` | `pipeline.price_at()`, shared with MM-68 |
| T | PolyBench's fixed snapshot time | Any T |
| Coverage table | Filtered the T+6h end only | Full rule stack at every threshold |

That last row is the 2,314 versus 2,394 bug. `coverage.py` builds its staleness table from
`base = out[out.p_6h_last.notna() & ~out.resolves_within_6h]`, which does not require a
price at T, while `examples.py` builds the funnel with a rule that does. 80 tokens fall in
the gap. MM-70 applies one rule stack everywhere so the two cannot disagree again.

## Running them

They were written against the Sprint 1 sandbox and the file paths at the top of
`profile_inputs.py` and `reconstruct.py` point at that environment. Edit the two constants
to wherever `sample_for_MM-19_v2.csv` and `trades_for_MM-19.parquet` live, then run in
order: `profile_inputs.py`, `reconstruct.py` (writes `recon_all.parquet`), `coverage.py`,
`examples.py`.

To reproduce the Sprint 1 findings on the current code instead, use
`data/validate_mm70_on_mm19.py`, which runs the real sample through the MM-70 builder and
reports the same quantities at the new grain. Results are in
`docs/mm-70-label-reconstruction.md`.
