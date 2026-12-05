# Model spec — v2.0 FROZEN 2026-12-05 (model C5 = C4 with conformal groups R3/R4)

v2.0: shipped model **C5** = C4 (§9 corrector, same trees) with §6.2 risk group R34 split into R3 and R4
(result `C5_lag0`: winkler90 132.79 vs C4 133.20, paired block bootstrap p = .0005; cov90 .902, cov95 .951;
bucket x tier cells failing ±1 pp and the Wilson interval: 90 % 5 → 2, 95 % 4 → 1; tier-4 under-coverage fixed).
Chosen on 2023 (tier-4 coverage .866 → .904, winkler90 148.56 → 148.36). Params `c5_params.json`
(`conformal.mondrian` = `bucket_risk4`), static quantiles `c5_q_static.json`, golden `c5_full.csv`/`c5_tail.csv`
(same columns as §9.4). Tried and dropped (not shipped): ACI gamma/window and regime window/clamp grid.
v1.9: §6.2 the 95 % ACI adapts against the shipped max(q95, q90); golden unchanged.
v1.8: §6.2 ACI quantile clamped to the window (feedback = shipped q) and §6.1 0/0 guard; golden unchanged.
v1.7: model **C4** = C3 (§1–§8, unchanged) + residual corrector §9 (result `C4_lag0`: winkler90 133.20,
MAE 15.11, CRPS 12.67, cov90 .902, cov95 .952 vs C3 136.07/15.66/12.99; paired block bootstrap p < .001 on all three).
Status: §1–§8 FROZEN for model **C3** (result `C3_lag0`, panel data_schema v1.1: winkler90 136.07, cov90 .903,
cov95 .951; B1 176.5; v1.6 @d24466f). v1.5 (user decision): credit tiers are ranked at run time from input data dated
< t (§4.0); no issuer→tier table is shipped. C3 = C1 point model (§4, unchanged) + conformal §6 v1.2
(C2 groups/ACI + regime multiplier §6.1). Parameters: `c3_params.json`. Reference code: `research/model/{common,l2,l2_eval}.py`.
Conventions for data, static terms, schedules and price/yield: `docs/contracts/data_schema.md` §2–§3.

## 1. Curve (FROZEN) — used by output invariant I7
- Source: CCIL zero curve, knots tenor_y ∈ {0, 0.5, …} with every value ≤ 0 dropped (data_schema §1.3).
- **Curve date for valuation day t: the latest CCIL date ≤ t** (`curve_lag = 0`; user decision
  2026-12-05: EOD valuation, day-t curve allowed, day-t trades never). `curve_lag = 1` (< t) is a CLI option.
- `z_t(τ)`: **linear interpolation in the zero rate (% p.a.) between adjacent knots; flat
  extrapolation** below the first and above the last knot. τ = (maturity_date − t).days / 365.
- `ytm_pct = z_t(τ) + spread_bp / 100` exactly (no compounding conversion: the spread is defined
  on this additive basis, the same one the training labels use: `spread_bp = (WAY − z)·100`).
- `clean_price` = data_schema §3 price of `ytm_pct` at settle = t (ACT/365 annual effective,
  coupon dates stepped back from maturity, accrued = coupon·(t − prev)/365).

## 2. NEAR_MATURITY (FROZEN)
`τ ≤ 0.25` years (91.25 days): status `NEAR_MATURITY`. Same threshold as the training filter
(`valid = tau_y > 0.25`), so the model never saw these rows. Numerics are still produced with
the normal model; the interval uses the **pooled** window quantile (§3 step 3, then step 4), not a
group quantile; price is the reliable
quantity there: yields of very short bonds explode for tiny price errors.

## 3. UNBOUNDED / conformal fallback order (FROZEN v1.1)
For row (t, group g) the quantile is the first finite one of:
1. ACI quantile of g (§6);
2. plain windowed quantile of g: scores of g dated in [t − W, t − 1], k = ⌈(n+1)(1−α0)⌉-th smallest, needs n ≥ 50 and k ≤ n;
3. same over the pooled window (all groups);
4. **static** quantile of g from `c3_q_static.json` (C5: `c5_q_static.json`, which has R3/R4 groups) (`group[g]`), else its `pooled` value (v1.3: burn-in
   rows are all R0/TF, so R12/R34/R5 groups have no static entry and use `pooled`).
(v1.8: step 1 is finite whenever g's window has n ≥ 50, so step 2 can no longer apply; the order is
unchanged and still correct to implement.)
Status `UNBOUNDED` exactly when step 4 was used (numerics still present). Steps 1–3 use only
scores dated < t; the static values come from burn-in scores (≤ 2023-12-31), shipped in the artifact.

## 4. Point model C1 = blend of two Kalman filters (FROZEN)
### 4.0 Run-time credit tier and burn-in constants (v1.5, user decision 2026-12-05)
**tier_at(issuer, d)** for a row (or valuation date) with session index day_idx = d (`c3_params.json` `tier`):
1. Rank rows R = in-scope rows with `valid & price_ok & !outlier & !tax_free` and day_idx in [d − 250, d − 1]
   (250 sessions of the input, strictly before d; day-d rows never used).
2. Per issuer_code: n = |rows|, m = median spread_bp (even n: mean of the two middle values). Keep issuers
   with n ≥ 10; sort by (m ascending, issuer_code ascending); N = number kept; rank r = 0 … N−1.
3. tier = ⌊r·5 / N⌋ + 1 (1 = tightest … 5). Issuers not kept (or N = 0) → tier 0.
Recomputed for every session; a bond's tier can change over time. Every use of credit_tier (fallback
segment §4.3, conformal risk group §6.2, `credit_tier` output) uses tier_at at that row's own date. The
rule is the same as data_schema §6 but on a trailing window. Tax-free bonds still get a tier (their issuer's)
but it never matters: they are in segment/risk group TF.
burn_end = 2023-12-31 (`c3_params.json` fallback.burn_end) now only matters for the fallback prior:
- The last-resort fallback level is `prior_spread_bp` = 100 bp (fixed, not fitted) for d ≤ burn_end,
  and `burnin_median_spread_bp` (72.84246575342465) for d > burn_end.
No burn-in-derived constant is ever used on a date ≤ burn_end.
Usable observation (updates a filter, and is a conformal score row): in-scope row with
`valid & price_ok & !outlier` (data_schema §5). Score rows (§6) = `valid & price_ok` (outliers included).
Label s = spread_bp (same-day curve, data_schema §5). y = way_pct·100. Time unit = day_idx.

### 4.1 One filter, generic (run twice with different key and params)
Group key k; the bonds of k get state indices in order of first appearance (same day: ISIN ascending).
F = number of common factors: F = 2 (level u, slope w) if q_w > 0 or p0_w > 0, else F = 1.
```
x = [u, (w), v_1 … v_n]       u += N(0, q_u·Δ), w += N(0, q_w·Δ), v_j += N(0, q_v·Δ)
s = h'x + ε,  h = e_u + ξ(τ)·e_w + e_j,  ξ(τ) = clip((τ − 5)/5, −1, 3),  τ = tau_y of that row
ε ~ N(0, R),  R(ttv) = r_a + r_b / (1 + ln(1 + max(ttv_lakh, 0)))
```
Rows of k are processed in (day, ISIN) order, one day block at a time:
1. If k has a state: time update with Δ = d − last_update_day (add q·Δ to the diagonal: q_u on u,
   q_w on w, q_v on every v_j); set last_update_day = d. Append every bond of day d not yet in the
   state (m_j = 0, P_jj = p0_v, zero cross-covariance).
2. If k has a state: predict every row of day d: ŝ = h'm, var_state = h'Ph. Else ŝ = null.
3. Update with each usable row of day d in ISIN order. If k has no state yet: m = [s, 0 (w)],
   P = diag(p0_u, p0_w), last_update_day = d; then append the bond if missing. Scalar update:
   Ph = P h; S = h'Ph + R(ttv); ν = s − h'm; if ν² > c²·S then S = ν²/c² (Huber, c = huber_c);
   K = Ph/S; m += Kν; P −= K Ph'; P = (P + P')/2.
Predictive σ² = var_state + R(500 lakh) (the target's own size is unknown at t).
### 4.2 The two filters
- **pool**: k = issuer_code + "|" + tax_free, params `pool` (F = 2).
- **own**: k = isin (each bond alone), params `own` (F = 1).
### 4.3 Fallback when a filter has no state for the row (ŝ null)
Segment seg = "TF" if tax_free else "c{tier_at(issuer, row date)}" (§4.0); key = seg|tenor bucket of tau_y with edges
[0,1),[1,3),[3,5),[5,10),[10,∞). Daily median of usable spreads per (key, day_idx). **Level for day t (v1.6)** = median of
that key's daily medians over sessions day_idx ∈ [t − 20, t − 1] (FALLBACK_DAYS = 20; no older data);
if the key has no daily median in that window, the §4.0 last-resort level (100 bp if t ≤ burn_end,
else `burnin_median_spread_bp`). σ = 80 bp. (v1.2 applied the tier map and burn-in median to 2022–23
rows too, a look-ahead on calibration rows found during the engine port; v1.3 removes it.)
### 4.4 Blend
ŷ_f = z_t(τ)·100 + ŝ_f for f ∈ {pool, own}. Liquidity bucket b (§5).
w = blend_weights[b] for b ∈ {g1, g2-5, g6-20, g21-60, g61+} (g1 .7, g2-5 .4, g6-20 .4, g21-60 .3, g61+ .3), w = 0 for cold/cold_issuer.
ŷ = w·ŷ_own + (1−w)·ŷ_pool;  σ = w·σ_own + (1−w)·σ_pool  (linear in σ, not variance).
`spread_bp` output = ŷ − z·100 (the blended spread, bp); `ytm_pct` = ŷ/100; `sigma_bp` = σ.

## 5. Liquidity bucket (FROZEN)
gap = day_idx(t) − day_idx of the ISIN's last usable row dated < t. g1 (1), g2-5, g6-20, g21-60, g61+.
No usable own row before t: `cold` if the pool filter has a state for its issuer, else `cold_issuer`.
`days_since_trade` output = gap (empty when cold/cold_issuer).

## 6. Conformal: Mondrian ACI (FROZEN v1.2)
### 6.1 Regime multiplier (v1.2)
Raw score e⁰_r = |y_r − ŷ_r| / σ_r with σ from §4.4. For day t: A = pooled raw scores of all score
rows dated in [t − 10, t − 1], B = those dated in [t − 500, t − 1]. If |A| ≥ 50 and |B| ≥ 50:
m_t = clamp(median(A) / median(B), 0.7, 2.0) (v1.8: m_t = 1 if both medians are 0; median(A) > 0 = median(B) gives 2.0), else m_t = 1 (median of an even count = mean of the
two middle values). **Final σ = σ·m_t** (this is `sigma_bp` and the `sigma` golden column); every
score below uses the final σ. Medians use raw scores e⁰ (not rescaled ones).
### 6.2 Groups and ACI
Conformal group g = liq|risk. liq: g1, g2-5, g6-20, g21+ (= g21-60 or g61+), cold (= cold or
cold_issuer). risk (tier = tier_at at the row's date, §4.0): TF if tax_free; else R12 (tier 1–2), R34 (tier 3–4), R5 (tier 5), R0 (tier 0).
**v2.0 (model C5, shipped): R34 is split into R3 (tier 3) and R4 (tier 4)**; everything else unchanged. C3/C4
golden keep R34.
Score of a score row r: e_r = |y_r − ŷ_r| / (σ_r·m_t). Per group g, per target level separately:
nominal 90 % uses α0 = 0.09, nominal 95 % uses α0 = 0.045 (target 1 pp / 0.5 pp above nominal,
chosen on 2023 so that 2023 coverage ≥ nominal). α_g starts at α0. Days with rows of g ascending; for day d:
calibration set = scores of rows of g with day in [d − 500, d − 1]; n = its size.
If n ≥ 50 (v1.8): lvl = clamp(1 − α_g, 0, 1); k = min(max(⌈(n+1)·lvl⌉, 1), n); q = k-th smallest
(so when the adapted level is beyond the window, k > n or lvl ≥ 1, q = the largest calibration score: always
finite). If n < 50: q = ∞. All rows of g on day d get q. **If n ≥ 50**: err = fraction of g's score rows on
day d with e > q, measured against this q, which is exactly the q shipped for those rows; α_g += 0.01·(α0 − err).
If n < 50 (warm-up): no update. (v1.4–v1.7 returned q = ∞ for k > n, recorded err = 0, and then shipped the
finite §3 fallback instead, so feedback and shipped interval disagreed; v1.8 removes that. ≤ v1.3 skipped the
update, which froze α_g ≤ 0. On the reference data the clamp never binds: all golden values are unchanged.)
If q = ∞ (only n < 50, insufficient history): fallback = §3 with α0 (windowed quantile of g over the same
500 days, then pooled over all groups); if still ∞, UNBOUNDED.
q95 := max(q95, q90) (v1.9: applied inside the ACI step, before err: the 95 % level's err and update use the
shipped max(q95, q90), never the unraised adaptive q95; same for the §3 fallback path). Interval ŷ ± q·σ (yield bp); spread interval = same minus z·100.
Request rows (no trade on t) use the current α_g and window of their group for day t; they never
update α (only real score rows do). `liquidity_bucket` output = the §5 bucket (not the group).

## 7. Artifact contents (what the engine ships; golden set from `make -C research/model golden`; the parity tail is in `tests/golden/`)
- `c3_params.json` (current; adds conformal.regime) — earlier `c2_params.json`: pool/own filter params, blend weights, conformal settings, fallback constants, ref_ttv, curve_lag.
- **No tier table** (v1.5): tiers are computed at run time (§4.0). `golden/issuer_tier.csv` is
  superseded (≤ v1.4 only); the engine must not ship it.
- `c3_q_static.json` (current; `c2_q_static.json` superseded): static conformal quantiles per group + pooled (§3 step 4).

## 8. Golden files (`make -C research/model golden`; parity tail in `tests/golden/`)
v1.6 regenerated with `make -C research/model golden` (panel data_schema v1.1): c3_full/c3_tail/c3_params/c3_q_static.
c3_full/c3_tail have a `credit_tier` column (tier_at of that row, §4.0) for tier parity.
- **Current: `c3_params.json`, `c3_full.csv`, `c3_tail.csv`** (column `group` added; `sigma` = final σ
  incl. m_t; mu_pool/sig_pool/mu_own/sig_own are pre-multiplier). c2_* / c1_* are superseded
  (§4 columns identical across versions).
- `c1_params.json`: v1 parameters.
- `c1_full.csv`: every score row 2022-01-03 → 2026-12-04 (104,465): date, isin, bucket, way_bp,
  zref_bp, mu_pool, sig_pool, mu_own, sig_own, w, mu, sigma, q90, q95, lo90, hi90, lo95, hi95
  (all yield bp; `inf` where the quantile is not finite yet; own/pool after §4.3 fallback).
- `c1_tail.csv`: same, rows dated ≥ 2026-11-01 (3,656), for the in-repo parity test.
Parity target: |Δ| < 1e-6 bp on mu/sigma; q may differ only where ties in the order statistic.
Reference code: `research/model/{l2,l2_eval,combo,calib,common}.py`;
regenerate with `make -C research/model c1` (see README there).

## 9. Residual corrector (v1.7, model C4)
C4 = C3 with the point forecast shifted by a tree-ensemble correction: ŷ' = ŷ + c, where ŷ and σ are the
C3 values of §4.4 (σ **before** the §6.1 multiplier). Everything in §6 then runs on ŷ' instead of ŷ: raw scores
e⁰ = |y − ŷ'|/σ for the regime multiplier, ACI scores, intervals ŷ' ± q·σ·m_t, `spread_bp` = ŷ' − z·100, `ytm_pct` = ŷ'/100.
`sigma_bp` = σ·m_t as before. q_static (§3 step 4) is unchanged: `c3_q_static.json` (burn-in rows are uncorrected).
### 9.1 When
c = 0 for every row dated ≤ burn_end (2023-12-31): the model was fitted on rows ≤ burn_end, so it does not
exist before then (same rule as §4.0). For t > burn_end, c = ensemble(x) (§9.3) for every priced row (trade
rows, request rows, NEAR_MATURITY, COLD_START), using features x (§9.2) at t.
### 9.2 Features (order = `corrector.features` in `c4_params.json`; NaN = missing)
Notation: score rows = the rows §6 scores (y known); residual of a score row r: ρ_r = y_r − ŷ_r with the
**uncorrected** C3 ŷ_r (§4.4), for every score row incl. those ≤ burn_end. Session distances use day_idx.
All lookups use score rows dated < t only.
| # | name | definition at (t, isin) |
|---|---|---|
| 0 | gap | §5 gap (NaN when cold/cold_issuer) |
| 1 | tau_y | (maturity − t) days / 365 |
| 2 | coupon_pct | static coupon, % |
| 3 | tier | tier_at(t) (§4.0), 0..5 |
| 4 | tf | 1 if tax_free else 0 |
| 5 | w | §4.4 blend weight (0 when the own filter has no state) |
| 6 | sig_base | σ of §4.4 (pre-multiplier) |
| 7 | lsig_ratio | ln(σ_own/σ_pool) |
| 8 | own_pool | ŷ_own − ŷ_pool |
| 9 | spr_hat | ŷ − z_t(τ)·100 (C3 blended spread, bp) |
| 10 | r1 | ρ of the ISIN's latest score row dated < t; NaN if none |
| 11 | r2 | ρ of the ISIN's second-latest score row dated < t; NaN if fewer than 2 |
| 12 | dz_own | z_t(τ_t)·100 − zref of the ISIN's latest score row dated < t (that row's own zref, at its date and τ); NaN if none |
| 13 | iss_r | mean ρ over score rows of the same issuer_code (ISIN chars 1–7) on the latest session < t that has any; NaN if none |
| 14 | iss_age | day_idx(t) − day_idx of that session; NaN if none |
| 15 | iss_n5 | number of score rows of the issuer with day_idx in [t − 5, t − 1] |
| 16 | mkt_r1 | mean ρ over all score rows with day_idx = t − 1; NaN if none |
| 17 | mkt_r5 | mean ρ over all score rows with day_idx in [t − 5, t − 1]; NaN if none |
| 18 | bucket_i | §5 bucket code: cold/cold_issuer 0, g1 1, g2-5 2, g6-20 3, g21-60 4, g61+ 5 |
ŷ_own, σ_own, ŷ_pool, σ_pool in rows 7–8 are the values after the §4.3 fallback (golden columns mu_own, sig_own,
mu_pool, sig_pool of c3_full), so rows 7–8 are always finite, also for cold rows.
### 9.3 Ensemble evaluation (`c4_model.json` = LightGBM 4.6.0 `dump_model()`)
c = Σ over `tree_info[*]` of the leaf value reached in `tree_structure` (no averaging; the first tree already holds
the base score; shrinkage is already folded into leaf values). Internal node: feature v = x[split_feature];
all nodes are numerical with decision_type `<=`. If v is NaN and missing_type ≠ "NaN": v := 0. If v is NaN
(missing_type "NaN"): go left iff default_left. Else go left iff v ≤ threshold (f64). Leaf: `leaf_value`.
Python reference: `research/model/golden.py:tree_value` (matches LightGBM predict to 1e-13 on all 76,697 test rows).
### 9.4 Golden (C4; C5 files have identical columns and the same corr, only group/q/intervals differ)
`c4_full.csv` (104,469 rows) / `c4_tail.csv` (≥ 2026-11-01): date, isin, bucket, group, credit_tier, way_bp,
zref_bp, mu_c3, sigma_c3 (final C3 values), the 19 features (empty = NaN; filled for every row incl. ≤ burn_end,
where c is still 0), corr (= c), mu (= ŷ'), sigma (final σ·m_t), q90, q95, lo90, hi90, lo95, hi95.
`c4_params.json` = `c3_params.json` + `corrector` block. Regenerate: `make -C research/model golden`.
Reference code: `research/model/gbdt.py` (`features()`), `golden.py`.
