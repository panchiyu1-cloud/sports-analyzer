"""T-10 v2.8 · 2027 MLB shadow only. Joint underdog win / one-run loss forecast."""

from __future__ import annotations

import math
from datetime import date

from . import away25, margin20

VERSION = "2.8.0"
BASE = ("home_flag", "total", "margin", "fip", "pen")
ATTACK = BASE + ("obp", "slg", "split", "lift", "opp_left", "split_fip", "slg_pen")
FLOOR = 0.03


def inputs(raw):
    """Differences are underdog minus favorite for batting rates."""
    values = away25.inputs(raw)
    for key, limit in (("obp", 1), ("slg", 4), ("split", 5), ("long", 5), ("opp_left", 1)):
        values[key] = margin20._number(raw[key])
        if abs(values[key]) > limit:
            raise ValueError("Invalid batting inputs")
    if values["opp_left"] not in (0, 1) or not math.isclose(
        values["obp"] + values["slg"], values["ops"], abs_tol=0.00001
    ):
        raise ValueError("Inconsistent lineup data")
    values.update(
        lift=values["split"] - values["long"],
        split_fip=values["split"] * values["fip"],
        slg_pen=values["slg"] * values["pen"],
    )
    return values


def heads(values, fit):
    win = away25.probability(values, fit["win"], 1 - values["favorite"])
    conditional = away25.probability(values, fit["conditional"], values["loss_share"])
    loss1 = (1 - win) * conditional
    return dict(win=win, loss1=loss1, cover=win + loss1, loss2=(1 - win) * (1 - conditional))


def predict(raw, model, year):
    if (
        type(year) is not int
        or year not in range(2024, 2028)
        or model["version"] != VERSION
        or model["year"] != year
        or model["through"] != year - 1
        or date.fromisoformat(model["last"]).year != year - 1
        or not 100 <= model["conditional"]["n"] < model["win"]["n"]
        or any(tuple(model[k]["features"]) != ATTACK for k in ("win", "conditional"))
    ):
        raise ValueError("Invalid T-10 v2.8 season or feature set")
    return heads(inputs(raw), model)


def choose(pred, ml_price, price):
    """Compare executable decimal prices, never fair or inferred quotes."""
    win, cover = (margin20._number(pred[k]) for k in ("win", "cover"))
    ml, rl = map(margin20._number, (ml_price, price))
    if not 0 <= win <= cover <= 1 or min(ml, rl) <= 1:
        raise ValueError("Inconsistent probabilities or prices")
    a, b = win * ml, cover * rl
    choice = "pass" if max(a, b) < 1 + FLOOR else ("ml" if a > b else "rl")
    return dict(evML=a - 1, evRL=b - 1, choice=choice)
