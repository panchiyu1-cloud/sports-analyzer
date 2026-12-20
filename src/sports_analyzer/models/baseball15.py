"""MLB v1.5. Pure pregame features + a price-independent count model.

Training coefficients are frozen by scripts/backtest_v15.py. The simulation draws
a multinomial score histogram, which is equivalent to tabulating N independent
pairs of negative-binomial scores. No bookmaker forecast enters the score model.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

VERSION = "1.5.0"
DRAWS = 100_000
MIN_EDGE = 0.02
Row = dict[str, Any]


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("統計非有效整數")
    return value


def _hitter(b: Row) -> float:
    ab, h, doubles, triples, hr, bb, hbp, sf, pa = (
        _count(b.get(k)) for k in ("ab", "h", "b2", "b3", "hr", "bb", "hbp", "sf", "pa")
    )
    if not doubles + triples + hr <= h <= ab or ab + bb + hbp + sf > pa:
        raise ValueError("打擊統計矛盾")
    on_base = (h + bb + hbp + 32) / (ab + bb + hbp + sf + 100)
    slugging = (h + doubles + 2 * triples + 3 * hr + 36.9) / (ab + 90)
    return on_base + slugging


def team(t: Row) -> Row:
    pitcher, bats, pen = t.get("starter"), t.get("lineup"), t.get("pen_outs")
    if not pitcher or not pitcher.get("id"):
        raise ValueError("缺先發投手")
    if not bats or len(bats) != 9 or len({str(b["id"]) for b in bats if b.get("id")}) != 9:
        raise ValueError("九棒名單不完整或重複")
    if not pen or len(pen) != 3:
        raise ValueError("近三日牛棚紀錄不全")
    outs, er = _count(pitcher.get("outs")), _count(pitcher.get("er"))
    if outs < 9:
        raise ValueError("先發本季未滿 9 出局")
    if sum(_count(b.get("pa")) >= 10 for b in bats) < 7:
        raise ValueError("至少需 7 位打者各滿 10 打席")
    return dict(
        starter=pitcher.get("name") or str(pitcher["id"]),
        outs=outs,
        era=(27 * er + 120 * 4.25) / (outs + 120),
        ops=sum((1.12 - i * 0.03) * _hitter(b) for i, b in enumerate(bats)) / 9,
        lineup=[b.get("name") or str(b["id"]) for b in bats],
        pen_outs=pen,
        pen=round(sum(_count(n) * w for n, w in zip(pen, (1, 0.65, 0.35), strict=True)), 2),
    )


def design(batting: Row, defense: Row, home: bool) -> list[float]:
    """Log runs, independent of the market. Bound effects outside usual support."""
    return [
        1.0,
        float(home),
        max(-3, min(3, (batting["ops"] - 0.73) * 20)),
        max(-3, min(4, defense["era"] - 4.25)),
        max(-2, min(4, (defense["pen"] - 22) / 12)),
    ]


def _mass(mu: float, size: float) -> np.ndarray:
    """NB2 distribution by recurrence. Fold the negligible 80+ tail into 80."""
    p = size / (size + mu)
    probs = [p**size]
    for k in range(1, 80):
        probs.append(probs[-1] * (k - 1 + size) * (1 - p) / k)
    probs.append(max(0, 1 - sum(probs)))
    return np.array(probs) / sum(probs)


def simulate(home: Row, away: Row, coeff: Row, *, seed: int = 150) -> Row:
    """Common fixed pseudo-random stream for reproducible A/B window comparisons."""
    if coeff["version"] != VERSION:
        raise ValueError("模型版本不符")
    beta, size = np.array(coeff["beta"]), float(coeff["size"])
    means = np.exp(np.array([design(home, away, True), design(away, home, False)]) @ beta)
    if (
        not np.all(np.isfinite(means))
        or not 1 <= size <= 100
        or not np.all((means >= 1) & (means <= 12))
    ):
        raise ValueError("模型輸出超出適用範圍")
    rng = np.random.default_rng(seed)
    joint = np.outer(_mass(means[0], size), _mass(means[1], size))
    tab = rng.multinomial(DRAWS, joint.ravel()).reshape(joint.shape)
    tied = int(np.trace(tab))
    # Historical extra-inning margins are grouped by settlement, not by raw runs.
    h2, h1, a1, a2 = rng.multinomial(tied, coeff["extra"])
    hw = int(np.tril(tab, -1).sum() + h1 + h2)
    hc = int(np.tril(tab, -2).sum() + h2)
    ac = int(np.triu(tab, 2).sum() + a2)
    return dict(
        home=dict(home, runs=round(float(means[0]), 4)),
        away=dict(away, runs=round(float(means[1]), 4)),
        home_win=hw / DRAWS,
        away_win=(DRAWS - hw) / DRAWS,
        home_cover=hc / DRAWS,
        away_cover=ac / DRAWS,
        extra_rate=tied / DRAWS,
        one_run=(DRAWS - hc - ac) / DRAWS,
        draws=DRAWS,
        seed=int(seed),
        trained_through=coeff["through"],
    )


def signals(model: Row, side: str, zone: str, fair: float) -> Row:
    if side not in ("home", "away") or zone not in ("FAV", "DOG") or not 0 < fair < 1:
        raise ValueError("缺有效方向或機率")
    other = "home" if side == "away" else "away"
    picked, opponent = model[side], model[other]
    prob = model[side + "_win"] if zone == "FAV" else 1 - model[other + "_cover"]
    return dict(
        sp=picked["era"] < opponent["era"],
        pen=picked["pen"] < opponent["pen"],
        bat=picked["ops"] > opponent["ops"] + 1e-12,
        mc=prob - fair >= MIN_EDGE - 1e-12,
        prob=round(prob, 5),
        edge=round(prob - fair, 8),
        mc_se=math.sqrt(prob * (1 - prob) / DRAWS),
    )
