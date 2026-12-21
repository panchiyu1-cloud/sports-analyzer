"""T-10 2.3: conditional run distributions, two halves at a time. No outcomes as inputs."""

from __future__ import annotations

from hashlib import blake2s

import numpy as np

VERSION = "2.3.0"
LEAGUES = ("MLB", "NPB", "CPBL", "KBO")
PATHS = 100_000
# Canceled first games whose second game retained its nine-inning limit.
SHORT = {"20240630LGNC0", "20250510HTSK0", "20250510LTKT0", "20250510NCOB0", "20250917SKNC0"}


def limit(league, year, game_id=""):
    if league not in LEAGUES or type(year) is not int or not 2024 <= year <= 2027:
        raise ValueError("Unknown competition or year")
    if league == "MLB":
        return 0
    if league == "KBO":
        if game_id and (game_id[-1] in "12" or game_id in SHORT):
            return 9
        return 12 if year == 2024 else 11
    return 12


def seed(key):
    """Stable stream per game and experiment, independent of ordering, OS and workers."""
    return int.from_bytes(
        blake2s(str(key).encode(), digest_size=8, person=b"T10v23").digest(), "big"
    )


def _prob(v, size=None):
    a = np.asarray(v, dtype=float)
    if (
        a.ndim != 1
        or not len(a)
        or (size is not None and len(a) != size)
        or not np.isfinite(a).all()
        or (a < 0).any()
        or abs(a.sum() - 1) > 1e-8
    ):
        raise ValueError("Invalid distribution")
    return a


def valid(fit):
    league, year = fit["league"], fit["year"]
    if (
        fit["version"] != VERSION
        or fit["through"] != year - 1
        or fit["cap"] != limit(league, year)
        or not fit["last"].startswith(str(year - 1) + "-")
        or fit["n"] < 100
        or len(fit["weights"]) != 2
        or len(fit["base"]) != 2
        or not all(1 <= v <= 10 for v in fit["base"])
    ):
        raise ValueError("Wrong model edition or season")
    _prob(fit["walk"], 4)
    _prob(fit["positive"])
    if not 0 < _prob(fit["extra"])[0] < 1:
        raise ValueError("Missing extra innings distribution")
    for weights in fit["weights"]:
        if not _prob(weights, 9).min() > 0:
            raise ValueError("Missing inning weight")


def numerics(fit, away, home):
    valid(fit)
    pos, extra = np.array(fit["positive"]), np.array(fit["extra"])
    e = pos @ np.arange(1, len(pos) + 1)
    cdfs = []
    for s, runs in enumerate((away, home)):
        if type(runs) not in (float, int) or not 1 <= runs <= 12:
            raise ValueError("Invalid expected runs")
        ps = np.minimum(0.98, runs * np.array(fit["weights"][s]) / e)
        # CDF cutoffs for zero and each possible positive total except the last.
        reg = 1 - ps[:, None] * np.cumsum(pos[::-1])[::-1]
        ep = min(0.98, (1 - extra[0]) * runs / fit["base"][s])
        cdfs.append([*reg, 1 - ep * np.cumsum(extra[:0:-1])[::-1] / (1 - extra[0])])
    return cdfs, np.cumsum(fit["walk"])[:-1]


def _sample(rng, cut, n):
    return np.searchsorted(cut, rng.random(n), side="right").astype(np.int16)


def _finish(rng, a, h, walk):
    # A crossing triggers a terminal play. Sample its final margin, not all
    # runs from the unplayed remainder of the inning (walk-off HR included).
    won = h > a
    if won.any():
        h[won] = a[won] + 1 + _sample(rng, walk, int(won.sum()))
    return int(won.sum())


def play(rng, n, cuts, walk, cap, poisson=None):
    """Keep regulation games separate from those still tied after each extra inning."""
    skipped = walkoffs = 0
    if poisson is None:
        a = np.zeros(n, dtype=np.int16)
        h = np.zeros_like(a)
        for inning in range(8):
            a += _sample(rng, cuts[0][inning], n)
            h += _sample(rng, cuts[1][inning], n)
        a += _sample(rng, cuts[0][8], n)
        due = np.flatnonzero(h <= a)
        skipped = n - len(due)
        bottom = h[due] + _sample(rng, cuts[1][8], len(due))
        walkoffs = _finish(rng, a[due], bottom, walk)
        h[due] = bottom
    else:
        a, h = (rng.poisson(mu, n).astype(np.int16) for mu in poisson)
    idx = np.flatnonzero(a == h)
    tied9 = len(idx)
    inning = 9
    while len(idx) and (not cap or inning < cap):
        inning += 1
        if inning > 100:
            raise ArithmeticError("Simulation did not terminate")
        x, y = (_sample(rng, c[9], len(idx)) for c in cuts)
        walkoffs += _finish(rng, x, y, walk)
        a[idx] += x
        h[idx] += y
        idx = idx[x == y]
    return a, h, skipped, walkoffs, tied9


def forecast(fit, away, home, key, game_id="", n=PATHS, *, baseline=False):
    """Absolute probabilities (not conditional on there being a winner)."""
    if type(n) is not int or not 1 <= n <= 1_000_000:
        raise ValueError("Bad simulation size")
    cuts, walk = numerics(fit, away, home)
    cap = limit(fit["league"], fit["year"], game_id)
    rng = np.random.default_rng(seed(("full/" if baseline else "half/") + str(key)))
    a, h, skip, wo, tie = play(rng, n, cuts, walk, cap, (away, home) if baseline else None)
    d = h - a
    return dict(
        n=n,
        cap=cap,
        home=float((d > 0).mean()),
        away=float((d < 0).mean()),
        draw=float((d == 0).mean()),
        home1=float((d == 1).mean()),
        away1=float((d == -1).mean()),
        one=float((np.abs(d) == 1).mean()),
        low=float(((a + h) <= 8).mean()),
        extras=tie / n if cap != 9 else 0.0,
        skip=skip / n,
        walk=wo / n,
        runs_a=float(a.mean()),
        runs_h=float(h.mean()),
    )


def view(p, side):
    if side not in ("away", "home"):
        raise ValueError("Missing side")
    loss = p["away1" if side == "home" else "home1"]
    return dict(win=p[side], loss1=loss, cover=min(1.0, p[side] + p["draw"] + loss))
