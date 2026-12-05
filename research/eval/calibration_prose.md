Numbers quoted here refer to the tables above (model C4, lag0), except item 6, which is the C3 masking run.

1. **Overall: on target.** The shipped intervals cover 0.9024 at 90 % and 0.9515 at 95 %, both within ±1 pp and
   with nominal inside the 95 % CI.

2. **Tier 4 is under-covered, tier 3 over-covered.** At 90 %, tier 4 covers 0.867–0.882 in buckets g1, g2-5 and
   g6-20, while tier 3 in the same buckets covers 0.932–0.946. The conformal groups pool tiers 3 and 4 into one
   risk group (R34), so the group quantile is right for the mix but too small for tier 4, whose residuals are
   larger. The same happens in g21-60 for tier 2 (0.852, pooled with tier 1 in R12) and tier 4 (0.872). Splitting
   the pooled risk groups is the obvious fix; it is a model change that has to be selected on 2023 data, and it
   has not been tried here.

3. **Liquidity: the g21+ group mixes two different gaps.** Bonds 21–60 sessions since their last trade cover
   0.881–0.883 at 90 %, bonds 61+ sessions cover 0.908–0.951. Both sit in one conformal group (g21+), so its
   quantile is too small for the first and mostly too large for the second. Cold bonds (never traded) over-cover
   (0.939).

4. **Over time: drift from over to under.** F1–F2 (2024) over-cover (0.920–0.926 at 90 %), F3–F5 are on target,
   F6 (2026H2) is at 0.884 / 0.936, below nominal. Point error grew over the period (MAE F1 11.7 bp → F6 18.2 bp),
   and the intervals widen with it (median width90 37.2 → 71.2 bp), but the 500-session window and ACI step of
   0.01 follow a steady rise in error with a lag. The weakest months are 2026-10 (0.860), 2026-08 (0.870) and
   2025-11 (0.874). **F6 is the most recent data, so expect coverage nearer 0.88 than 0.90 on data that follows
   it if the error keeps rising.**

5. **σ alone is not a calibrated scale.** Gaussian μ ± z·σ covers 0.69 at 50 % and 0.93 at 99 %: the residuals
   are heavier-tailed than normal (PIT piled in the centre and the outer bins). The filter's median σ varies
   little across risk groups (about 13–19 bp in g1 and g2-5), while the median conformal 90 % multiplier ranges
   from 0.8 (tiers 1–2) to 5.5 (tier 5, g2-5): the credit-risk part of the uncertainty is carried by the conformal
   groups, not by σ. The plain fixed-window conformal quantile (no ACI) over-covers by up to 2.1 pp; the shipped
   90/95 intervals (ACI with an alpha shift) are within 0.3 pp. The empirical PIT is close to flat but not
   exactly: the lowest bin holds under 0.8 of its share and the bins above 0.5 slightly more than theirs, so
   realised yields land above the prediction somewhat more often than below. Symmetric intervals do not correct
   that skew.

6. **Masked targets are over-covered, not under-covered (C3).** Liquid trades made artificially illiquid cover
   0.934 at 90 % against 0.902 for real trades in the same buckets. The likely reason is that a liquid bond with a
   hidden gap is calmer than a bond that is really illiquid, while the conformal quantiles are calibrated on the
   real ones.

7. **Width grows with time since trade.** Median width90 is 44–50 bp for 2–10 sessions and rises to 86 bp
   (61–120), 119 bp (121–250) and 179 bp (251+). The 1-session bucket is wider (66 bp) because of its mix: 41 % of
   its rows are tier 5, against 19 % in g2-5. Within a risk group, width rises from g1 to g2-5 (tier 5: 97 → 170 bp;
   tiers 1–2: 20 → 25 bp).
