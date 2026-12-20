"""v1.9 is a pure, prospective projection. No prices may cross between groups."""

from copy import deepcopy
from math import exp, log

import pytest

from sports_analyzer.analysis import flow18
from sports_analyzer.analysis import t10_v18 as prior
from sports_analyzer.analysis import t10_v19 as live
from tests.test_flow18 import AWAY, EARLY, HALF, HOME, START, A, B, game, raw

MODEL = dict(year=2027, through=2026, intercept=-0.2, slope=0.8)
BASE = dict(zone="DOG", B=False, mc_prob=0.65, intl_price=1.86, kickoff_utc="2027-06-12T00:08:00Z")


def one(row, paths=(), model=MODEL):
    (result,) = live.dashboard([row], list(paths), model)
    return result


@pytest.mark.parametrize(
    "c,ph,ready,reverse",
    [
        (True, False, True, True),
        (True, True, True, False),
        (True, None, False, None),
        (True, 0, False, None),
        (False, None, False, False),
        (False, False, False, False),
        (None, False, None, None),
        (1, False, None, None),
    ],
)
def test_only_complete_ph_contributes(c, ph, ready, reverse):
    base = dict(BASE, C=c, PH=ph)
    (r,) = live.dashboard([base, dict(base, zone="FAV"), None], [], MODEL)
    assert r["ready19"] is ready and r["reverse"] is reverse
    assert r["drop19"] is r["delta_q19"] is None and "reverse" not in base
    assert r["cal19"] is not None


def test_logit_uses_only_frozen_pregame_inputs():
    row = dict(BASE, tw_price=1.6, price18=1.43, as_of18="2027-06-10")
    result = one(row)
    p = 1 / (1 + exp(0.2 - 0.8 * log(0.65 / 0.35)))
    assert result["cal19"] == pytest.approx(p)
    assert result["edge19"] == pytest.approx(p * 1.86 - 1)
    assert one(dict(row, hit=True, score="6–2", net=4)) == dict(
        result, hit=True, score="6–2", net=4
    )
    for offer in (None, 0, 1, True, float("inf"), "1.98"):
        missing = one(dict(row, intl_price=offer))
        assert missing["cal19"] == result["cal19"] and missing["edge19"] is None


@pytest.mark.parametrize(
    "opts",
    [
        dict(kickoff_utc="2026-12-31T23:59:59Z"),
        dict(kickoff_utc="2028-04-17T01:00:00Z"),
        dict(kickoff_utc="2027-01-01T00:08:00Z", as_of18="2026-12-30"),
        dict(kickoff_utc="2027-04-10"),
        dict(B=None),
        dict(B=1),
        dict(mc_prob=0),
        dict(mc_prob=1),
        dict(mc_prob=True),
        dict(mc_prob=float("nan")),
        dict(as_of18="not a date"),
    ],
)
def test_training_and_malformed_rows_are_not_scored(opts):
    result = one(dict(BASE, **opts))
    assert result["cal19"] is result["edge19"] is None


@pytest.mark.parametrize(
    "model",
    [
        None,
        {},
        dict(MODEL, year=2026),
        dict(MODEL, through=2027),
        dict(MODEL, slope=float("inf")),
        dict(MODEL, intercept=False),
    ],
)
def test_missing_calibration_preserves_other_groups(model):
    r = one(dict(BASE, C=True, PH=False), model=model)
    assert r["reverse"] and r["cal19"] is r["edge19"] is None


def path_data(root, home=False, drop=True):
    for t in EARLY, HALF, A, B:
        card = game(t, tw=True, flip=home)
        if t == B:
            raw(card)["lines"][0][1 + int(home)] = 1.85 if drop else 2.6
        flow18.capture(root, [card], t)
    paths = flow18.dashboard(root, {}, START)
    base = dict(
        BASE,
        game_pk="901",
        home=HOME,
        away=AWAY,
        team=HOME if home else AWAY,
        kickoff_utc=START.isoformat(),
        first_at=A.isoformat(),
        intl_at=B.isoformat(),
        tw_price=1.4,
        C=True,
        PH=False,
    )
    (row,) = prior.attach_paths([base], paths)
    return row, paths


@pytest.mark.parametrize("home", [True, False])
@pytest.mark.parametrize("drop", [True, False])
def test_locked_offer_and_power_probability_change(tmp_path, home, drop):
    row, paths = path_data(tmp_path, home, drop)
    frozen = deepcopy((row, paths))
    result = one(row, paths)
    assert result["M18"] is not drop and result["drop19"] is drop
    assert result["price18"] == 1.7 and result["intl_price"] == 1.86
    t = paths[0]["ticks"]
    assert result["delta_q19"] == round(t["B"]["power"]["q"] - t["60"]["power"]["q"], 12)
    assert result["delta_q19"] != round(t["B"]["q"] - t["60"]["q"], 12)
    assert result["cal19"] is None and result["reverse"]
    assert frozen == (row, paths)


def test_threshold_and_rejected_replay(tmp_path):
    row, paths = path_data(tmp_path)
    for missing in ([], paths + paths, paths[1:], [None]):
        assert one(row, missing)["drop19"] is None
    for invalid in (dict(M18=None), dict(M18=0), dict(price18=1.78), dict(book18="elsewhere")):
        assert one(dict(row, **invalid), paths)["drop19"] is None
    t = paths[0]["ticks"]
    for move, passed in ((-0.02, True), (-0.019999999999, False)):
        power = t["B"]["power"]
        power["c"] = t["60"]["power"]["c"] - move
        power["q"] = 1 - power["c"]
        assert one(row, paths)["drop19"] is passed
    t["30"]["fresh"] = False
    assert one(row, paths)["drop19"] is None
    t["30"]["fresh"] = True
    t["30"]["power"]["c"] = float("nan")
    assert one(row, paths)["drop19"] is None
