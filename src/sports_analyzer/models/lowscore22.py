"""Frozen pregame estimate of a final MLB total at or below eight runs."""

from __future__ import annotations

import math

from . import margin20

VERSION = "2.2.0"
FEATURES = ("total", "away", "total_x_away", "abs_margin")


def features(raw):
    home, total, margin, *_ = margin20.features(raw)
    return [total, 1 - home, total * (1 - home), abs(margin)]


def poisson(total):
    """P(total <= 8), inclusive of 8 and exclusive of 9."""
    if not 2 <= margin20._number(total) <= 24:
        raise ValueError("Total outside forecast domain")
    return math.exp(-total) * math.fsum(total**i / math.factorial(i) for i in range(9))


def predict(raw, fit):
    if (
        fit.get("version") != VERSION
        or tuple(fit.get("features", ())) != FEATURES
        or type(fit.get("year")) is not int
        or fit["year"] not in range(2024, 2028)
        or fit.get("through") != fit["year"] - 1
    ):
        raise ValueError("Invalid low-score model vintage")
    x = features(raw)
    z = [1.0]
    for v, mu, sd in zip(x, fit["mean"], fit["sd"], strict=True):
        if margin20._number(sd) <= 0:
            raise ValueError("Invalid scale")
        z.append(max(-4.0, min(4.0, (v - margin20._number(mu)) / sd)))
    base = poisson(x[0])
    adjustment = math.fsum(margin20._number(b) * u for b, u in zip(fit["beta"], z, strict=True))
    return dict(
        total=x[0],
        low=x[0] < 8.5,
        base=base,
        prob=margin20._sigmoid(margin20._logit(base) + adjustment),
    )
