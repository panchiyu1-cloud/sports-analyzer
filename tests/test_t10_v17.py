"""Closed-loop diagnostics from locked snapshots, without any API calls."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.analysis import t10_v14, t10_v17
from tests.test_t10_v14 import END, SCORE, START, A, B, game


def base():
    first, second = game(A), game(B)
    first["market"]["h2h"] = dict(home=dict(fair=0.70), away=dict(fair=0.30))
    events = [t10_v14.observe(first, A), t10_v14.observe(second, B)]
    return t10_v14.dashboard(events, [dict(SCORE, final_h=1, final_a=7)], END)["rows"][0]


def forecast(r):
    return dict(r, model=dict(home=dict(runs=3)), side="home", locked=True)


def feed():
    home, away = [1] + [0] * 8, [2, 2, 0, 0, 0, 0, 0, 3, 0]
    innings = [
        dict(num=i + 1, home=dict(runs=h), away=dict(runs=a))
        for i, (h, a) in enumerate(zip(home, away, strict=True))
    ]
    info = dict(
        game=dict(pk=800, type="R"),
        datetime=dict(dateTime=START.isoformat()),
        status=dict(abstractGameState="Final", detailedState="Final"),
        teams=dict(home=dict(name="Reds"), away=dict(name="Pirates")),
    )
    line = dict(
        scheduledInnings=9,
        innings=innings,
        teams=dict(home=dict(runs=1, errors=0), away=dict(runs=7, errors=2)),
    )
    club = dict(
        team=info["teams"]["home"],
        pitchers=[123, 456],
        teamStats=dict(pitching=dict(runs=7, earnedRuns=6, outs=27)),
        players=dict(
            ID123=dict(stats=dict(pitching=dict(gamesStarted=1, runs=4, outs=12))),
            ID456=dict(stats=dict(pitching=dict(gamesStarted=0, runs=3, outs=15))),
        ),
    )
    return dict(
        gamePk=800,
        gameData=info,
        liveData=dict(linescore=line, boxscore=dict(teams=dict(home=club))),
    )


def test_dual_window_miss_with_multiple_tags_and_immutable_replay(tmp_path):
    r = base()
    before = deepcopy(r)
    args = (tmp_path, dict(rows=[r]), [forecast(r)], END)
    with patch.object(t10_v17.Session, "get_json", return_value=feed()) as get:
        assert t10_v17.dashboard(*args)[0]["status"] == "unavailable"
        assert not list(tmp_path.iterdir())
        get.assert_not_called()
        result = t10_v17.dashboard(*args, fetch=True)
        row = result[0]
        assert not row["hit"] and row["status"] == "ready" and row["side"] == "home"
        assert row["facts"] == dict(
            early_for=1,
            early_against=4,
            late_against=3,
            innings=9,
            runs_9=1,
            errors=0,
            unearned=1,
            starter_runs=4,
            starter_outs=12,
            bullpen_runs=3,
            late_bullpen_runs=3,
            expected_runs=3,
            g_change_pp=2,
        )
        assert len(row["tags"]) == 7 and "有非自責分" in row["tags"]
        assert result == t10_v17.dashboard(*args) == t10_v17.dashboard(*args, fetch=True)
        assert len((tmp_path / t10_v17.JOURNAL).read_text().splitlines()) == 1
        assert t10_v17.dashboard(*args[:-1], END - timedelta(seconds=1))[0]["facts"] == {}
        for wrong in (dict(seen=END.isoformat()), dict(intl_at=A.isoformat()), dict(locked=False)):
            res = t10_v17.dashboard(tmp_path, args[1], [dict(forecast(r), **wrong)], END)[0]
            assert res["status"] == "partial" and "expected_runs" not in res["facts"]
        get.assert_called_once()
        assert r == before


def test_no_network_or_writes_for_ineligible_reviews(tmp_path):
    r = base()
    bad = [
        dict(r, **d)
        for d in (
            dict(scope="舊站"),
            dict(both=False),
            dict(hit=None),
            dict(hit=True),
            dict(target=None),
            dict(score="1–1"),
            dict(kickoff_utc=END.isoformat()),
        )
    ]
    with patch.object(t10_v17.Session, "get_json") as get:
        assert not t10_v17.dashboard(tmp_path, dict(rows=bad), [], END, fetch=True)
        get.assert_not_called()
        assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "path,value",
    [
        ("gamePk", 900),
        ("gameData.datetime.dateTime", END.isoformat()),
        ("gameData.teams.away.name", "Reds"),
        ("gameData.status.detailedState", "In Progress"),
        ("gameData.game.type", "S"),
        ("liveData.linescore.teams.home.runs", 2),
        ("liveData.boxscore.teams.home.teamStats.pitching.runs", 6),
        ("liveData.linescore.scheduledInnings", 7),
    ],
)
def test_wrong_game_status_or_score_fails_closed(tmp_path, path, value):
    payload = feed()
    block = payload
    keys = path.split(".")
    for k in keys[:-1]:
        block = block[k]
    block[keys[-1]] = value
    with patch.object(t10_v17.Session, "get_json", return_value=payload):
        row = t10_v17.dashboard(tmp_path, dict(rows=[base()]), [], END, fetch=True)[0]
    assert row["status"] == "unavailable" and not row["facts"] and not row["tags"]


def test_no_starter_is_not_zero_and_late_runs_do_not_assume_relievers(tmp_path):
    payload = feed()
    team = payload["liveData"]["boxscore"]["teams"]["home"]
    team.pop("pitchers")
    with patch.object(t10_v17.Session, "get_json", return_value=payload):
        row = t10_v17.dashboard(tmp_path, dict(rows=[base()]), [], END, fetch=True)[0]
    assert row["status"] == "partial" and row["facts"]["late_against"] == 3
    assert "starter_runs" not in row["facts"]
    assert not any("先發" in tag or "後援" in tag for tag in row["tags"])
    payload = feed()
    pitchers = payload["liveData"]["boxscore"]["teams"]["home"]["players"]
    pitchers["ID123"]["stats"]["pitching"].update(outs=22, runs=6)
    pitchers["ID456"]["stats"]["pitching"].update(outs=5, runs=1)
    with patch.object(t10_v17.Session, "get_json", return_value=payload):
        row = t10_v17.dashboard(
            tmp_path, dict(rows=[base()]), [], END + timedelta(hours=5), fetch=True
        )[0]
    assert row["facts"]["late_bullpen_runs"] == 1
    assert not any("後援" in t for t in row["tags"])


def test_extra_innings_dog_away_hit_without_price(tmp_path):
    payload = feed()
    r = dict(
        base(),
        zone="DOG",
        target="冷門 +1.5",
        score="1–2",
        hit=True,
        eligible=False,
        g=-0.1,
        g_first=-0.11,
    )
    line = payload["liveData"]["linescore"]
    line["teams"]["home"]["runs"] = 2
    line["teams"]["away"]["runs"] = 1
    for i, inning in enumerate(line["innings"]):
        inning["away"]["runs"] = int(i == 1)
    line["innings"].append(dict(num=10, home=dict(runs=1), away=dict(runs=0)))
    with patch.object(t10_v17.Session, "get_json", return_value=payload):
        row = t10_v17.dashboard(tmp_path, dict(rows=[r]), [], END, fetch=True)[0]
    assert row["side"] == "away" and row["tags"] == ["延長賽"] and row["hit"]
    assert row["facts"]["runs_9"] == 1 and row["facts"]["late_against"] == 1
    assert row["status"] == "partial" and "net" not in row


def test_timeout_retries_and_score_correction_cannot_use_stale_facts(tmp_path):
    v14 = dict(rows=[base()])
    with patch.object(t10_v17.Session, "get_json", side_effect=[TimeoutError(), feed()]) as get:
        for t in [END, END + timedelta(minutes=1)]:
            assert not t10_v17.dashboard(tmp_path, v14, [], t, fetch=True)[0]["facts"]
        now = END + timedelta(hours=4)
        assert t10_v17.dashboard(tmp_path, v14, [], now, fetch=True)[0]["facts"]
        corrected = dict(rows=[dict(base(), score="7–2")])
        assert not t10_v17.dashboard(tmp_path, corrected, [], now)[0]["facts"]
        assert get.call_count == 2
