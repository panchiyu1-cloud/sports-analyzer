"""T-10 v2.4. A pregame-only half-inning simulator with irreversible pitching changes."""

from __future__ import annotations

import math

import numpy as np

from . import innings23 as old

VERSION = "2.4.0"
PATHS = 50_000
ROLES = ("home", "away")
HEADS = ("win", "loss", "win1", "draw")


def validate(sim, fit):
    if (
        sim["version"] != VERSION
        or sim["league"] != fit["league"]
        or sim["year"] != fit["year"]
        or sim["through"] != fit["year"] - 1
        or not str(sim["last"]).startswith(str(sim["through"]) + "-")
        or sim["n"] < 100
    ):
        raise ValueError("Misaligned pitching model")
    exit_p = np.asarray(sim["exit"], float)
    lob = np.asarray(sim["lob"], float)
    if exit_p.shape != (9, 4, 3, 3) or lob.shape != (4, 4):
        raise ValueError("Invalid transition dimensions")
    for p in (exit_p, lob):
        if not np.isfinite(p).all() or p.min() < 0 or np.max(abs(p.sum(axis=-1) - 1)) > 1e-8:
            raise ValueError("Invalid transition probability")
    for k, n in (("norm", 9), ("tto", 3), ("pen", 2)):
        if len(sim[k]) != n or not all(0.1 < x < 4 for x in sim[k]):
            raise ValueError("Invalid run multiplier")
    return exit_p, lob


def forecast(sim, fit, away, home, key, gid="", n=PATHS):
    """State at start of half = batters faced, prior runs and whether the starter is still in."""
    if type(n) is not int or not 1 <= n <= 1_000_000:
        raise ValueError("Invalid number of paths")
    hazard, lob = validate(sim, fit)
    cuts, walk = old.numerics(fit, away, home)
    cap = old.limit(fit["league"], fit["year"], gid)
    rng = np.random.default_rng(old.seed("pitch24/" + str(key)))
    # State 12 means relief. The other 12 states combine the starting BF and run bands.
    grid = np.concatenate(
        [hazard.reshape(9, 12, 3), np.tile([[[1.0, 0.0, 0.0]]], (9, 1, 1))], axis=1
    )
    switch = np.cumsum(grid, axis=-1)
    sp = np.r_[np.repeat(sim["tto"], 3), [sim["tto"][2]] * 3, 1.0]
    relief = np.repeat(sim["pen"], [6, 3])[:, None]
    # For each half, intensity relative to the historical mix for that inning.
    rate = (
        np.stack([relief + 0 * sp, (sp + relief) / 2, sp + 0 * relief], axis=2)
        / np.array(sim["norm"])[:, None, None]
    )
    pos = np.asarray(fit["positive"])
    pos_cdf = np.cumsum(pos)[:-1]
    expected = pos @ np.arange(1, len(pos) + 1)
    lob_cdf = np.cumsum(lob, axis=1)[:, :3]
    counts = {}

    def bat(side, mu, idx):
        total = np.zeros(n, dtype=np.int16)
        bf = np.zeros_like(total)
        active = np.ones(n, bool)
        due = np.ones(n, bool)
        prefix = "home" if side == 0 else "away"  # defensive side
        for j in range(9):
            if j == 8 and side == 1:
                due = idx >= total
            state = np.minimum(bf // 9, 3) * 3 + np.minimum(total // 2, 2)
            state[~active] = 12
            u = rng.random(n)
            status = (u >= switch[j, :, 0][state]).astype(np.int8)
            status += u >= switch[j, :, 1][state]
            p = np.minimum(
                0.98, rate[j, state, status] * float(mu * fit["weights"][side][j] / expected)
            )
            scored = rng.random(n) < p
            runs = np.zeros_like(total)
            runs[scored] = 1 + old._sample(rng, pos_cdf, int(scored.sum()))
            # The PA proxy advances the lineup. This loop never consults the actual starter exit.
            c = np.minimum(runs, 3)
            u = rng.random(n)
            left = (u >= lob_cdf[:, 0][c]).astype(np.int16)
            left += u >= lob_cdf[:, 1][c]
            left += u >= lob_cdf[:, 2][c]
            bf += np.where(status == 2, 3 + runs + left, status * 2) * due
            active = status == 2
            if j == 4:
                counts[prefix + "_early"] = float((~active).mean())
            if j == 8 and side == 1:
                runs[~due] = 0
                counts["skip"] = 1 - float(due.mean())
            total += runs
        counts[prefix + "_third"] = float((bf >= 19).mean())
        return total, due

    a, _ = bat(0, away, None)
    h, due = bat(1, home, a)
    # Save the pre-bottom state so an unplayed half never triggers a walk-off.
    x = h[due]
    wo = old._finish(rng, a[due], x, walk)
    h[due] = x
    tied = np.flatnonzero(a == h)
    extras = len(tied) if cap != 9 else 0
    inning = 9
    while len(tied) and (not cap or inning < cap):
        inning += 1
        if inning > 100:
            raise ArithmeticError("Unresolved game")
        x, y = (old._sample(rng, t[9], len(tied)) for t in cuts)
        wo += old._finish(rng, x, y, walk)
        a[tied] += x
        h[tied] += y
        tied = tied[x == y]
    d = h - a
    return dict(
        home=float((d > 0).mean()),
        away=float((d < 0).mean()),
        draw=float((d == 0).mean()),
        home1=float((d == 1).mean()),
        away1=float((d == -1).mean()),
        n=n,
        low=float(((a + h) <= 8).mean()),
        walk=wo / n,
        extras=extras / n,
        **counts,
    )


def vector(p, side):
    if side not in ROLES:
        raise ValueError("Invalid focus side")
    opp = "away" if side == "home" else "home"
    w, lost, d, x, y = (p[k] for k in (side, opp, "draw", side + "1", opp + "1"))
    if not (
        0 <= x <= w <= 1 and 0 <= y <= lost <= 1 and 0 <= d <= 1 and abs(w + lost + d - 1) < 1e-8
    ):
        raise ValueError("Incoherent outcome mass")
    return dict(win=w, draw=d, loss1=y, win1=x, cover=min(1.0, w + d + y), one=x + y)


def adjusted(p, coef):
    a, b = coef
    if not math.isfinite(a + b) or not 0 <= p <= 1 or not 0 <= b <= 4:
        raise ValueError("Invalid calibration")
    x = min(0.999999, max(0.000001, p))
    return 1 / (1 + math.exp(-a - b * math.log(x / (1 - x))))


def calibrate(v, cal):
    """Calibrate conditional heads and recombine without invalid or overlapping margins."""
    w, d = v["win"], v["draw"]
    lost = max(0.0, 1 - w - d)
    if not (
        0 <= w <= 1
        and 0 <= d < 1
        and w + d <= 1 + 1e-9
        and 0 <= v["win1"] <= w + 1e-9
        and 0 <= v["loss1"] <= lost + 1e-9
    ):
        raise ValueError("Invalid input mass")
    draw = adjusted(d, cal["draw"]) if d else 0.0
    win = (1 - draw) * adjusted(min(1, w / (1 - d)), cal["win"])
    win1 = win * adjusted(min(1, v["win1"] / w) if w else 0.5, cal["win1"])
    loss1 = max(0.0, 1 - draw - win) * adjusted(
        min(1, v["loss1"] / lost) if lost else 0.5, cal["loss"]
    )
    return dict(
        win=win,
        draw=draw,
        win1=win1,
        loss1=loss1,
        cover=min(1.0, win + draw + loss1),
        one=win1 + loss1,
    )
