"""T-10 v2.5. Market-offset logistic models, shared across replay and shadow."""

from __future__ import annotations

import math

from . import margin20

VERSION = "2.5.0"
CORE = ("favorite", "loss_share", "total", "margin", "fip", "pen", "ops", "c", "low", "c_low")
SP = ("exit_adv", "third_adv", "kbb3_adv")
PEN = ("closer_adv", "setup_adv", "tired_adv", "use_adv")


def inputs(raw):
    """Require the v2.0 market, side and player fields. No scores or later observations."""
    home, total, diff, fip, pen, ops, fav, share = margin20.features(raw)
    low = int(total < 8.5)
    c = int(fip > 0 and pen > 0)
    return dict(
        home_flag=home,
        favorite=fav,
        loss_share=share,
        total=total,
        margin=diff,
        fip=fip,
        pen=pen,
        ops=ops,
        c=c,
        low=low,
        c_low=c * low,
    )


def probability(values, fit, anchor=0.5):
    if not 0 < margin20._number(anchor) < 1:
        raise ValueError("Invalid offset")
    terms = [margin20._number(fit["beta"][0]), margin20._logit(anchor)]
    for name, mean, scale, coef in zip(
        fit["features"], fit["mean"], fit["sd"], fit["beta"][1:], strict=True
    ):
        if margin20._number(scale) <= 0:
            raise ValueError("Invalid feature scale")
        z = (margin20._number(values[name]) - margin20._number(mean)) / scale
        terms.append(margin20._number(coef) * max(-4, min(4, z)))
    return margin20._sigmoid(math.fsum(terms))


def predict(raw, fit, year):
    x = inputs(raw)
    if (
        x["home_flag"] != 0
        or tuple(fit["features"]) != CORE
        or fit["version"] != VERSION
        or fit["role"] != "away"
        or type(year) is not int
        or year not in range(2024, 2028)
        or fit["year"] != year
        or fit["through"] != year - 1
        or not fit["last"].startswith(str(year - 1) + "-")
        or fit["n"] < 100
    ):
        raise ValueError("Invalid away model or venue")
    return probability(x, fit, raw["fair"])
