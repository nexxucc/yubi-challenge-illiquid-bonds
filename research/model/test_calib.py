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


def test_q95_adapts_against_shipped_max():
    # engine twin: window 0..999; days 1-4 score 950, day 5 952, day 6 954
    day = np.array([0] * 1000 + [1, 2, 3, 4, 5, 6])
    score = np.array([float(i) for i in range(1000)] + [950.0] * 4 + [952.0, 954.0])
    group = np.zeros(day.size, dtype=np.int64)
    t95, raw = {}, {}
    q90 = aci(day, group, score, 500, 0.09, 0.01)
    q95 = aci(day, group, score, 500, 0.045, 0.01, trace=t95, floor=q90)
    q95_raw = aci(day, group, score, 500, 0.045, 0.01, trace=raw)
    assert (q90[-1], q95_raw[-1], q95[-1]) == (956.0, 953.0, 956.0)
    # 954 is inside the shipped 956: alpha95 moves up (covered), unlike against the unraised 953
    assert t95[(0, 6)] > t95[(0, 5)] and raw[(0, 6)] < raw[(0, 5)]


def test_recal_pick_rejects_ineligible():
    from recal import pick
    rows = [({"v": 1}, {"w90": 10.0, "c90": 0.89, "c95": 0.95}), ({"v": 2}, {"w90": 12.0, "c90": 0.91, "c95": 0.951})]
    assert pick(rows, (0.90, 0.95))[0] == {"v": 2}
    try:
        pick(rows, (0.92, 0.95))
    except ValueError:
        return
    raise AssertionError("expected ValueError when no variant reaches the coverage floor")


def test_coverage_verdict_boundary():
    from coverage import verdict
    assert verdict(8900, 10000, 0.90) == "ok" and verdict(9100, 10000, 0.90) == "ok"
    assert verdict(8000, 10000, 0.90) == "UNDER" and verdict(9900, 10000, 0.90) == "over"


if __name__ == "__main__":
    test_alpha_goes_through_zero_and_back()
    test_q95_adapts_against_shipped_max()
    test_recal_pick_rejects_ineligible()
    test_coverage_verdict_boundary()
    print("test_calib ok")
