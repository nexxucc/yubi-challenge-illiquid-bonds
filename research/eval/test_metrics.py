"""Self-checks for metrics.py. Run: uv run --project research/model python research/eval/test_metrics.py"""

import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from metrics import (  # noqa: E402
    block_bootstrap_pvalue,
    crps_gaussian,
    ks_uniform,
    norm_cdf,
    pinball,
    score,
    winkler,
)


def test_winkler_hand_values():
    # inside: width only; below by 1 at alpha .1 => width + 20
    w = winkler([5, -1, 12], [0, 0, 0], [10, 10, 10], 0.10)
    assert np.allclose(w, [10, 30, 50])


def test_crps_known_values():
    # CRPS(N(0,1), 0) = 2 phi(0) - 1/sqrt(pi) = 0.2336949...
    assert math.isclose(crps_gaussian(0.0, 0.0, 1.0), 0.23369497725510913, rel_tol=1e-12)
    # scale equivariance
    assert math.isclose(crps_gaussian(3.0, 1.0, 2.0), 2 * crps_gaussian(1.0, 0.0, 1.0), rel_tol=1e-12)
    # Monte Carlo check: CRPS = E|X-y| - 0.5 E|X-X'|
    rng = np.random.default_rng(1)
    x, x2 = rng.normal(0.5, 1.3, 400_000), rng.normal(0.5, 1.3, 400_000)
    mc = np.mean(np.abs(x - 2.0)) - 0.5 * np.mean(np.abs(x - x2))
    assert abs(mc - crps_gaussian(2.0, 0.5, 1.3)) < 5e-3


def test_norm_cdf():
    assert math.isclose(norm_cdf(1.6448536269514722), 0.95, rel_tol=1e-12)


def test_pinball():
    assert np.allclose(pinball([1.0, -1.0], [0.0, 0.0], 0.9), [0.9, 0.1])


def test_score_gaussian_calibrated():
    rng = np.random.default_rng(2)
    n = 200_000
    y = rng.normal(0, 10, n)
    mu, s = np.zeros(n), np.full(n, 10.0)
    z90, z95 = 1.6448536269514722, 1.959963984540054
    sc = score(y, mu, mu - z90 * s, mu + z90 * s, mu - z95 * s, mu + z95 * s, sigma=s, pit=norm_cdf(y / 10))
    assert abs(sc.cov90 - 0.90) < 0.005 and abs(sc.cov95 - 0.95) < 0.004
    assert abs(sc.rmse_bp - 10) < 0.1 and sc.pit_ks < 0.01
    assert ks_uniform(np.linspace(0.0005, 0.9995, 1000)) < 1e-3


def test_bootstrap_detects_and_rejects():
    rng = np.random.default_rng(3)
    day = np.repeat(np.arange(300), 50)
    b = rng.exponential(10, day.size)
    _, p_better = block_bootstrap_pvalue(b - 1.0, b, day)
    assert p_better < 0.01
    _, p_same = block_bootstrap_pvalue(b + rng.normal(0, 1, day.size), b, day, seed=4)
    assert 0.02 < p_same < 0.98


def test_bootstrap_rejects_short_series():
    day = np.repeat(np.arange(10), 5)
    try:
        block_bootstrap_pvalue(np.ones(day.size), np.zeros(day.size), day, block_days=10)
    except ValueError:
        return
    raise AssertionError("expected ValueError for nd <= block_days")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
