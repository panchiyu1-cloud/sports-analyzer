"""Validate source identity and timing independently of v1.4 signal selection."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from sports_analyzer.analysis import flow18, t10_v14, taiwan
from sports_analyzer.analysis.football import market_view
from sports_analyzer.config import ModelConfig
from sports_analyzer.fetch.odds import BookOdds, OddsEvent, SpreadLine
from sports_analyzer.fetch.taiwan import TwGame, TwMarket, TwSelection
from sports_analyzer.models.market import devig

START = datetime(2026, 7, 19, 0, 8, tzinfo=UTC)
EARLY, HALF, A, B = [START - timedelta(minutes=t) for t in (60, 30, 11, 8)]
HOME, AWAY = "Cincinnati Reds", "Pittsburgh Pirates"


def game(at, books=("fanduel", "draftkings"), *, tw=False, draw=False, flip=False):
    stamp = at.isoformat()
    lines = (SpreadLine(1.5, 1.7, 2.1),) if flip else (SpreadLine(-1.5, 2.1, 1.7),)
    ml = {"home": 2.45, "away": 1.55} if flip else {"home": 1.55, "away": 2.45}
    event = OddsEvent(
        "game",
        "baseball_mlb",
        START,
        HOME,
        AWAY,
        tuple(BookOdds(name, ml, lines, updated=dict(h2h=stamp, spreads=stamp)) for name in books),
        fetched_at=at,
    )
    card = dict(
        sport="mlb",
        home_key=event.home_key,
        away_key=event.away_key,
        game_pk=901,
        kickoff_utc=START.isoformat(),
        home=HOME,
        away=AWAY,
        status="Scheduled",
        market=market_view(event, "power"),
    )
    if tw:
        local = upload(at, draw)
        card["tw"] = taiwan.compare(card, local, at, ModelConfig())
    return card


def upload(at, draw=False):
    h = (TwSelection(HOME, "home", 2.4), TwSelection(AWAY, "away", 1.5))
    if draw:
        h += (TwSelection("和", "draw", 12),)
    r = (TwSelection(HOME, "home", 1.8, 1.5), TwSelection(AWAY, "away", 2.0, -1.5))
    return TwGame(
        "tw01",
        "1",
        "紅人",
        "海盜",
        START,
        "mlb",
        (
            TwMarket("不讓分", "h2h", "1", h, at),
            TwMarket("讓分", "spread", "2", r, at, line=1.5),
        ),
    )


def raw(card):
    return card["market"]["v18"]["offers"][-1]


def test_independent_raw_market_paths_and_first_lock(tmp_path):
    day = tmp_path / "2026-07-19"
    for i, at in enumerate((EARLY, HALF, A, B, B + timedelta(seconds=20))):
        card = game(at, tw=True)
        if i >= 1:
            raw(card)["h2h"]["home"] = 1.5
        if i >= 2:
            raw(card)["lines"][0][1] = 2.5
        if i == 4:
            raw(card)["h2h"]["home"] = 1.4
        initial = t10_v14.observe(card, at)
        flow18.capture(day, [card], at)
        flow18.capture(day, [card], at + timedelta(seconds=1))
        assert t10_v14.observe(card, at) == initial
    lines = (day / flow18.JOURNAL).read_text().splitlines()
    assert len(lines) == 10
    assert json.loads(lines[0])["ml"] == [1.55, 2.45]
    intl, tw = flow18.dashboard(tmp_path, {}, START)
    assert intl["complete"] and tw["complete"]
    assert intl["local"] == "2026/07/19 08:08"
    assert intl["reference_team"] == HOME and tw["reference_team"] == AWAY
    assert intl["book"] == "draftkings" and tw["book"] == "台灣運彩"
    tick = intl["ticks"]["B"]
    assert tick["ml"] == [1.5, 2.45] and tick["rl"] == [2.5, 1.7]
    assert tick["ml_updated"] == tick["rl_updated"] == tick["at"] == B.isoformat()
    assert tick["p"] == pytest.approx(2.45 / 3.95)
    assert tick["c"] == pytest.approx(1.7 / 4.2)
    assert tick["g"] == pytest.approx(tick["p"] - tick["q"])
    assert tick["power"]["p"] == pytest.approx(devig(tick["ml"])[0])
    assert tw["ticks"]["B"]["fav"] == "away"
    assert intl["moves"]["60-30"]["driver"] == "ML_DRIVEN"
    assert intl["moves"]["30-A"]["driver"] == "RL_DRIVEN"
    assert intl["moves"]["A-B"]["driver"] == "NO_OBSERVED_CHANGE"
    for move in intl["moves"].values():
        assert move["dg"] == pytest.approx(move["dp"] + move["dc"])
        assert move["dc"] == -move["dq"]
    assert set(flow18.dashboard(tmp_path, {}, HALF)[0]["ticks"]) == {"60", "30"}


def test_same_taipei_slate_never_switches_book_or_merges_missing_source(tmp_path):
    day = tmp_path / "2026-07-18"
    flow18.capture(day, [game(EARLY, ("fanduel",))], EARLY)
    other = game(HALF, ("draftkings",))
    flow18.capture(tmp_path / "2026-07-19", [other, dict(other, game_pk=902)], HALF)
    flow18.capture(day, [game(A)], A)
    intl, tw, later, _ = flow18.dashboard(tmp_path, {}, START)
    assert intl["book"] == later["book"] == "fanduel"
    assert set(intl["ticks"]) == {"60", "A"}
    assert not later["ticks"] and later["game_pk"] == "902"
    assert "不換莊" in "".join(intl["reasons"])
    assert not tw["ticks"] and not tw["complete"]


def test_a_b_need_120_seconds_by_both_clocks_and_replay_cannot_fix_spacing(tmp_path):
    seen = START - timedelta(minutes=10)
    early_b = START - timedelta(minutes=9)
    flow18.capture(tmp_path, [game(A)], seen)
    flow18.capture(tmp_path, [game(early_b)], early_b)
    flow18.capture(tmp_path, [game(early_b)], B)
    row = flow18.dashboard(tmp_path, {}, B)[0]
    assert set(row["ticks"]) == {"A"}
    assert "120 秒" in "".join(row["reasons"])
    flow18.capture(tmp_path, [game(B)], B)
    assert "A-B" in flow18.dashboard(tmp_path, {}, B)[0]["moves"]


@pytest.mark.parametrize("change", ["flip", "line", "id", "transient"])
def test_no_delta_across_intervening_discontinuity(tmp_path, change):
    flow18.capture(tmp_path, [game(HALF)], HALF)
    card = game(A, flip=change == "flip")
    if change == "line":
        raw(card)["lines"][0][0] = -2.5
    if change == "id":
        card["market"]["v18"]["id"] = "other"
    flow18.capture(tmp_path, [card], A)
    if change == "transient":
        after = A + timedelta(seconds=15)
        flow18.capture(tmp_path, [game(after, flip=True)], after)
    flow18.capture(tmp_path, [game(B)], B)
    row = flow18.dashboard(tmp_path, {}, START)[0]
    assert "30-B" not in row["moves"] and "A-B" not in row["moves"]
    assert not row["complete"]


def test_hidden_draw_no_legacy_reconstruction_and_no_postgame_replay(tmp_path):
    card = game(A, tw=True, draw=True)
    assert "draw" not in card["tw"]["h2h"]
    card["market"].pop("v18")
    flow18.capture(tmp_path, [card], A)
    flow18.capture(tmp_path, [game(B, tw=True)], START)
    intl, tw = flow18.dashboard(tmp_path, {}, START)
    assert not intl["ticks"] and not tw["ticks"]
    assert "三方盤" in "".join(tw["reasons"])


@pytest.mark.parametrize(
    "error",
    [
        "stale",
        "skew",
        "future",
        "missing",
        "identity",
        "sides",
        "tie",
        "three",
        "odds",
        "impossible",
    ],
)
def test_bad_sources_are_separate_from_good_tw(tmp_path, error):
    card = game(A, tw=True)
    q = raw(card)
    if error == "stale":
        card["market"]["v14"]["stale"] = True
    elif error == "skew":
        q["ml_updated"] = (A - timedelta(seconds=61)).isoformat()
    elif error == "future":
        q["rl_updated"] = B.isoformat()
    elif error == "missing":
        q["ml_updated"] = None
    elif error == "identity":
        card["market"]["v14"]["scheduled"] = B.isoformat()
    elif error == "sides":
        q["lines"][0][0] = 1.5
    elif error == "tie":
        q["h2h"]["away"] = 1.55
    elif error == "three":
        q["h2h"]["draw"] = 4.1
    elif error == "odds":
        q["h2h"]["home"] = float("nan")
    else:
        q["lines"][0][1:] = [1.1, 6.5]
    # One book only. An invalid first quote is never replaced with consensus.
    card["market"]["v18"]["offers"] = [q]
    flow18.capture(tmp_path, [card], A)
    intl, tw = flow18.dashboard(tmp_path, {}, B)
    assert not intl["ticks"] and tw["ticks"]["A"]["at"] == A.isoformat()


def test_outside_windows_stale_replay_and_unchanged_update_times(tmp_path):
    assert [flow18._phase(t) for t in (3901, 3900, 3300, 3299, 2101, 2100, 1500, 1499)] == [
        "",
        "60",
        "60",
        "",
        "",
        "30",
        "30",
        "",
    ]
    flow18.capture(tmp_path, [game(EARLY)], HALF)
    flow18.capture(tmp_path, [game(A)], A)
    card = game(B)
    raw(card).update(ml_updated=A.isoformat(), rl_updated=A.isoformat())
    flow18.capture(tmp_path, [card], B)
    intl = flow18.dashboard(tmp_path, {}, START)[0]
    assert set(intl["ticks"]) == {"A", "B"}
    assert intl["moves"]["A-B"]["stability"] == "UNKNOWN"
    assert intl["moves"]["A-B"]["driver"] == "NO_OBSERVED_CHANGE"


def test_cancellation_and_new_start_do_not_borrow_old_prices(tmp_path):
    flow18.capture(tmp_path, [game(A)], A)
    flow18.capture(tmp_path, [dict(game(B), status="Postponed")], B)
    assert "A" in flow18.dashboard(tmp_path, {}, A)[0]["ticks"]
    assert not flow18.dashboard(tmp_path, {}, START)[0]["ticks"]
    rescheduled = game(B)
    new = START + timedelta(minutes=1)
    rescheduled["kickoff_utc"] = new.isoformat()
    rescheduled["market"]["v14"]["scheduled"] = new.isoformat()
    flow18.capture(tmp_path, [rescheduled], B)
    intl = flow18.dashboard(tmp_path, {}, START)[0]
    assert set(intl["ticks"]) == {"B"} and not intl["moves"]
    official = dict(rows=[dict(rescheduled, reason="同編號已改期，舊場次排除")])
    assert not flow18.dashboard(tmp_path, official, START)[0]["ticks"]


def test_no_international_market_preserves_upload_only_for_flow(tmp_path):
    card = dict(game(A), market=None)
    for at in (A, B):
        report = taiwan.annotate([card], [upload(at)], at, ModelConfig())
        assert card["tw"] is None and not report["matched"]
        assert not t10_v14.observe(card, at)["synced"]
        flow18.capture(tmp_path, [card], at)
    intl, tw = flow18.dashboard(tmp_path, {}, START)
    assert not intl["ticks"] and "A-B" in tw["moves"]
    assert tw["ticks"]["B"]["event_id"] == "tw01"
    for wrong in (
        dict(game(A), market=None, home_key="unknown"),
        dict(game(A), market=None, kickoff_utc=(START + timedelta(seconds=1)).isoformat()),
        dict(game(A), market=None, sport="football"),
    ):
        taiwan.annotate([wrong], [upload(A)], A, ModelConfig())
        assert "v18_tw" not in wrong


def test_preload_reference_remains_frozen_after_flip(tmp_path):
    flow18.capture(tmp_path, [game(EARLY)], EARLY)
    for at in (HALF, A, B):
        flow18.capture(tmp_path, [game(at, flip=True)], at)
    intl = flow18.dashboard(tmp_path, {}, START)[0]
    assert intl["reference_team"] == HOME
    assert not intl["moves"] and not intl["complete"]
