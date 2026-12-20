"""Sensitivity checks for the same thresholds. These do not select the model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import nbinom

from sports_analyzer.models.baseball15 import MIN_EDGE, design, team


def sensitivity(players: Path, folder: Path):
    data = pd.read_csv(folder / "scored.csv")
    held = data.loc[data.date >= "2024-01-01"].copy()
    params = json.loads((folder / "models.json").read_text())["2023"]
    keep = set(held.game_id)
    names = {}
    with players.open(encoding="utf8") as stream:
        for line in stream:
            g = json.loads(line)
            if g["game_id"] in keep:
                names[g["game_id"]] = g
    # Independent numerical integration of NB score probabilities, including the
    # empirical extra-inning outcomes. Used solely to gauge simulation noise.
    x, known = [], []
    for gid in held.game_id:
        g = names[gid]
        h, a = team(g["home"]), team(g["away"])
        x.append((design(h, a, True), design(a, h, False)))
        known.append(all(b["pa"] > 0 for s in ("home", "away") for b in g[s]["lineup"]))
    means = np.exp(np.array(x) @ np.array(params["beta"]))
    size = params["size"]
    hp, ap = [
        nbinom.pmf(np.arange(150)[None, :], size, size / (size + mu[:, None])) for mu in means.T
    ]
    draw = (hp * ap).sum(axis=1)

    def win(a, b, n):
        return (a[:, n:] * np.cumsum(b, axis=1)[:, :-n]).sum(axis=1)

    h2, h1, a1, a2 = params["extra"]
    hw = win(hp, ap, 1) + draw * (h2 + h1)
    aw = win(ap, hp, 1) + draw * (a2 + a1)
    if not np.allclose(hw + aw, 1):
        raise ValueError("Distribution does not sum to 1")
    fav = held.zone.eq("FAV")
    exact = np.where(
        held.side.eq("home"),
        np.where(fav, hw, 1 - win(ap, hp, 2) - a2 * draw),
        np.where(fav, aw, 1 - win(hp, ap, 2) - h2 * draw),
    )
    held["all_pa"] = known
    held["exact"] = exact
    held["test_mc"] = exact - held.fair >= MIN_EDGE
    held["delta"] = abs(held.prob - exact)
    held.to_csv(folder / "sensitivity.csv", index=False, encoding="utf-8-sig")
    output = {
        "n": len(held),
        "flips": int((held.mc != held.test_mc).sum()),
        "mae": held.delta.mean(),
        "max": held.delta.max(),
        "rows": [],
    }
    for zone in ["FAV", "DOG"]:
        eligible = held.zone.eq(zone)
        three = held.sp & held.pen & held.bat
        four = three & held.mc
        for rule, mask in [
            ("base", eligible),
            ("three", three),
            ("four", four),
            ("four_exact", three & held.test_mc),
            ("four_nonzero_pa", four & held.all_pa),
            ("four_12", four & held.strong.eq(1)),
            ("base_12", held.strong.eq(1)),
        ]:
            d = held[eligible & mask]
            output["rows"].append(
                dict(
                    zone=zone,
                    rule=rule,
                    n=len(d),
                    wins=int(d.hit.sum()),
                    hit=float(d.hit.mean()) if len(d) else None,
                    roi=float(d.roi.mean()) if len(d) else None,
                )
            )
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("players", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--publish", type=Path, help="Add the checks to the previously generated study JSON"
    )
    args = parser.parse_args()
    out = sensitivity(args.players, args.folder)
    (args.folder / "checks.json").write_text(
        json.dumps(out, allow_nan=False, indent=1) + "\n", encoding="utf8"
    )
    if args.publish:
        study = json.loads(args.publish.read_text(encoding="utf8"))
        prior = json.loads((args.folder / "study.json").read_text(encoding="utf8"))
        if study.get("meta") != prior["meta"] or out["n"] != study["n"]:
            raise ValueError("Checks do not match published data")
        study["checks"] = out
        args.publish.write_text(
            json.dumps(study, ensure_ascii=False, allow_nan=False, indent=1) + "\n", encoding="utf8"
        )
    print(out)
