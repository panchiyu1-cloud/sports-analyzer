"""Prospective MLB underdog comparisons using only frozen pregame evidence.

Never infer a failed test from missing P/H history. The four-window test uses
the lock's single-book price. The calibration diagnostic uses the separately
observed v1.4 international offer. No fetching, fitting or settlement here.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from . import t10_v14 as prices
from . import t10_v15 as players
from . import t10_v18 as live

Row = dict[str, Any]
_BAD = (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError)


def _number(x: Any) -> bool:
    return type(x) in (float, int) and math.isfinite(x)


def _calibrate(row: Row, model: Row) -> float | None:
    """Use the model only in its designated out-of-training year."""
    if type(row.get("B")) is not bool:
        return None
    start = prices.instant(row.get("kickoff_utc"))
    year, through = model.get("year"), model.get("through")
    if not (
        start
        and type(year) is int
        and type(through) is int
        and 2026 <= through < year == start.year
    ):
        return None
    # A US official date may differ from the UTC date. Do not allow a
    # previous-season game through merely because UTC crossed into January.
    if row.get("as_of18"):
        official = date.fromisoformat(row["as_of18"]) + timedelta(days=1)
        if official.year != year or official not in (
            start.date(),
            start.date() - timedelta(days=1),
        ):
            return None
    p = row.get("mc_prob")
    intercept, slope = model.get("intercept"), model.get("slope")
    if not all(map(_number, (p, intercept, slope))) or not 0 < p < 1:
        return None
    z = intercept + slope * (math.log(p) - math.log1p(-p))
    if not math.isfinite(z):
        return None
    factor = math.exp(-abs(z))
    return (1 if z >= 0 else factor) / (1 + factor)


def _movement(row: Row, path: Row) -> float | None:
    """Recheck the identity and original book lock before reading its power c."""
    audit = row.copy()
    if live._path_features(audit, path) or any(
        audit[k] != row.get(k) for k in ("M18", "book18", "price18", "move18")
    ):
        return None
    ticks = path["ticks"]
    for slot in ("60", "30", "A", "B"):
        c = ticks[slot]["power"]["c"]
        if not _number(c) or not 0 < c < 1:
            return None
    # q=1-c. Subtract before rounding to avoid rounding the two endpoints.
    return round(ticks["60"]["power"]["c"] - ticks["B"]["power"]["c"], 12)


def dashboard(live18: list[Row], paths18: list[Row], model: dict) -> list[Row]:
    """Copy v1.8 underdog rows and add three independent shadow diagnostics."""
    paths = {}
    for path in paths18:
        try:
            if path.get("source") == "intl":
                key = players._key(path)
                paths[key] = path if key not in paths else None
        except _BAD:
            continue
    out = []
    for base in live18:
        if not isinstance(base, dict) or base.get("zone") != "DOG":
            continue
        row = dict(
            base, reverse=None, ready19=None, drop19=None, delta_q19=None, cal19=None, edge19=None
        )
        c, ph = base.get("C"), base.get("PH")
        if c is False:
            row.update(reverse=False, ready19=False)
        elif c is True:
            row["ready19"] = type(ph) is bool
            if row["ready19"]:
                row["reverse"] = not ph
        if type(base.get("M18")) is bool:
            try:
                path = paths.get(players._key(base))
                if path is not None and (move := _movement(base, path)) is not None:
                    row.update(drop19=move <= -0.02, delta_q19=move)
            except _BAD:
                pass  # Preserve C/PH and calibration if the path cannot be linked.
        try:
            cal = _calibrate(base, model)
            row["cal19"] = cal
            offer = base.get("intl_price")
            if cal is not None and _number(offer) and offer > 1:
                row["edge19"] = cal * offer - 1
        except _BAD:
            pass  # A malformed coefficient or offer cannot invalidate another test.
        out.append(row)
    return out
