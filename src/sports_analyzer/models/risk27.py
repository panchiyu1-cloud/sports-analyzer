"""Pregame mixture for an away +1.5 miss. No observed inning state is an input."""

from __future__ import annotations

import math
from datetime import date

from . import away25, margin20

VERSION = "2.7.0"
FEATURES = ("favorite", "fair", "mu_for", "mu_against", "fip", "pen", "ops")
HEADS = ("behind", "ifBehind", "ifSafe")
LIMIT = 1 / 3
RIDGE = 100


def inputs(raw):
    """Use the same seven pregame fields in the archive and the two-window replay."""
    if margin20._number(raw["home_flag"]) != 0:
        raise ValueError("Road teams only")
    x = {key: margin20._number(raw[key]) for key in FEATURES[1:]}
    g = margin20._number(raw["g"])
    margin20.market(x["fair"], g)
    if not all(1 <= x[k] <= 12 for k in ("mu_for", "mu_against")) or abs(x["ops"]) > 5:
        raise ValueError("Invalid projected scores or lineup edge")
    return dict(favorite=x["fair"] + g, **x)


def predict(raw, model, year):
    x = inputs(raw)
    if (
        type(year) is not int
        or year not in range(2024, 2028)
        or model["version"] != VERSION
        or model["year"] != year
        or model["through"] != year - 1
        or date.fromisoformat(model["last"]).year != year - 1
        or model["ridge"] != RIDGE
        or model["inning"] != 6
        or model["side"] != "away"
        or set(model["fits"]) != set(HEADS)
    ):
        raise ValueError("Incompatible pregame model")
    fits = model["fits"]
    p = {}
    for name in HEADS:
        fit = fits[name]
        if (
            fit["name"] != name
            or type(fit["n"]) is not int
            or fit["n"] < 100
            or tuple(fit["features"]) != FEATURES
        ):
            raise ValueError("Invalid conditional training sample")
        p[name] = away25.probability(x, fit)
    if fits["ifBehind"]["n"] + fits["ifSafe"]["n"] != fits["behind"]["n"]:
        raise ValueError("Incomplete partition of training set")
    risk = math.fsum([p["behind"] * p["ifBehind"], (1 - p["behind"]) * p["ifSafe"]])
    return dict(**p, risk=risk, alert=risk >= LIMIT)
