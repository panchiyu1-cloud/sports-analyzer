"""Independent 2027 observation groups, lock chronology, prices and postgame audit."""

from copy import deepcopy
from datetime import timedelta
from statistics import mean, stdev
from unittest.mock import patch

import pytest
from scipy.stats import t

from sports_analyzer.analysis import t10_v14, t10_v16, t10_v17, t10_v25, t10_v26
from tests.test_live20 import KICK, SCORE, game, snapshots
from tests.test_study23 import read
from tests.test_t10_v17 import feed

END = KICK + timedelta(hours=5)
FINAL = dict(SCORE, kickoff_utc=KICK.isoformat())


@pytest.fixture(scope="module")
def journals(tmp_path_factory):
    pairs = {}
    for side in ("home", "away"):
        folder = tmp_path_factory.mktemp(side)
        r, v = snapshots(folder, side)
        [base] = t10_v14.dashboard(t10_v14.read(folder), [FINAL], END)["rows"]
        assert r["first_at"] == base["first_at"] and r["intl_at"] == base["intl_at"]
        assert v["side"] == side and v["locked"]
        r.update(fip=1, pen=5, C=True)
        v["model"]["away"]["runs"] = 4
        v["model"]["home"]["runs"] = 4.25
        pairs[side] = (base, v, r)
    return pairs


@pytest.fixture
def example(journals):
    return deepcopy(journals["away"])


def report(base, v, r, details=(), now=END):
    return t10_v26.dashboard({"rows": [base]}, [v], [r], list(details), now)


def only(data):
    [row] = data["rows"]
    return row


def test_frozen_membership_and_no_mutation(example, journals):
    base, v, r = example
    original = deepcopy(example)
    model = read("t25_model")
    v25 = t10_v25.dashboard([r], [v], model)
    result = report(*example)
    row = only(result)
    assert row["day"] == "2027-07-18" and row["local"].endswith("08:08")
    assert row["group"] == "main" and row["total"] == 8.25
    assert row["result"] == "loss1" and row["net"] == pytest.approx(0.52)
    assert result["counts"] == dict(main=1, control=0, other=0, missing=0)
    assert result["main"]["loss1"] == 1 and result["main"]["win"] == 0
    assert result["control"]["roi"] is result["roiCI"] is result["gapCI"] is None
    assert original == example and t10_v25.dashboard([r], [v], model) == v25
    assert only(report(*journals["home"]))["group"] == "other"


@pytest.mark.parametrize("home,group", [(4.4999, "main"), (4.5, "control"), (4.5001, "control")])
def test_strict_total_cut(example, home, group):
    b, v, r = example
    v["model"]["home"]["runs"] = home
    data = report(b, v, r)
    assert only(data)["group"] == group
    assert data[group]["n"] == 1 and data["main"]["n"] + data["control"]["n"] == 1


@pytest.mark.parametrize("fip,pen", [(0, 5), (1, 0), (-1, 1), (1, -1)])
def test_strict_player_advantage(example, fip, pen):
    b, v, r = example
    assert only(report(b, v, dict(r, C=False, fip=fip, pen=pen)))["group"] == "other"
    assert only(report(b, v, dict(r, fip=fip, pen=pen)))["group"] == "missing"


@pytest.mark.parametrize(
    "score,hit,result",
    [
        (None, None, None),
        ("1–1", True, None),
        ("3–4", 1, None),
        ("1–5", True, None),
        ("not final", True, None),
        ("2–5", False, "loss2"),
        ("5–4", True, "win1"),
        ("7–4", True, "win2"),
        ("0–1", True, "loss1"),
    ],
)
def test_future_results_and_historical_signals_do_not_choose_groups(example, score, hit, result):
    b, v, r = example
    r.update(C=True, hit=not hit, score="8–4", c20=False, agree24=True, forecast25={"cover": 0.99})
    v.update(hit=True, score="1–0")
    data = report(dict(b, score=score, hit=hit), v, r)
    row = only(data)
    assert row["group"] == "main" and row.get("result") == result
    assert data["main"]["n"] == int(result is not None)
    if result is None:
        assert "net" not in row
    else:
        assert row["net"] == pytest.approx(0.52 if hit else -1)
        assert data["main"]["hit"] == int(hit)


def test_future_window_and_future_score(example):
    b, v, r = example
    when = t10_v14.instant(r["observed_b"])
    future = only(report(b, v, r, now=when - timedelta(seconds=1)))
    assert future["group"] == "missing"
    assert not {
        "price",
        "total",
        "book",
        "day",
        "fip",
        "pen",
        "net",
        "score",
        "result",
    }.intersection(future)
    for now in (when, KICK):
        row = only(report(b, v, r, now=now))
        assert row["group"] == "main" and "result" not in row and "net" not in row


def test_missing_duplicates_and_out_of_scope(example):
    b, v, r = example
    for players, signals in (([], [r]), ([v], []), ([v, v], [r]), ([v], [r, r])):
        a = t10_v26.dashboard(dict(rows=[b]), players, signals, [], END)
        assert only(a)["group"] == "missing" and a["main"]["tracked"] == 0
    data = t10_v26.dashboard(dict(rows=[b, b]), [v], [r], [], END)
    assert data["main"]["n"] == 0 and all(x["group"] == "missing" for x in data["rows"])
    for changes in (
        {"scope": "legacy"},
        {"kickoff_utc": KICK.replace(year=2026).isoformat()},
        {"kickoff_utc": "unknown"},
        {"game_pk": "?"},
    ):
        assert report(dict(b, **changes), v, r)["rows"] == []
    assert only(report(dict(b, both=False), v, r))["group"] == "missing"


def test_mismatched_identity_or_unverified_window(example):
    b, v, r = example
    for changes in (
        dict(home="Dodgers"),
        dict(kickoff_utc=KICK.replace(hour=10).isoformat()),
        dict(C=None),
        dict(A=False),
        dict(g_first=-0.04),
        dict(pen=float("nan")),
        dict(first_at=b["intl_at"]),
        dict(observed_a=r["observed_b"]),
        dict(observed_b=b["kickoff_utc"]),
        dict(B=0),
        dict(fair=0.7),
    ):
        assert only(report(b, v, dict(r, **changes)))["group"] == "missing"
    for changes in (
        dict(locked=False),
        dict(side="home"),
        dict(phase="A"),
        dict(seen=KICK.isoformat()),
        dict(as_of="2027-07-19"),
        dict(game_pk="900"),
        dict(observed_at=r["first_at"]),
        dict(model={}),
        dict(model=dict(v["model"], trained_through=2027)),
    ):
        assert only(report(b, dict(v, **changes), r))["group"] == "missing"
    for changes in (dict(p=0.57), dict(c=0.36), dict(g=-0.08), dict(first_at=None)):
        assert only(report(dict(b, **changes), v, r))["group"] == "missing"


def test_exact_g_and_time_thresholds(example):
    b, v, r = example
    b.update(p=0.55, c=0.39, g=-0.06, g_first=-0.06)
    v.update(g=b["g"], fair=1 - b["c"])
    r.update(g=b["g"], g_first=b["g_first"], fair=v["fair"])
    assert only(report(b, v, r))["group"] == "main"
    for g in (-0.059999, 0, -0.5):
        assert only(report(dict(b, g_first=g), v, dict(r, g_first=g)))["group"] == "missing"
    for delta, group in ((120, "main"), (119, "missing")):
        first = (t10_v14.instant(b["intl_at"]) - timedelta(seconds=delta)).isoformat()
        raw = dict(r, first_at=first, observed_a=first)
        assert only(report(dict(b, first_at=first), v, raw))["group"] == group


def tw_pair():
    events = []
    for n in (11, 8):
        stamp = KICK - timedelta(minutes=n)
        c = game(stamp)
        c["kickoff_utc"] = c["market"]["v14"]["scheduled"] = c["tw"]["v14"]["scheduled"] = (
            KICK.isoformat()
        )
        c["market"].update(
            h2h=dict(home={"fair": 0.55}, away={"fair": 0.45}),
            spread=dict(
                line=-1.5, home={"fair": 0.33}, away={"fair": 0.67, "best": 1.52, "book": "test"}
            ),
        )
        c["tw"].update(
            h2h=dict(home={"price": 1.78}, away={"price": 2.05}),
            spread=dict(line=-1.5, home={"price": 2.65}, away={"price": 1.59}),
        )
        events.append(t10_v14.observe(c, stamp))
    return only(t10_v14.dashboard(events, [FINAL], END))


def test_distinct_prices_and_eligibility(example):
    _, v, r = example
    b = tw_pair()
    assert b["eligible"] and b["synced"]
    r.update(tw_price=b["price"])
    data = report(b, v, r)
    assert data["main"]["roi"] == pytest.approx(0.52)
    assert data["tw"]["roi"] == pytest.approx(0.59)
    for changes in (
        dict(synced=False),
        dict(eligible=False),
        dict(price=1.58),
        dict(g_tw=-0.05),
        dict(ev=0.029),
        dict(price=float("nan")),
    ):
        s = report(dict(b, **changes), v, r)
        assert s["main"]["roi"] == data["main"]["roi"] and s["tw"]["roi"] is None
    for changes in (
        dict(intl_price=None),
        dict(intl_price=1.55),
        dict(intl_book="other"),
        dict(intl_book=None),
        dict(intl_book="?"),
        dict(intl_price=True),
    ):
        s = report(dict(b, **changes), v, r)
        assert s["main"]["tracked"] == s["main"]["missing"] == 1
        assert s["main"]["n"] == 0 and s["main"]["roi"] is None
        assert s["tw"]["roi"] == pytest.approx(0.59)


def test_paired_intervals_cluster_on_shared_days():
    a = [dict(day=i, net=x) for i in range(20) for x in (i / 20 - 0.5, i / 20 - 0.25)]
    b = [dict(day=i, net=x) for i in range(20) for x in (i / 40 - 0.25, i / 40 - 0.125)]

    def bounds(cluster):
        center = mean(cluster)
        half = t.ppf(0.9875, 19) * stdev(cluster) / 20**0.5
        return center - half, center + half

    ma = [mean(r["net"] for r in a if r["day"] == i) for i in range(20)]
    mb = [mean(r["net"] for r in b if r["day"] == i) for i in range(20)]
    assert t10_v26._interval(a) == pytest.approx(bounds(ma))
    assert t10_v26._interval(a, b) == pytest.approx(
        bounds([x - y for x, y in zip(ma, mb, strict=True)])
    )
    assert t10_v26._interval(a, a) is None
    assert t10_v26._interval(a, b[:-2]) is None
    assert t10_v26._interval(a, b[::2]) is None


def game_feed(away, home):
    payload = feed()
    payload["gameData"]["datetime"]["dateTime"] = KICK.isoformat()
    payload["liveData"].pop("boxscore")
    line = payload["liveData"]["linescore"]
    line["innings"] = [
        dict(num=i + 1, home={} if h is None else dict(runs=h), away=dict(runs=a))
        for i, (a, h) in enumerate(zip(away, home, strict=True))
    ]
    line["teams"]["away"]["runs"] = sum(away)
    line["teams"]["home"]["runs"] = sum(x or 0 for x in home)
    return payload


@pytest.mark.parametrize(
    "a,h,margins",
    [
        ([0] * 6 + [1, 1, 0], [0] * 5 + [3, 0, 0, None], [-3, -2, -1, -1]),
        ([0] * 6 + [1, 1, 0], [0] * 6 + [0, 1, 2], [0, 1, 1, -1]),
        ([0] * 5 + [2, 0, 0, 0, 0], [0] * 6 + [0, 2, 0, 1], [2, 2, 0, 0]),
    ],
)
def test_audited_margins_do_not_change_settlement(example, tmp_path, a, h, margins):
    b, v, r = example
    with patch.object(t10_v17.Session, "get_json", return_value=game_feed(a, h)):
        details = t10_v17.dashboard(tmp_path, dict(rows=[b]), [v], END, fetch=True)
    [d] = details
    assert d["facts"]["margins26"] == margins
    assert only(report(b, v, r, details))["margins"] == margins
    for invalid in (
        [d, d],
        [dict(d, score="0–1")],
        [dict(d, side="home")],
        [dict(d, hit=False)],
        [dict(d, status="unavailable")],
        [dict(d, facts={"margins26": [True, 2, 1, -1]})],
        [dict(d, facts={"margins26": [-1, 0, 1]})],
    ):
        row = only(report(b, v, r, invalid))
        assert "margins" not in row and row["net"] == pytest.approx(0.52)


def test_audit_2027_away_only(example):
    b, _, _ = example
    payload = game_feed([0] * 6 + [1, 1, 0], [0] * 6 + [0, 1, 2])
    for side, year in (("home", 2027), ("away", 2026)):
        stamp = KICK.replace(year=year).isoformat()
        payload["gameData"]["datetime"]["dateTime"] = stamp
        facts, _ = t10_v17._audit(dict(b, side=side, kickoff_utc=stamp), payload)
        assert "margins26" not in facts
    payload["gameData"]["datetime"]["dateTime"] = "bad"
    with pytest.raises(ValueError):
        t10_v17._audit(dict(b, side="away", kickoff_utc="bad"), payload)


def test_both_intervals_wait_for_both_groups_to_be_observed(example):
    bases, models, signals = [], [], []
    for control in (False, True):
        for index in range(30):
            b, v, r = deepcopy(example)
            days = timedelta(days=index)
            pk = str(9000 + index + int(control) * 100)
            for event in (b, v, r):
                event["game_pk"] = pk
                for k in (
                    "first_at",
                    "intl_at",
                    "seen",
                    "kickoff_utc",
                    "observed_a",
                    "observed_b",
                    "feed_at",
                    "observed_at",
                ):
                    if event.get(k):
                        event[k] = (t10_v14.instant(event[k]) + days).isoformat()
            v["as_of"] = (KICK + days - timedelta(days=2)).date().isoformat()
            if control:
                v["model"]["home"]["runs"] = 4.5
            hit = index % (2 if control else 3) != 0
            b.update(score="2–3" if hit else "1–3", hit=hit)
            bases.append(b)
            models.append(v)
            signals.append(r)
    now = END + timedelta(days=30)
    pending = t10_v26.dashboard(dict(rows=bases[:-1]), models, signals, [], now)
    assert pending["main"]["n"] == 30 and pending["control"]["n"] == 29
    assert pending["roiCI"] is pending["gapCI"] is None
    data = t10_v26.dashboard(dict(rows=bases), models, signals, [], now)
    assert data["main"]["hit"] == 20 and data["control"]["hit"] == 15
    assert data["main"]["days"] == data["control"]["days"] == 30
    assert mean(data["roiCI"]) == pytest.approx(data["main"]["roi"])
    assert mean(data["gapCI"]) == pytest.approx(5 * 1.52 / 30)
    assert data["gapCI"][0] < 0 < data["gapCI"][1]


def test_pregame_diagnostics_are_optional_and_never_decide_membership(example):
    b, v, r = example
    assert r["q_first26"] == pytest.approx(0.67)
    for prev, back in ((0.69, 2), (0.66, 0), (0.67, 4)):
        row = only(report(b, v, dict(r, q_first26=prev, core26=back)))
        assert row["group"] == "main" and row["net"] == pytest.approx(0.52)
        assert row["move"] == pytest.approx(0.67 - prev) and row["back"] == back
    r.pop("q_first26")
    r.pop("core26", None)
    for rec in (r, dict(r, q_first26=1.2, core26=5), dict(r, q_first26=float("nan"), core26=True)):
        row = only(report(b, v, rec))
        assert row["group"] == "main" and row["net"] == pytest.approx(0.52)
        assert row.get("move") is None and row.get("back") is None


def test_two_consecutive_relief_days_use_away_bullpen(tmp_path):
    _, v = snapshots(tmp_path)
    b = only(t10_v14.dashboard(t10_v14.read(tmp_path), [FINAL], END))
    records = list(t10_v16._load(tmp_path, END))

    def bullpen(club, pitches):
        return dict(
            club=club,
            regular_games=3,
            core=[dict(id=n, pitches=row) for n, row in enumerate(pitches, 100 * club)],
        )

    for x in records:
        x["inputs"]["evidence"] = dict(
            away_pen=bullpen(2, [[0, 1, 2], [5, 6, 0], [10, 0, 3], [12, 11, 14]]),
            home_pen=bullpen(1, [[0, 0, 0]] * 4),
        )
        if x["phase"] == "A":
            x.update(c=0.31, p=0.57)
            x["inputs"]["evidence"]["away_pen"] = bullpen(2, [[0, 0, 0]] * 4)
    with patch.object(t10_v16, "_load", return_value=records):
        [r] = t10_v16.dashboard(tmp_path, dict(rows=[b]), [v], END)
        assert r["q_first26"] == pytest.approx(0.69)
        assert r["core26"] == 2
        for x in records:
            x["inputs"]["evidence"]["away_pen"]["core"].pop()
        [r] = t10_v16.dashboard(tmp_path, dict(rows=[b]), [v], END)
        assert r.get("core26") is None


def test_missing_or_invalid_workloads_are_not_assumed_to_be_rest():
    core = [dict(id=i, pitches=[0, 0, 0]) for i in range(1, 5)]

    def count(players):
        return t10_v16._worked_both(dict(inputs=dict(evidence=dict(away_pen=dict(core=players)))))

    assert count(core) == 0
    assert t10_v16._worked_both({}) is None
    for edits in (
        dict(id=None),
        dict(id=2),
        dict(id=0),
        dict(id=True),
        dict(id=[]),
        dict(pitches=[1, 2]),
        dict(pitches=None),
        dict(pitches=[0, True, 0]),
        dict(pitches=[0, 1, -3]),
        dict(pitches=[1, 2, 3.2]),
    ):
        assert count([dict(core[0], **edits), *core[1:]]) is None
