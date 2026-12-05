# AI Assistance Audit Log

## Tools used

| Tool | Model / engine | Used for |
|---|---|---|
| Claude Code | Claude Opus 5.5 | lead and integration, model research (Python reference), final review |
| Claude Code | Claude Sonnet 5.5 | data pipeline, Rust engine, Docker build and performance |
| Claude Code | Claude Haiku 5.5 | paper summaries for the literature review |
| graphify | knowledge graph over the collected papers | literature map |
| CodeRabbit CLI | AI code review | review of each branch before it is squash-merged to main |

Every entry states the flaw, the technical diagnosis, the fix and the guard that now catches it. All entries are approved by the author.

## 1. CCIL date-range download returns only two days (APPROVED 2026-12-05)
- **Flaw:** the downloader assumed CCIL's zero-curve date-range form returns every day in the range.
- **Diagnosis:** the form returns only the last 2 business days; the HTML header row had been parsed as a data row, which hid the short count. A live probe showed per-request day counts that did not match the range length.
- **Fix:** one request per day (fromDate = toDate); 1,186 curve days downloaded, each file sha256-recorded.
- **Guard:** day-count check of the curves against the NSE trading calendar in data recon.

## 2. Tax-free flag regex: two wrong fixes in a row (APPROVED)
- **Flaw:** tax-free bonds are detected from issue descriptions. The first pattern's `TF\b` matched `LTF 8.55% 2026` (L&T Finance). The fix `\bTF` then matched the issuer tickers TFCI, TFBL and TFSIL: 28 taxable issues in the 2026-12-04 report were flagged tax-free, which moved them into the tax-free pooling segment.
- **Diagnosis:** each fix was validated only against the false positive already seen, not against the full set of descriptions containing "TF".
- **Fix (Data):** anchored token `TAX.?FREE|(?:\b|\d)TF(?:[^A-Z]|$)` in `research/data/build.py`, combined with Sectype PF/IF; tax-free panel rows 3,513 → 3,337.
- **Guard:** regression test in `research/data/test_data.py` on the 2026-12-04 report (ticker-like descriptions must not be flagged); the engine uses the same token rule.

## 3. Outlier filter pooled tax-free and taxable bonds (APPROVED)
- **Flaw:** the same-day issuer outlier filter compared all bonds of an issuer together.
- **Diagnosis:** an issuer's tax-free and taxable bonds sit about 260 bp apart, so the filter flagged whole segments as outliers.
- **Fix (Data):** group by (date, issuer, tax_free); flagged rows 1,733 → 989.
- **Guard:** tax-free is its own pooling segment in the data contract.

## 4. Look-ahead in the Kalman predictive variance (APPROVED)
- **Flaw:** the first draft of the filter's predictive noise used the traded value of the trade being predicted.
- **Diagnosis:** that size is unknown before t (look-ahead) and does not exist for a bond with no trade. Caught in self-review against the information-set rule, before any run.
- **Fix (Model):** predictive noise at a fixed reference size (₹500 lakh); traded value only weights past updates.
- **Guard:** invariant I9, `no_lookahead` in `tests/invariants.rs`: appending trades dated ≥ t or curves dated > t must leave every row for t unchanged.

## 5. Burn-in constants leaked into burn-in dates (APPROVED)
- **Flaw:** credit tiers and the fallback median spread were computed once from the 2022–23 burn-in and then applied to 2022–23 rows as well.
- **Diagnosis:** those rows feed the conformal windows used in 2024–25, so values for a date depended on data from after it; the Python reference and the Rust port also disagreed on which dates used the table. Found during the Rust port and the gate review.
- **Fix (Model, Engine):** run-time credit tiers ranked from the trailing 250 sessions before t (spec v1.5); no shipped table; Python and Rust identical.
- **Guard:** Rust↔Python parity on 104,469 golden rows (credit_tier exact) and invariant I9.

## 6. Adaptive conformal level froze for good (APPROVED)
- **Flaw:** once the ACI level α_t fell to ≤ 0 (infinite quantile), the update step was skipped forever, so ACI silently stopped adapting.
- **Diagnosis:** the same conceptual bug was written independently in Python and Rust; matching golden files cannot catch a bug both sides share.
- **Fix (Model, Engine):** Gibbs–Candès rule: an infinite interval counts as covered (err = 0) and α_t keeps updating (spec v1.4); golden files regenerated.
- **Guard:** golden parity on the regenerated files, plus twin unit tests in Python (`test_calib.py`) and Rust (`conformal.rs`) that drive α_t through the window edge and check the same α trace. In spec v1.8 the level is clamped to the window, so the feedback is computed against the quantile actually shipped.

## 7. Stale constant in the golden-file generator (APPROVED)
- **Flaw:** the golden-file generator copied the fallback median spread from an old parameter file (72.85205 bp) instead of the value the reference recomputes from the cleaned panel (72.84247 bp after data v1.1).
- **Diagnosis:** a cached artifact outlived the data change that should have refreshed it. The Rust↔Python parity test flagged 5 mismatched rows.
- **Fix (Model):** the generator writes the recomputed value; parameters and spec updated; golden CSVs unchanged.
- **Guard:** parity test against golden files.

## 8. Independent AI code review found 34 bugs our own tests passed (APPROVED)
- **Flaw:** CodeRabbit CLI reviewed every batch before it was squash-merged to main and found 34 issues in AI-written code: 3 Makefile, 6 engine, 8 research model, 7 in the final batch, 1 symlink handling, 1 calibration selection, and 8 in the final review batch (a worker panic silently dropping results, a 1,000-thread test, benchmark input/work-dir overlap deletion, CPU affinity outside the permitted set, artifact-compare pair check, timer placement (2), thread-cap docs). All were fixed. The strongest:
  - **ACI adapted against intervals never published.** For an infinite quantile the level update recorded err = 0 while the output shipped a finite fallback (`combo.py`, `conformal.rs`); fixed in spec v1.8. Follow-up: q95 was raised to q90 but α adapted against the unraised q95 (`conformal.rs`); fixed in spec v1.9, and the reviewer's repro is now a unit test.
  - **Coupons before the issue date** were priced by the engine.
  - **The fallback segment level never expired.** A dormant segment's months-old median priced new issuers; fixed with a 20-session window (spec v1.6).
  - **A quoted ISIN** `"INE001,A07AA1"` was sanitised into a valid ISIN and priced.
  - **`verify-dist` checked only the rebuild,** not the committed binary that Option A ships.
  - **The calibration variant picker** (`recal.py`) silently fell back to ineligible variants. The tier 3/4 split had been reported as passing the 2023 coverage rule without checking. It now raises an error, the step-1 floor is explicit and disclosed as set after the fact, and the C5 output is unchanged.
- **Diagnosis:** these passed our tests and the Rust↔Python parity because both implementations shared the same assumption. A reviewer with no shared context caught them.
- **Fix:** each finding fixed on its branch, with specs bumped where the model changed (v1.6, v1.8, v1.9).
- **Guard:** CodeRabbit review before every merge to main, plus the added unit tests (ACI twin tests, review repros, no-qualifying-variant test, ISIN validation, fuzz suite).
