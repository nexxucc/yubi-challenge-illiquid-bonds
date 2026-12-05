"""Self-check for calib.aci (model_spec §6.2 v1.8): the quantile is always finite once the group window has
min_n scores (clamped to the largest calibration score), alpha is updated against that shipped quantile, and
alpha recovers after going below zero. Same case as the engine test. Run: uv run --offline python test_calib.py"""

import numpy as np

from calib import aci


def test_alpha_goes_through_zero_and_back():
    # day 0: 1000 scores 0..999; days 1..14: one huge score each (always missed); days 15..70: one score 0.5
    day = np.array([0] * 1000 + list(range(1, 71)))
    score = np.array([float(i) for i in range(1000)] + [1e9 + d for d in range(1, 15)] + [0.5] * 56)
    group = np.zeros(day.size, dtype=np.int64)
    tr = {}
    q = aci(day, group, score, 500, 0.10 - 0.01, 0.01, trace=tr)
    assert np.isinf(q[:1000]).all() and np.isfinite(q[1000:]).all()
    assert q[1000 + 10] == 1e9 + 10  # day 11: alpha < 0 -> largest score in the window, not infinity
    exp = {9: 0.0081, 10: -0.001, 11: -0.0101, 14: -0.0374, 55: -0.0005, 56: 0.0004, 70: 0.013}
    for d, a in exp.items():
        assert abs(tr[(0, d)] - a) < 1e-12, (d, tr[(0, d)], a)


if __name__ == "__main__":
    test_alpha_goes_through_zero_and_back()
    print("test_calib ok")
