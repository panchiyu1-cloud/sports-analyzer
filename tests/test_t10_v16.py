"""Exercise the full T-10 journal chain with controlled pregame clocks."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer import pipeline
from sports_analyzer.analysis import t10_v14 as market
from sports_analyzer.analysis import t10_v15 as old
from sports_analyzer.analysis import t10_v16 as tracker
from sports_analyzer.config import DATA_DIR
from sports_analyzer.models.baseball16 import predict
from sports_analyzer.render.site import Site, render_page
from tests.test_t10_v14 import END, SCORE, START, A, B, game
from tests.test_t10_v15 import raw

M = json.loads((DATA_DIR / "mlb16_model.json").read_text())
PITCH = dict(
    home_fip=3,
    away_fip=4,
    home_xfip=3.5,
    away_xfip=3.6,
    home_kbb=0.2,
    away_kbb=0.17,
    home_pen_load=12,
    away_pen_load=17,
    as_of="2026-07-17",
    gaps=[],
)
BATS = dict(
    home_split_ops=0.77,
    away_split_ops=0.73,
    home_long_ops=0.76,
    away_long_ops=0.75,
    park_factor=0.98,
    split_through="2026-07-17",
    home_split_n=9,
    away_split_n=8,
    reasons=[],
)


def simulate(folder, t, *, bats=BATS, pitch=PITCH, venue=999, delay=0, tw=True, offer=1.53):
    r = raw(t)
    r["home"]["team_id"] = 1
    r["away"]["team_id"] = 2
    r["venue_id"] = venue
    c = game(t)
    if not tw:
        c.pop("tw")
    c["market"]["h2h"]["home"].update(book="test", best=offer)
    with (
        patch.object(pipeline, "SNAPSHOT_DIR", folder),
        patch.object(pipeline, "datetime") as clock,
        patch.object(old, "_now", return_value=t),
        patch.object(tracker, "_now", side_effect=[t, t + timedelta(seconds=delay)]),
        patch.object(old.players15, "fetch_players", return_value={"800": r}),
        patch.object(tracker.arms16, "arms", return_value=pitch) as arm,
        patch.object(tracker.bats16, "bats", return_value=bats),
    ):
        clock.now.return_value = t
        pipeline._write_snapshot(t.date(), "mlb", {"games": [c]})
        return arm.call_count


def rows(folder, now=END):
    v = market.dashboard(market.read(folder), [SCORE], now)
    return tracker.dashboard(folder, v, old.dashboard(folder, v, now), now)


def test_forecast_locked_not_replaced_and_scored(tmp_path):
    assert simulate(tmp_path, A) == 1
    assert simulate(tmp_path, A) == 0 and not rows(tmp_path)
    simulate(tmp_path, B)
    assert "hit" not in rows(tmp_path, B)[0]
    simulate(tmp_path, B + timedelta(seconds=15), offer=1.99)
    r = rows(tmp_path)[0]
    assert r["A"] and r["C"] and r["D"] and r["E"] and r["hit"]
    assert type(r["B"]) is bool
    assert r["intl_price"] == 1.53 and r["tw_price"] == 1.48
    assert r["prob"] == pytest.approx(predict({**PITCH, **BATS}, "home", "FAV", 0.72, M)["prob"])
    assert len(list(tracker._load(tmp_path, END))) == 3
    page = render_page(Site(END, None, None, [], t16_games=[r]), "t10")
    for text in ("五組追蹤", "v1.7", "v1.5 模型", "T-10", "延伸回測", "1.53"):
        assert text in page


@pytest.mark.parametrize(
    "opts",
    [{"delay": 61}, {"venue": 111}, {"pitch": dict(PITCH, as_of="2026-07-18")}, {"pitch": {}}],
)
def test_no_leakage_no_erase(tmp_path, opts):
    simulate(tmp_path, A, **opts)
    simulate(tmp_path, B)
    x = rows(tmp_path)[0]
    assert x["A"] and x["hit"] and isinstance(x["B"], bool)
    assert x["C"] is x["D"] is x["E"] is None and x["reasons"]


def test_unknown_hand_keeps_pitching_only(tmp_path):
    simulate(tmp_path, A, bats=dict(BATS, home_split_n=5))
    simulate(tmp_path, B, tw=False, offer=None)
    x = rows(tmp_path)[0]
    assert x["C"] and x["D"] is x["E"] is None
    assert "tw_price" not in x and "intl_price" not in x
    assert x["hit"]


def test_sign_and_model_inputs():
    a = predict({**PITCH, **BATS}, "away", "DOG", 0.63, M)
    assert not a["C"] and not a["D"] and a["fip"] == -1 and a["pen"] == -5
    assert 0 < a["prob"] < 1
    b = predict({**PITCH, **BATS, "park_factor": None}, "home", "DOG", 0.63, M)
    assert b["D"] and b["E"] is None
    with pytest.raises(ValueError):
        predict({**PITCH, **BATS}, "home", "DOG", 0.63, dict(M, through=2025))


def test_international_price_is_the_target_not_devig():
    c = game(A)
    c["market"]["h2h"] = {"home": {"fair": 0.52}, "away": {"fair": 0.48}}
    c["market"]["spread"] = {
        "home": {"fair": 0.36},
        "away": {"fair": 0.64, "best": 1.5, "book": "book"},
        "line": -1.5,
    }
    o = market.observe(c, A)
    assert o["zone"] == "DOG" and o["intl_price"] == 1.5
    assert 1 / o["intl_price"] != 1 - o["c"]
    assert not market.observe(c, START)
