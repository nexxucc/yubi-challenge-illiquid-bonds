"""Write the C3 golden files + artifact constants to the directory $GOLDEN (required).

Needs out/pred_C3_lag0.parquet (make c3). Files: c3_full.csv, c3_tail.csv, c3_params.json, c3_q_static.json.
q_static (model_spec §3 step 4): per conformal group and pooled, k-th smallest final score of rows dated
<= BURN_IN_END, k = ceil((n+1)(1 - alpha_target)); a group with k > n is omitted (engine uses pooled).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import polars as pl

import common as C
from l2_eval import PRIOR_SPREAD_BP, prepare

G = Path(os.environ["GOLDEN"])
ALPHA = [0.09, 0.045]


def q_conf(s: np.ndarray, a: float) -> float | None:
    s = np.sort(s[np.isfinite(s)]); k = math.ceil((s.size + 1) * (1 - a))
    return float(s[k - 1]) if 1 <= k <= s.size else None


def main():
    r = pl.read_parquet(C.OUT / "pred_C3_lag0.parquet").sort("date", "isin")
    cols = ["date", "isin", "bucket", "group", "y", "zref", "mu_pool", "sig_pool", "mu_own", "sig_own", "w",
            "mu", "sigma", "q90", "q95", "lo90", "hi90", "lo95", "hi95"]
    tier = C.load_panel().select("isin", "date", "credit_tier")
    g = r.join(tier, on=["isin", "date"], how="left").select(*cols, "credit_tier").rename({"y": "way_bp", "zref": "zref_bp"})
    g.write_csv(G / "c3_full.csv", float_precision=10)
    g.filter(pl.col("date") >= pl.date(2026, 11, 1)).write_csv(G / "c3_tail.csv", float_precision=10)

    b = r.filter(pl.col("date") <= C.BURN_IN_END).with_columns(((pl.col("y") - pl.col("mu")).abs() / pl.col("sigma")).alias("e"))
    groups = {}
    for (k,), d in b.group_by("group"):
        q = [q_conf(d["e"].to_numpy(), a) for a in ALPHA]
        if None not in q:
            groups[k] = [q[0], max(q)]
    e = b["e"].to_numpy(); pooled = [q_conf(e, ALPHA[0]), q_conf(e, ALPHA[1])]
    pooled[1] = max(pooled)
    json.dump({"alpha": ALPHA, "group": dict(sorted(groups.items())), "pooled": pooled,
               "source": f"C3 (spec v1.3) final scores dated <= {C.BURN_IN_END}"}, open(G / "c3_q_static.json", "w"), indent=1)

    P = json.load(open(G / "c3_params.json"))
    P["fallback"]["prior_spread_bp"] = PRIOR_SPREAD_BP
    # same value l2_eval.fallback_matrix uses: median spread of usable burn-in rows (recomputed, never stale)
    pp = prepare(0)
    P["fallback"]["burnin_median_spread_bp"] = float(pp.filter(pl.col("use") & (pl.col("date") <= C.BURN_IN_END))["spread_bp"].median())
    P["fallback"]["burn_end"] = str(C.BURN_IN_END)
    P["blend_weights"] = json.load(open(C.OUT / "C3_weights.json"))
    P["tier"] = {"mode": "online", "window_sessions": 250, "min_rows": 10, "n_tiers": 5}
    P["spec_version"] = "1.5"
    json.dump(P, open(G / "c3_params.json", "w"), indent=1)
    print("rows", g.height, "tail", g.filter(pl.col("date") >= pl.date(2026, 11, 1)).height,
          "q_static groups", sorted(groups), "pooled", [round(x, 3) for x in pooled])


if __name__ == "__main__":
    main()
