"""T-10 v2.0. Coherent, pregame-only probabilities from the underdog's perspective."""

from __future__ import annotations

import math
from typing import Any

VERSION = "2.0.0"
FEATURES = ("home_flag", "total", "margin", "fip", "pen", "ops", "favorite", "loss_share")
OUTCOMES = ("win2", "win1", "loss1", "loss2")
HEADS = ("win", "loss1", "win1")
Row = dict[str, Any]


def _number(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ValueError("Missing or invalid pregame feature")
    return float(x)


def market(q, g):
    # G = p - q, with p the favourite's ML, q the underdog's +1.5.
    q, g = map(_number, (q, g))
    p = q + g
    loss1 = p + q - 1
    if not (g <= -0.06 and 0.5 < p < 1 and 0 < loss1 < q < 1):
        raise ValueError("Incompatible underdog market")
    return dict(market_win=1 - p, market_loss1=loss1, market_cover=q)


def features(raw: Row):
    q, g = raw["fair"], raw["g"]
    m = market(q, g)
    p = q + g
    ours, theirs, home = (_number(raw[k]) for k in ("mu_for", "mu_against", "home_flag"))
    if home not in (0.0, 1.0) or not (1 <= ours <= 12 and 1 <= theirs <= 12):
        raise ValueError("Invalid side or expected runs")
    return [
        home,
        ours + theirs,
        ours - theirs,
        _number(raw["fip"]),
        _number(raw["pen"]),
        _number(raw["ops"]),
        p,
        m["market_loss1"] / p,
    ]


def _logit(x):
    return math.log(x) - math.log1p(-x)


def _sigmoid(z):
    if not math.isfinite(z):
        raise ValueError("Invalid log odds")
    e = math.exp(-abs(z))
    return (1 if z >= 0 else e) / (1 + e)


def predict(raw: Row, model: Row) -> Row:
    # Whitelist inputs. This path is shared by the replay and the live view.
    if (
        model.get("version") != VERSION
        or tuple(model.get("features", ())) != FEATURES
        or type(model.get("year")) is not int
        or model["year"] not in range(2024, 2028)
        or model.get("through") != model["year"] - 1
    ):
        raise ValueError("Unexpected v2.0 fit")
    m = market(raw["fair"], raw["g"])
    x = features(raw)
    z = [1.0]
    for v, mu, s in zip(x, model["mean"], model["sd"], strict=True):
        if _number(s) <= 0:
            raise ValueError("Invalid training scale")
        z.append(max(-4.0, min(4.0, (v - _number(mu)) / s)))
    offsets = {"win": _logit(m["market_win"]), "loss1": _logit(x[-1]), "win1": 0.0}

    def head(name):
        delta = math.fsum(_number(b) * v for b, v in zip(model["beta"][name], z, strict=True))
        return _sigmoid(offsets[name] + delta)

    win = head("win")
    loss1 = (1 - win) * head("loss1")
    win1 = win * head("win1")
    return dict(
        **m,
        win=win,
        win1=win1,
        win2=win - win1,
        loss1=loss1,
        loss2=(1 - win) - loss1,
        cover=win + loss1,
        one=win1 + loss1,
        anchor_cover=win + (1 - win) * x[-1],
    )
