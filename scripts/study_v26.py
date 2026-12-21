"""Rebuild the frozen aggregate dashboard from the five verified study summaries."""

import argparse
import hashlib
import json
import math
from pathlib import Path

# Pin canonical aggregate payloads. Never publish a row file or an unreviewed summary.
DIGESTS = {
    "protocol": "6816e417488aaaff9874615b18ee3aaaaf7ca4a3baf962ee9c3e186e2a03462c",
    "risk": "2a0daa040b7a6c6b93d2887adedb8b7deeaa0b4e49a78719dc56e8e796a7cafa",
    "line": "a39bd0b69c5d4a278413ad5fbfae815c74d91c898722c60dc15571dfadb23516",
    "late": "9fdfaa0eb0a3060569937ae18048a4afe0d827e7edde7356e2fbf8fc5eb189e5",
    "relief": "8b099a75097d5e14967ee29745780bb1087f5b3a4c70e6e4165fdf2c7bd9b3e1",
    "leagues": "4e2f9d3f17647eec96a907497b37e8ff85b72e9ccb1c58202f5cfc2d7783d90f",
}


def assemble(root: Path) -> dict:
    out = {"version": "2.6.0"}
    for key, digest in DIGESTS.items():
        path = "risk/protocol.json" if key == "protocol" else f"{key}/summary.json"
        d = json.loads((root / path).read_text(encoding="utf-8-sig"))
        payload = json.dumps(d, sort_keys=True, allow_nan=False).encode()
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError(f"Unexpected v2.6 aggregate in {key}")
        out[key] = d
    for period, summary in out["risk"].items():
        for side in ("low", "high"):
            arm = summary[side]
            play = out["late"][period][side]
            price = out["line"][period][side]["all"]
            if any(arm[k] != play[k] or arm[k] != price[k] for k in ("hit", "n", "win", "loss1")):
                raise ValueError(f"Different samples for {period} {side}")
            if not math.isclose(arm["net"], price["net"], abs_tol=1e-9):
                raise ValueError("Settlement mismatch")
            for item in play["innings"].values():
                if item["kept"] + item["recovered"] != arm["hit"]:
                    raise ValueError("Inconsistent inning path")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    content = json.dumps(assemble(args.source), separators=(",", ":"), allow_nan=False)
    args.output.write_text(content + "\n", encoding="utf-8")
