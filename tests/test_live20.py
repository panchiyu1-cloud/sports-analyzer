"""Exercise the frozen v1.4 → v1.5 → v1.6 → v2.0 data path without network calls."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.analysis import t10_v14 as prices
from sports_analyzer.analysis import t10_v15 as players
from sports_analyzer.analysis import t10_v16 as tracker
from sports_analyzer.analysis import t10_v20 as live
from sports_analyzer.models import margin20
from tests.test_t10_v14 import SCORE, START, game
from tests.test_t10_v15 import raw
from tests.test_t10_v16 import BATS, PITCH

KICK = START.replace(year=2027)
M = dict(
    version="2.0.0",
    year=2027,
    through=2026,
    features=margin20.FEATURES,
    mean=[0] * len(margin20.FEATURES),
    sd=[1] * len(margin20.FEATURES),
    beta={k: [0.1 if k == "loss1" else 0] + [0] * len(margin20.FEATURES) for k in margin20.HEADS},
)


def snapshots(folder, side="away"):
    day = folder / "2027-07-19"
    other = "home" if side == "away" else "away"
    for minutes in (11, 8):
        t = KICK - timedelta(minutes=minutes)
        c = game(t)
        c.pop("tw")
        c["kickoff_utc"] = c["market"]["v14"]["scheduled"] = KICK.isoformat()
        c["market"].update(
            h2h={side: {"fair": 0.45}, other: {"fair": 0.55}},
            spread={
                side: {"fair": 0.67, "best": 1.52, "book": "test"},
                other: {"fair": 0.33},
                "line": -1.5 if side == "away" else 1.5,
            },
        )
        r = dict(
            raw(t), kickoff_utc=KICK.isoformat(), as_of="2027-07-17", official_date="2027-07-18"
        )
        r["home"]["team_id"], r["away"]["team_id"] = 1, 2
        prices.append(day, [c], t)
        with (
            patch.object(players, "_now", return_value=t),
            patch.object(players.players15, "fetch_players", return_value={"800": r}),
            patch.object(tracker, "_now", return_value=t + timedelta(seconds=1)),
            patch.object(tracker.arms16, "arms", return_value=dict(PITCH, as_of=r["as_of"])),
            patch.object(tracker.bats16, "bats", return_value=dict(BATS, split_through=r["as_of"])),
        ):
            tracker.capture(day, players.capture(day, [c], t))
    now = KICK + timedelta(hours=5)
    v14 = prices.dashboard(prices.read(folder), [dict(SCORE, kickoff_utc=KICK.isoformat())], now)
    v15 = players.dashboard(folder, v14, now)
    return tracker.dashboard(folder, v14, v15, now)[0], v15[0]


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    return snapshots(tmp_path_factory.mktemp("journals"))


@pytest.mark.parametrize(
    "side,other,sign,actual", [("home", "away", 1, "win1"), ("away", "home", -1, "loss1")]
)
def test_live_inputs_and_settlement(tmp_path, side, other, sign, actual):
    r, v = snapshots(tmp_path, side)
    before = deepcopy((r, v))
    with patch.object(margin20, "predict", wraps=margin20.predict) as predict:
        (row,) = live.dashboard([r], [v], M)
        assert row["ready20"] and not row["why20"]
        ours, theirs = v["model"][side], v["model"][other]
        predict.assert_called_once_with(
            dict(
                g=r["g"],
                fair=r["fair"],
                home_flag=int(side == "home"),
                mu_for=ours["runs"],
                mu_against=theirs["runs"],
                fip=sign,
                pen=5 * sign,
                ops=ours["ops"] - theirs["ops"],
            ),
            M,
        )
    assert (r, v) == before and r.items() <= row.items()
    p = row["forecast20"]
    assert row["residual20"] == pytest.approx(p["loss1"] - 0.22)
    assert row["edge20"] == pytest.approx(p["cover"] * 1.52 - 1)
    assert row["actual20"] == actual


@pytest.mark.parametrize(
    "score,hit,outcome",
    [
        ("5–3", True, "win2"),
        ("9–8", True, "win1"),
        ("4–5", True, "loss1"),
        ("3–5", False, "loss2"),
        ("3–3", True, None),
        ("3–5", True, None),
        ("3–4", 1, None),
        ("?", True, None),
        (None, None, None),
    ],
)
def test_final_never_changes_prediction(pair, score, hit, outcome):
    r, v = pair
    (first,) = live.dashboard([r], [v], M)
    (changed,) = live.dashboard([dict(r, score=score, hit=hit)], [dict(v, score=score, hit=hit)], M)
    assert changed["forecast20"] == first["forecast20"]
    assert changed["actual20"] == outcome


def test_selection_and_missing_price(pair):
    r, v = pair
    for price in (None, True, 1, float("nan"), "1.5"):
        unpriced = dict(r, intl_price=price, tw_price=3)
        (row,) = live.dashboard(
            [
                dict(r, A=False),
                dict(r, zone="FAV"),
                dict(r, kickoff_utc=START.isoformat()),
                unpriced,
            ],
            [v],
            M,
        )
        assert row["ready20"] and row["edge20"] is None and row["tw_price"] == 3


def test_incomplete_inputs_retained(pair):
    r, v = pair

    def check(base=r, models=(v,), fit=M):
        (x,) = live.dashboard([base], list(models), fit)
        assert x["why20"] and not x["ready20"] and x["A"]
        assert x["edge20"] is x["forecast20"] is x["residual20"] is None

    check(models=[])
    check(models=[v, v])
    check(fit=dict(M, year=2026, through=2025))
    check(fit=dict(M, through=2027))
    for change in [
        dict(C=None),
        dict(C=1),
        dict(C=True),
        dict(B=None),
        dict(fip=True),
        dict(pen=float("inf")),
        dict(g_first=-0.05),
        dict(g_first=-1),
        dict(fair=0.72),
        dict(team=r["home"]),
        dict(first_at=r["intl_at"]),
        dict(observed_a=r["observed_b"]),
        dict(observed_b=r["kickoff_utc"]),
        dict(
            observed_a=(KICK - timedelta(minutes=10)).isoformat(),
            observed_b=(KICK - timedelta(minutes=8, seconds=1)).isoformat(),
        ),
    ]:
        check(base=dict(r, **change))
    for change in [
        dict(locked=False),
        dict(phase="A"),
        dict(side="home"),
        dict(game_pk="801"),
        dict(kickoff_utc=START.isoformat()),
        dict(away="Other"),
        dict(intl_at=r["first_at"]),
        dict(observed_at=r["first_at"]),
        dict(seen=KICK.isoformat()),
        dict(as_of="2027-07-19"),
        dict(model=dict(v["model"], trained_through=2027)),
        dict(model={}),
        dict(model=dict(v["model"], home={"ops": None, "runs": 4})),
    ]:
        check(models=[dict(v, **change)])
