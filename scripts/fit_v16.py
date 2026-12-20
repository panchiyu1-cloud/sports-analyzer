"""Recreate the fixed model from research16/games.csv. Never fit on post-2023 rows."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit, logit

from sports_analyzer.models.baseball16 import FEATURES, VERSION


def fit(frame):
    data = frame.loc[frame.date.lt("2024-01-01")].dropna(subset=list(FEATURES))
    out = {"features": FEATURES, "through": 2023, "version": VERSION}
    for z in ("DOG", "FAV"):
        g = data[data.zone == z]
        values = g[list(FEATURES)].values
        mean, sd = values.mean(axis=0), values.std(axis=0)
        x = np.c_[np.ones(len(g)), np.clip((values - mean) / sd, -4, 4)]
        offset, y = logit(g.fair.values), g.hit.values

        def loss(b, x=x, offset=offset, y=y):
            eta = x @ b + offset
            return np.logaddexp(0, eta).sum() - y @ eta + 50 * (b[1:] @ b[1:]), x.T @ (
                expit(eta) - y
            ) + 100 * np.r_[0, b[1:]]

        r = minimize(loss, np.zeros(x.shape[1]), jac=True, tol=1e-6)
        if np.max(abs(r.jac)) > 1e-4:
            raise ValueError("Model did not converge")
        out[z] = dict(
            n=len(g),
            mean=mean.tolist(),
            sd=sd.tolist(),
            beta=r.x.tolist(),
            cut=float(np.quantile(expit(x @ r.x + offset), 0.75)),
        )
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("games")
    ap.add_argument("--out", type=Path, default=Path("data/mlb16_model.json"))
    args = ap.parse_args()
    args.out.write_text(json.dumps(fit(pd.read_csv(args.games)), indent=1, allow_nan=False) + "\n")
