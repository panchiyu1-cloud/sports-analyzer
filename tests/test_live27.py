"""Check shadow tags against the original dual-window journals and locked templates."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest

from sports_analyzer.analysis import (
    t10_v20,
    t10_v21,
    t10_v22,
    t10_v23,
    t10_v24,
    t10_v26,
    t10_v27,
)
from sports_analyzer.models import risk27
from tests.test_live20 import KICK, M, snapshots
from tests.test_live26 import END, FINAL, only, report
from tests.test_study23 import read


@pytest.fixture(scope="module")
def inputs(tmp_path_factory):
    from sports_analyzer.analysis import t10_v14

    folder = tmp_path_factory.mktemp("risk")
    r, v = snapshots(folder)
    [b] = t10_v14.dashboard(t10_v14.read(folder), [FINAL], END)["rows"]
    # Force an away C low fixture, then run both one-run models from the same locks.
    r.update(fip=1.0, pen=5.0, C=True)
    v["model"]["away"]["runs"] = 4
    v["model"]["home"]["runs"] = 4.25
    live = report(b, v, r)
    assert only(live)["group"] == "main"
    t20 = t10_v20.dashboard([r], [v], M)
    t21 = t10_v21.dashboard(t20, [b], [v], read("mlb21_model"))
    t22 = t10_v22.dashboard(t21, [v], read("mlb22_model"))
    bases, models = read("t23_models"), read("t24_models")
    t23 = t10_v23.dashboard(t22, [v], bases["MLB"])
    models["MLB"]["price"]["away"]["dyn"].update(win=[-1.0, 0.0], loss=[5.0, 0.0])
    t24 = t10_v24.dashboard(t23, [v], bases, models)
    assert t24[0]["agree24"] is True
    return live, t24, [r], [v], read("t27_model")


@pytest.fixture
def case(inputs):
    return deepcopy(inputs)


def tags(data):
    return only(t10_v27.dashboard(*data))


def test_same_inputs_no_mutation(case):
    live, t24, [r], [v], model = case
    before = deepcopy(case)
    with patch.object(risk27, "predict", wraps=risk27.predict) as predict:
        row = tags(case)
        predict.assert_called_once_with(t10_v20._inputs(r, v, KICK), model, 2027)
    assert case == before
    assert only(live).items() <= row.items()
    assert row["joint27"] is True and row["reason27"] == row["jointReason27"] == ""
    p = row["risk27"]
    assert 0 < p["risk"] < 1
    assert p["risk"] == pytest.approx(p["behind"] * p["ifBehind"] + (1 - p["behind"]) * p["ifSafe"])
    assert p["alert"] is (p["risk"] >= 1 / 3)


def test_price_result_and_real_sixth_inning_are_never_predictors(case):
    live, [prior], [signal], [player], _ = case
    before = tags(case)
    for source in (only(live), prior, signal, player):
        source.update(
            score="1–8",
            result="loss2",
            hit=False,
            margins=[-7] * 4,
            price=None,
            intl_price=99,
            tw_price=3,
            tw=1.15,
            net=-1.0,
            actual20="loss2",
        )
    after = tags(case)
    for field in ("risk27", "joint27"):
        assert before[field] == after[field]


def test_only_main_rows_already_accepted_by_v26(case):
    live, [prior], [r], [v], model = case
    original = only(live)
    live["rows"].extend(dict(original, group=g) for g in ("other", "control", "missing"))
    assert tags(case)["risk27"] is not None
    pending = t10_v26.dashboard(
        {"rows": [dict(r, scope="v1.4", both=True, target="冷門 +1.5")]},
        [v],
        [r],
        [],
        KICK - timedelta(minutes=9),
    )
    assert only(pending)["group"] == "missing"
    assert not t10_v27.dashboard(pending, [prior], [r], [v], model)["rows"]
    live["version"] = "old"
    assert not t10_v27.dashboard(*case)["rows"]


def blocked(row):
    assert row["risk27"] is row["joint27"] is None
    assert row["reason27"] and row["jointReason27"]


@pytest.mark.parametrize("source", [2, 3])
def test_ambiguous_locks(case, source):
    items = case[source]
    original = items.pop()
    blocked(tags(case))
    items.extend([original, original])
    blocked(tags(case))
    items[-1] = dict(original, kickoff_utc=(KICK + timedelta(hours=1)).isoformat())
    blocked(tags(case))


def test_duplicate_parent(case):
    base = case[0]["rows"]
    base.append(base[0])
    rows = t10_v27.dashboard(*case)["rows"]
    assert len(rows) == 2
    for row in rows:
        blocked(row)


@pytest.mark.parametrize(
    "source,changes",
    [
        (0, dict(paired=False)),
        (0, dict(total=8.5)),
        (0, dict(day="2027-07-19")),
        (0, dict(a="")),
        (0, dict(first=-0.061)),
        (0, dict(pen=True)),
        (0, dict(fip=True)),
        (2, dict(A=False)),
        (2, dict(team="other")),
        (2, dict(C=False)),
        (2, dict(pen=5.2)),
        (2, dict(observed_b=KICK.isoformat())),
        (3, dict(locked=False)),
        (3, dict(side="home")),
        (3, dict(as_of="2027-07-20")),
    ],
)
def test_corrupt_main_locks_do_not_produce_tags(case, source, changes):
    obj = only(case[0]) if source == 0 else case[source][0]
    obj.update(changes)
    blocked(tags(case))


def test_wrong_prediction_year(case):
    for row in (only(case[0]), case[1][0], case[2][0], case[3][0]):
        row["kickoff_utc"] = KICK.replace(year=2026).isoformat()
    blocked(tags(case))


@pytest.mark.parametrize(
    "issue", ["duplicate", "missing", "market", "timing", "model", "flag", "total"]
)
def test_joint_missing_is_independent_of_risk(case, issue):
    before = tags(case)["risk27"]
    missing = only(t10_v27.dashboard(case[0], None, *case[2:]))
    assert missing["risk27"] == before and missing["joint27"] is None
    prior = case[1][0]
    if issue == "duplicate":
        case[1].append(prior)
    elif issue == "missing":
        case[1].clear()
    elif issue == "market":
        prior["forecast20"]["market_loss1"] += 0.01
    elif issue == "timing":
        prior["observed_b"] = KICK.isoformat()
    elif issue == "model":
        prior["forecast24"]["both"]["loss1"] = float("nan")
    elif issue == "flag":
        prior["agree24"] = False
    else:
        prior["forecast22"]["total"] += 0.1
    row = tags(case)
    assert row["joint27"] is None and row["jointReason27"]
    assert row["risk27"] == before and not row["reason27"]


def test_strictly_above_market_is_distinct_from_unknown(case):
    prior = case[1][0]
    estimate = prior["forecast24"]["both"]
    line = prior["forecast20"]["market_loss1"]
    estimate.update(loss1=line, cover=estimate["win"] + line, one=estimate["win1"] + line)
    prior.update(c24=False, agree24=False)
    row = tags(case)
    assert row["joint27"] is False and not row["jointReason27"]
    assert row["risk27"] is not None


@pytest.mark.parametrize("issue", ["future", "missing", "broken"])
def test_model_failure_does_not_hide_joint(case, issue):
    if issue == "future":
        case[4]["through"] = 2027
    elif issue == "missing":
        case[4].clear()
    else:
        case[4]["fits"]["ifBehind"]["n"] += 1
    row = tags(case)
    assert row["risk27"] is None and row["reason27"]
    assert row["joint27"] is True and not row["jointReason27"]
