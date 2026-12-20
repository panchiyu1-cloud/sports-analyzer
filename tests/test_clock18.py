"""Early MLB sampling uses the existing gate and two-market purchase only."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer import budget, pipeline
from sports_analyzer import t10_clock as clock
from tests import test_t10_clock as fixtures
from tests.test_t10_clock import EARLY, START


@pytest.fixture
def rig():
    f = fixtures.ClockTests()
    f.setUp()
    try:
        yield f
    finally:
        f.doCleanups()


def at_slot(f, slot):
    instant = START - timedelta(minutes=slot)
    f.now.return_value = instant
    updates = dict.fromkeys(("h2h", "spreads"), instant.isoformat())
    f.event = replace(
        f.event, fetched_at=instant, books=(replace(f.event.books[0], updated=updates),)
    )
    f.odds.odds.return_value = [f.event]
    return instant


def fund(f, remaining=500):
    budget.save(f.budget, budget.BudgetState(f.today.isoformat(), 500 - remaining, remaining))


def add_game(f, kickoff):
    game = replace(f.game, game_pk=2, game_date=kickoff, home="Tigers", away="Marlins")
    event = replace(f.event, id="g2", home=game.home, away=game.away, commence_time=kickoff)
    card = pipeline.build_mlb_cards([game], [], clock.MODEL)[0]
    f.slate["games"].append(card)
    f.schedule.return_value.append(game)
    f.odds.odds.return_value.append(event)
    return card


def gate(f):
    path = f.folder / f.slate["date"] / "mlb.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(f.slate))
    output = f.folder / "output"
    with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
        clock.scout()
    return output.read_text() if output.exists() else ""


def test_early_slots_refresh_once_no_player_or_phone_jobs(rig):
    f = rig
    fund(f)
    with patch.object(pipeline, "datetime") as stamp, patch.object(clock, "_pair_upload") as phone:
        for slot in (60, 30):
            instant = at_slot(f, slot)
            stamp.now.return_value = instant
            assert clock.collect(START, slot, f.settings) == 1
            assert f.card["market"]["v14"]["observed"] == instant.isoformat()
            assert clock.collect(START, slot, f.settings) == 0
        phone.assert_not_called()
    f.sleep.assert_not_called()
    f.players.assert_not_called()
    assert f.odds.odds.call_count == 2
    events = pipeline.t10_v14.read(f.folder)
    assert len(events) == 2
    assert all(not r["phase"] and not r["intl"] and not r["synced"] for r in events)
    intl, tw = pipeline.flow18.dashboard(f.folder, {}, START)
    assert set(intl["ticks"]) == {"60", "30"}
    assert "60-30" in intl["moves"] and not tw["ticks"]
    assert clock._next(f.snaps, EARLY) == (START, 11)


@pytest.mark.parametrize("slot", [60, 30])
def test_coinciding_early_game_in_formal_batch_costs_no_extra_call(rig, slot):
    f = rig
    # Unknown counters prohibit a dedicated early purchase.
    instant = at_slot(f, 11)
    extra = add_game(f, instant + timedelta(minutes=slot))
    with (
        patch.object(pipeline, "datetime") as stamp,
        patch.object(clock, "_pair_upload", return_value=[]) as phone,
    ):
        stamp.now.return_value = instant
        assert clock.collect(START, 11, f.settings) == 2
        assert [c["game_pk"] for c in phone.call_args.args[0]] == [f.card["game_pk"]]
    assert extra["market"]["v14"]["observed"] == instant.isoformat()
    assert f.odds.odds.call_count == 1
    assert f.odds.odds.call_args.kwargs["markets"] == ("h2h", "spreads")
    assert f.schedule.call_count == 1
    assert [(e["game_pk"], e["phase"], e["intl"]) for e in pipeline.t10_v14.read(f.folder)] == [
        ("1", "A", True),
        ("2", "", False),
    ]
    assert clock._next(f.snaps, instant) == (START, 8)


def test_gate_reserves_formal_reads_and_only_sleeps_in_scout(rig):
    f = rig
    at_slot(f, 84)
    assert gate(f) == ""
    fund(f)
    assert gate(f) == f"start={int(START.timestamp())}\nslot=60\n"
    f.sleep.assert_called_once_with(1200)
    assert clock._next(f.snaps, START - timedelta(minutes=40)) == (START, 30)
    assert clock._next(f.snaps, START - timedelta(minutes=32)) == (START, 11)
    f.schedule.assert_not_called()
    f.odds.odds.assert_not_called()


def test_early_skip_on_missing_counters_or_insufficient_routine_allowance(rig):
    f = rig
    at_slot(f, 60)
    assert clock.collect(START, 60, f.settings) == 0
    fund(f, 40)  # known routine allowance below two, formal allowance still positive
    assert clock._funded(f.now())
    assert clock.collect(START, 60, f.settings) == 0
    budget.save(f.budget, budget.BudgetState("2026-06-30", 0, 500))
    assert clock.collect(START, 60, f.settings) == 0
    f.schedule.assert_not_called()
    f.odds.odds.assert_not_called()


def test_distinct_formal_start_groups_protected_in_the_same_utc_day(rig):
    f = rig
    instant = at_slot(f, 60)
    fund(f, 44)  # 2.17 routine, 8.17 pregame including extra
    assert clock._early_funded(f.snaps, instant)
    add_game(f, instant + timedelta(minutes=28))
    assert clock._early_funded(f.snaps, instant)
    # T−11 for the first game falls today, T−8 tomorrow. The other two
    # games need two reads each today. The remaining allowance cannot cover five.
    third = {**f.card, "game_pk": 3, "kickoff_utc": (instant + timedelta(minutes=36)).isoformat()}
    f.slate["games"].append(third)
    assert clock.collect(START, 60, f.settings) == 0
    f.schedule.assert_not_called()
    f.odds.odds.assert_not_called()


def test_early_gate_and_rechecked_writer_yield_to_nearby_formal_jobs(rig):
    f = rig
    fund(f)
    instant = at_slot(f, 84)
    other = add_game(f, instant + timedelta(minutes=34))
    other["market"] = {k: {"odds_at": instant.isoformat()} for k in ("h2h", "spread")}
    # T−11 in 23 minutes, just outside gate horizon, overlaps the planned writer.
    assert gate(f) == ""
    f.sleep.assert_not_called()
    at_slot(f, 64)
    assert clock.collect(START, 60, f.settings) == 0
    f.schedule.assert_not_called()
    f.odds.odds.assert_not_called()


def test_early_rejects_delayed_runner_moved_game_and_stale_capture(rig):
    f = rig
    fund(f)
    for late in (54, 66):
        at_slot(f, late)
        assert clock.collect(START, 60, f.settings) == 0
    instant = at_slot(f, 60)
    f.schedule.return_value = [replace(f.game, status="Postponed")]
    assert clock.collect(START, 60, f.settings) == 0
    f.odds.odds.assert_not_called()
    f.schedule.return_value = [f.game]
    f.odds.odds.return_value = [replace(f.event, fetched_at=instant - timedelta(seconds=301))]
    assert clock.collect(START, 60, f.settings) == 0
    assert f.card["market"] is None
    assert not pipeline.t10_v14.read(f.folder)


@pytest.mark.parametrize(("prior", "slot"), [(30, 11), (26, 8), (60, 11)])
def test_early_quote_preserves_only_the_formal_upload_fallback(rig, prior, slot):
    f = rig
    cfg = replace(clock.MODEL, pregame_min_age_minutes=60) if prior == 60 else clock.MODEL
    at_slot(f, prior)
    pipeline.pregame.refresh_cards([f.card], [f.event], cfg, None)
    now = at_slot(f, slot)
    market = f.card["market"]
    for ineligible in (
        dict(f.card, sport="nba"),
        dict(f.card, status="Postponed"),
        dict(f.card, market=dict(market, v18=None)),
    ):
        assert pipeline.pregame.due_cards([ineligible], now, cfg) == []
    assert pipeline.pregame.due_cards([f.card], START - timedelta(minutes=13), cfg) == []

    def refresh():
        return pipeline._pregame_refresh("mlb", [f.card], now, f.settings, now, cfg)

    fund(f, 26)
    report, cards = refresh()
    assert not cards and report["skipped"] == "budget"
    f.odds.odds.assert_not_called()
    fund(f)
    assert refresh()[1] == [f.card]
    assert not refresh()[1]
    assert not clock._needed(f.card, START, slot)
    assert f.odds.odds.call_count == 1


def test_other_recent_purchase_does_not_trigger_extra_upload_refresh(rig):
    f = rig
    at_slot(f, 24)
    pipeline.pregame.refresh_cards([f.card], [f.event], clock.MODEL, None)
    assert not pipeline.pregame.due_cards([f.card], EARLY, clock.MODEL)
