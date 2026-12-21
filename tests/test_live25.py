"""Verify the v2.5 dashboard uses a pregame lock even after a result is posted."""

from copy import deepcopy

import pytest

from sports_analyzer.analysis import t10_v24, t10_v25
from tests.test_live24 import snapshots as locked_data
from tests.test_study23 import read


@pytest.fixture(scope="module")
def locked(tmp_path_factory):
    data = locked_data.__wrapped__(tmp_path_factory)
    m = read("t25_model")
    records = {}
    for side, (row, lock, bases, models) in data.items():
        [current] = t10_v24.dashboard([row], [lock], bases, models)
        assert current["forecast24"]
        records[side] = (current, lock, m)
    return records


def test_only_locked_away_games(locked):
    a, lock, m = locked["away"]
    h, _, _ = locked["home"]
    before = deepcopy(locked)
    [r] = t10_v25.dashboard(
        [h, a, dict(a, zone="FAV"), dict(a, A=False), dict(a, kickoff_utc=None)], [lock], m
    )
    assert locked == before and a.items() <= r.items()
    p = r["forecast25"]
    assert p and not r["why25"]
    assert 0 < p["cover"] < 1 and p["edge"] == pytest.approx(p["cover"] * a["intl_price"] - 1)
    assert p["low"] == a["forecast22"]["low"]
    assert p["cLow"] == (a["C"] and p["low"])
    assert p["intersection"] == (p["low"] and a["agree24"])
    assert p["priced"] == (a["C"] and p["edge"] >= 0.03)


@pytest.mark.parametrize(
    "issue",
    [
        "duplicate",
        "missing",
        "model",
        "future",
        "venue",
        "wrong",
        "wrong20",
        "mismatch",
        "badscale",
    ],
)
def test_fail_closed(locked, issue):
    a, lock, m = deepcopy(locked["away"])
    locks = [lock]
    if issue == "duplicate":
        locks.append(lock)
    if issue == "missing":
        locks = []
    if issue == "model":
        m["role"] = "full"
    if issue == "future":
        m["last"] = "2027-04-02"
    if issue == "venue":
        lock["side"] = "home"
    if issue == "wrong":
        a["agree24"] = not a["agree24"]
    if issue == "wrong20":
        a["signal20"] = not a["signal20"]
    if issue == "mismatch":
        a["forecast22"]["total"] += 1
    if issue == "badscale":
        m["sd"][1] = 0
    [r] = t10_v25.dashboard([a], locks, m)
    assert r["forecast25"] is None and r["why25"]


def test_no_results_as_predictors_and_no_false_negatives(locked):
    a, v, m = locked["away"]
    good, waiting, bad, missing = t10_v25.dashboard(
        [
            a,
            dict(a, actual20=None, score=None, hit=None),
            dict(a, hit=not a["hit"]),
            dict(a, forecast24=None, agree24=None, intl_price=None),
        ],
        [v],
        m,
    )
    assert good["forecast25"] == waiting["forecast25"] == bad["forecast25"]
    assert waiting["actual20"] is None and bad["actual20"] is None
    assert missing["forecast25"]["cover"] == good["forecast25"]["cover"]
    for field in ("intersection", "priced", "edge"):
        assert missing["forecast25"][field] is None
