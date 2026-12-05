"""Evaluation metrics (Winkler, CRPS, coverage, PIT) and the paired block bootstrap over days.

All spread/yield quantities are in basis points. Every function is pure numpy so the
Rust port (src/metrics.rs) can mirror it one to one.

Conventions
- y: realised value (observed spread or yield, bp)
- mu, sigma: Gaussian predictive mean / std (bp)
- lo, hi: interval bounds at miscoverage alpha (e.g. alpha=0.10 for 90%)
- Winkler (interval) score, Gneiting & Raftery (2007) eq. 43:
    W = (hi - lo) + (2/alpha) * (lo - y) * 1[y < lo] + (2/alpha) * (y - hi) * 1[y > hi]
  Lower is better. It is a proper scoring rule for the central (1-alpha) interval.
- CRPS for a Gaussian N(mu, sigma^2), closed form (Gneiting et al. 2005):
    CRPS = sigma * [ z (2 Phi(z) - 1) + 2 phi(z) - 1/sqrt(pi) ],  z = (y - mu)/sigma
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict

import numpy as np

_SQRT2 = math.sqrt(2.0)
_INV_SQRT_PI = 1.0 / math.sqrt(math.pi)
_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)


def _erf(x: np.ndarray) -> np.ndarray:
    # numpy has no vectorised erf; math.erf via frompyfunc is exact (libm).
    return np.asarray(np.frompyfunc(math.erf, 1, 1)(x), dtype=np.float64)


def norm_cdf(z: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + _erf(np.asarray(z, dtype=np.float64) / _SQRT2))


def norm_pdf(z: np.ndarray) -> np.ndarray:
    z = np.asarray(z, dtype=np.float64)
    return _INV_SQRT_2PI * np.exp(-0.5 * z * z)


def winkler(y, lo, hi, alpha: float) -> np.ndarray:
    y, lo, hi = (np.asarray(a, dtype=np.float64) for a in (y, lo, hi))
    below = np.maximum(lo - y, 0.0)
    above = np.maximum(y - hi, 0.0)
    return (hi - lo) + (2.0 / alpha) * (below + above)


def crps_gaussian(y, mu, sigma) -> np.ndarray:
    y, mu, sigma = (np.asarray(a, dtype=np.float64) for a in (y, mu, sigma))
    z = (y - mu) / sigma
    return sigma * (z * (2.0 * norm_cdf(z) - 1.0) + 2.0 * norm_pdf(z) - _INV_SQRT_PI)


def pinball(y, q, tau: float) -> np.ndarray:
    y, q = np.asarray(y, dtype=np.float64), np.asarray(q, dtype=np.float64)
    d = y - q
    return np.maximum(tau * d, (tau - 1.0) * d)


def ks_uniform(u: np.ndarray) -> float:
    """Kolmogorov-Smirnov distance of PIT values u from U(0,1)."""
    u = np.sort(np.asarray(u, dtype=np.float64))
    n = u.size
    if n == 0:
        return float("nan")
    i = np.arange(1, n + 1, dtype=np.float64)
    return float(max(np.max(i / n - u), np.max(u - (i - 1) / n)))


@dataclass
class Scores:
    n: int
    rmse_bp: float
    mae_bp: float
    cov90: float
    cov95: float
    width90_bp: float
    width95_bp: float
    winkler90: float
    winkler95: float
    crps: float
    pit_ks: float

    def as_dict(self) -> dict:
        return asdict(self)


def score(y, mu, lo90, hi90, lo95, hi95, sigma=None, pit=None) -> Scores:
    """Aggregate scores over a set of predictions. sigma enables CRPS; pit enables KS."""
    y = np.asarray(y, dtype=np.float64)
    mu = np.asarray(mu, dtype=np.float64)
    e = y - mu
    lo90, hi90, lo95, hi95 = (np.asarray(a, dtype=np.float64) for a in (lo90, hi90, lo95, hi95))
    return Scores(
        n=int(y.size),
        rmse_bp=float(np.sqrt(np.mean(e * e))),
        mae_bp=float(np.mean(np.abs(e))),
        cov90=float(np.mean((y >= lo90) & (y <= hi90))),
        cov95=float(np.mean((y >= lo95) & (y <= hi95))),
        width90_bp=float(np.mean(hi90 - lo90)),
        width95_bp=float(np.mean(hi95 - lo95)),
        winkler90=float(np.mean(winkler(y, lo90, hi90, 0.10))),
        winkler95=float(np.mean(winkler(y, lo95, hi95, 0.05))),
        crps=float(np.mean(crps_gaussian(y, mu, sigma))) if sigma is not None else float("nan"),
        pit_ks=ks_uniform(pit) if pit is not None else float("nan"),
    )


def per_row_loss(y, lo90, hi90) -> np.ndarray:
    """The headline per-row loss used for significance tests: Winkler90."""
    return winkler(y, lo90, hi90, 0.10)


def block_bootstrap_pvalue(
    loss_a: np.ndarray,
    loss_b: np.ndarray,
    day: np.ndarray,
    n_boot: int = 2000,
    block_days: int = 10,
    seed: int = 0,
) -> tuple[float, float]:
    """Paired moving-block bootstrap over days.

    loss_a, loss_b: per-row losses of candidate A and incumbent B on the SAME rows.
    day: integer day index of each row. Per-day sums of the loss difference and per-day row counts are formed,
    contiguous blocks of `block_days` days are resampled with replacement, and each resample's statistic is
    sum(day diff sums) / sum(day row counts): a row-weighted ratio estimator (days with more rows weigh more),
    not an average of daily means.

    Returns (row-weighted mean diff A-B over all rows, p) where p = share of resamples with diff >= 0,
    i.e. a one-sided p-value for "A is better (lower loss) than B".
    Raises ValueError when there are not more distinct days than block_days.
    """
    loss_a = np.asarray(loss_a, dtype=np.float64)
    loss_b = np.asarray(loss_b, dtype=np.float64)
    day = np.asarray(day)
    udays, inv = np.unique(day, return_inverse=True)
    nd = udays.size
    if nd <= block_days:
        raise ValueError(f"block bootstrap needs more than block_days={block_days} distinct days, got {nd}")
    cnt = np.bincount(inv, minlength=nd).astype(np.float64)
    d_sum = np.bincount(inv, weights=loss_a - loss_b, minlength=nd)
    # row-weighted: resample days, weight by their row counts (ratio estimator)
    rng = np.random.default_rng(seed)
    nb = max(1, math.ceil(nd / block_days))
    starts = rng.integers(0, max(1, nd - block_days + 1), size=(n_boot, nb))
    idx = (starts[:, :, None] + np.arange(block_days)[None, None, :]).reshape(n_boot, -1)[:, :nd]
    idx = np.minimum(idx, nd - 1)
    boot = d_sum[idx].sum(axis=1) / cnt[idx].sum(axis=1)
    point = float(d_sum.sum() / cnt.sum())
    p = float(np.mean(boot >= 0.0))
    return point, p
