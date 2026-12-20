"""Boundary checks on the published replay and independent v1.6 handoff."""

import json

from sports_analyzer.config import DATA_DIR


def test_accounting_and_sample_integrity():
    s = json.loads((DATA_DIR / "mlb16_study.json").read_text(encoding="utf-8"))
    assert s["games"] == 3009 == sum(s["status"].values())
    assert (s["matched"], s["direction"], s["omitted"]) == (2930, 1418, 56)
    d = s["periods"]
    for section in d.values():
        for key, group in section.items():
            a, b, c, f, e, bc, bonly, conly, neither = group["rows"]
            assert a["n"] >= c["available"] >= c["n"] >= f["n"]
            assert e["n"] <= e["available"] <= a["n"]
            assert b["n"] == bc["n"] + bonly["n"]
            assert c["n"] == bc["n"] + conly["n"]
            assert bc["available"] == sum(x["n"] for x in (bc, bonly, conly, neither))
            if key == "FAV140":
                assert a["n"] <= section["FAV"]["rows"][0]["n"]
            for r in group["rows"]:
                if r["n"]:
                    assert r["hit"] == r["wins"] / r["n"]
                    assert abs(r["roi"] - r["net"] / r["n"]) < 1e-10
                else:
                    assert "roi" not in r and "hit" not in r
    assert (
        sum(d[y][z]["rows"][0]["n"] for y in ("2025", "2026all") for z in ("DOG", "FAV"))
        == s["direction"]
    )
    assert (
        sum(d["2026all"][z]["rows"][0]["n"] - d["2026"][z]["rows"][0]["n"] for z in ("DOG", "FAV"))
        == s["omitted"]
    )
    assert [d[k]["DOG"]["rows"][2]["wins"] for k in ("early", "prior", "2025", "2026")] == [
        205,
        206,
        13,
        63,
    ]
    assert d["2026"]["FAV"]["rows"][1]["n"] == 0
