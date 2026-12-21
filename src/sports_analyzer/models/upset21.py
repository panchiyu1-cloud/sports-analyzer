"""Switch between earlier-years MLB models by the underdog's venue."""

from __future__ import annotations

from typing import Any

from . import margin20

VERSION = "2.1.0"
SIDES = ("home", "away")
Row = dict[str, Any]


def predict(raw: Row, model: Row) -> Row:
    """No outcome, C flag or actual ML price goes into the forecast."""
    home = raw["home_flag"]
    if type(home) not in (float, int) or home not in (0, 1):
        raise ValueError("Invalid venue flag")
    side = "home" if home else "away"
    m = model.get(side)
    if (
        model.get("version") != VERSION
        or not isinstance(m, dict)
        or m.get("side") != side
        or m.get("year") != model.get("year")
        or m.get("through") != model.get("through")
        or m["mean"][0] != home
        or m["sd"][0] != 1
        or any(m["beta"][key][1] != 0 for key in margin20.HEADS)
    ):
        raise ValueError("Incompatible split fit")
    forecast = margin20.predict(raw, m)
    forecast["total"] = raw["mu_for"] + raw["mu_against"]
    return forecast
