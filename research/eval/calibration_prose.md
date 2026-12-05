Numbers quoted here refer to the tables above (model C5, lag0).

1. **Overall: on target.** The shipped intervals cover 0.9020 at 90 % and 0.9512 at 95 %, both within ±1 pp and
   with nominal inside the 95 % CI.

2. **Credit tiers: tier 4 repaired, tier 2 still low in one bucket.** C5 gives tiers 3 and 4 their own conformal
   groups (C4 pooled them and covered tier 4 at only 0.867–0.882 in g1, g2-5 and g6-20). Tier 4 now covers
   0.891–0.904 and tier 3 0.886–0.907 there. The split was chosen on 2023 data, but the idea came from looking at
   test-fold coverage, so read the improvement with that in mind (`research/eval/SELECTION.md`). What is left under:
   g21-60 × tier 2 (0.852 at 90 %, 0.923 at 95 %), still pooled with tier 1 in R12, and g1 × tier 3 (0.886 at
   90 %). Tier 2 is also slightly below 0.90 (0.88–0.89) in the other buckets while tier 1 is above it, which points
   to the same pooling effect; separate tier 1 and 2 groups have not been tried.

3. **Liquidity: the g21+ group mixes two different gaps.** Bonds 21–60 sessions since their last trade cover
   0.884–0.885 at 90 %, bonds 61+ sessions cover 0.907–0.953. Both sit in one conformal group (g21+), so its
   quantile is too small for the first and mostly too large for the second. Cold bonds (never traded) over-cover
   (0.941).

4. **Over time: drift from over to under.** F1–F2 (2024) over-cover (0.920–0.926 at 90 %), F3–F5 are on target,
   F6 (2026H2) is at 0.882 / 0.935, below nominal. Point error grew over the period (MAE F1 11.7 bp → F6 18.2 bp),
   and the intervals widen with it (median width90 36.4 → 73.0 bp), but evidently not fast enough in F6. The weakest
   months are 2026-10 (0.857), 2026-08 (0.867) and 2025-11 (0.876). Other ACI, window and regime settings were
   tried; none that 2023 data would have selected fixes the F6 dip without under-covering elsewhere. **F6 is the
   most recent data, so expect coverage nearer 0.88 than 0.90 on data that follows it if the error keeps rising.**

5. **σ alone is not a calibrated scale.** Gaussian μ ± z·σ covers 0.69 at 50 % and 0.93 at 99 %: the residuals
   are heavier-tailed than normal (PIT piled in the centre and the upper end bin). The filter's median σ varies
   little across risk groups (about 13–19 bp in g1 and g2-5), while the median conformal 90 % multiplier ranges
   from 0.8 (tiers 1–2) to 5.5 (tier 5, g2-5): the credit-risk part of the uncertainty is carried by the conformal
   groups, not by σ. The plain fixed-window conformal quantile (no ACI) over-covers by up to 2.2 pp; the shipped
   90/95 intervals (ACI with an alpha shift) are within 0.2 pp. The empirical PIT is close to flat but not
   exactly: the lowest bin holds 0.76 of its share and the bins above 0.5 slightly more than theirs, so realised
   yields land above the prediction somewhat more often than below. Symmetric intervals do not correct that skew.

6. **Masked targets are over-covered, not under-covered.** Liquid trades made artificially illiquid cover 0.944
   at 90 % and 0.973 at 95 %, against 0.903 and 0.952 for real trades in the same buckets, in every bucket. The
   likely reason is that a liquid bond with a hidden gap is calmer than a bond that is really illiquid, while the
   conformal quantiles are calibrated on the real ones. So for a normally liquid bond with a temporary gap the
   intervals are conservative.

7. **Width grows with time since trade.** Median width90 is 42–48 bp for 2–10 sessions and rises to 85 bp
   (61–120), 116 bp (121–250) and 172 bp (251+). The 1-session bucket is wider (67 bp) because of its mix: 41 % of
   its rows are tier 5, against 19 % in g2-5. Within a risk group, width rises from g1 to g2-5 (tier 5: 97 → 170 bp;
   tiers 1–2: 20 → 25 bp).

**Known limitation.** Coverage in 2026H2 (F6) is 0.882 at 90 % and 0.935 at 95 %, below nominal. A grid of 48 ACI,
window, regime-window and clamp settings was searched on 2023 data; the setting it selected reaches 0.889 at 90 %
in F6 (shipped: 0.882) but only 0.897 / 0.948 over all test folds, so it was dropped
(`research/eval/SELECTION.md`).
