"""MLB comparison of 19 prespecified filters. Python >=3.10, stdlib only.

Run python mlb14.py path/to/mlb_odds_2021_2025.csv.gz
Uses same fixed selection as T-10 history.py (power), each game once per test.
Do not mix opening quotes and closing decisions.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import statistics as st
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

SHA = "53718fec6c9003863950e5bcde1e47380e63bf3f3e84b1fd286669bc2c58253b"
ORDER = "draftkings fanduel caesars bet365 betmgm bet_rivers_ny".split()
MARKET = {"ml": "熱門獨贏", "rl": "冷門 +1.5", "dog": "冷門獨贏"}
FILTERS = {
    "dual": "第二家同區",
    "stable": "開收盤同區",
    "up4": "同隊獨贏升 ≥4pp",
    "up8": "同隊獨贏升 ≥8pp",
    "dual_stable": "第二家同區＋開收同區",
    "dual_stable_up4": "第二家同區＋開收同區＋升 ≥4pp",
    "strong": "G 絕對值 ≥12pp",
    "dual_stable_strong": "第二家同區＋開收同區＋G 絕對值 ≥12pp",
}
SPECS = [
    (zone, target, key, label)
    for zone, target in (("FAV", "ml"), ("DOG", "rl"))
    for key, label in FILTERS.items()
] + [
    ("FAV", "dog", "home55", "反向・主場熱門 ≥55%"),
    ("FAV", "rl", "home55", "反向・主場熱門 ≥55%"),
    ("FAV", "dog", "up4", "反向・熱門獨贏升 ≥4pp"),
]


def price(x):
    if not x:
        return None
    v = float(x)
    if math.isfinite(v) and abs(v) >= 100:
        return 1 + (v / 100 if v > 0 else -100 / v)
    return None


@lru_cache(None)
def power(a, b):
    if a is None or b is None:
        return None
    low, high = 0.5, 5.0
    while (1 / a) ** high + (1 / b) ** high > 1:
        high *= 2
    for _ in range(40):
        mid = (high + low) / 2
        if (1 / a) ** mid + (1 / b) ** mid > 1:
            low = mid
        else:
            high = mid
    return 1 / (1 + (a / b) ** ((low + high) / 2))


def consensus(prices, n=3, tolerance=0.04, anchor=None):
    if len(prices) < n:
        return set()
    med = st.median(prices.values())
    ok = {
        book
        for book, value in prices.items()
        if abs(value - med) <= tolerance and (anchor is None or abs(value - anchor) <= 0.10)
    }
    return ok if len(ok) >= n else set()


def quote(row, stage):
    h, a, rh, ra = (price(row[f"{m}_{stage}_{s}"]) for m in ("ml", "rl") for s in ("home", "away"))
    if not all([h, a, rh, ra]) or h == a or not row[f"rl_{stage}_home_spread"]:
        return None
    fav_home = h < a
    if float(row[f"rl_{stage}_home_spread"]) != (-1.5 if fav_home else 1.5):
        return None
    if not fav_home:
        h, a, rh, ra = a, h, ra, rh
    p, c = power(h, a), power(rh, ra)
    g = round(p + c - 1, 12)
    zone = "FAV" if g >= 0.06 else "DOG" if g <= -0.06 else "other"
    return dict(home=fav_home, p=p, c=c, g=g, zone=zone, ml=h, dog=a, rl=ra)


def select(path, selected_rows=None):
    """Optionally expose the same chosen records for a game-ID join in v1.5."""
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("Unexpected historical archive. Check the version before comparing.")
    game = defaultdict(list)
    with gzip.open(path, "rt", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if (
                r["game_type"] in ("R", "D", "F", "L", "W")
                and r["status"].startswith("Final")
                and r["away_score"]
                and r["home_score"]
            ):
                game[(r["date"], r["start_utc"], r["away"], r["home"])].append(r)
    kept = []
    for (date, _, _, _), rr in sorted(game.items()):
        op, cl = [
            {
                r["book"]: p
                for r in rr
                if (p := power(price(r[f"ml_{t}_home"]), price(r[f"ml_{t}_away"])))
            }
            for t in ("open", "close")
        ]
        books = consensus(cl, anchor=st.median(op.values()) if len(op) >= 2 else None)
        eligible = [(r, q) for r in rr if r["book"] in books and (q := quote(r, "close"))]
        eligible.sort(key=lambda pair: ORDER.index(pair[0]["book"]))
        if not eligible:
            continue
        ok = consensus(
            {r["book"]: q["c"] for r, q in eligible if q["home"] == eligible[0][1]["home"]}, 1, 0.05
        )
        eligible = [(r, q) for r, q in eligible if r["book"] in ok]
        if not eligible:
            continue
        r, q = eligible[0]
        assert len({r["book"] for r, _ in eligible}) == len(eligible)
        assert len({(r["home_score"], r["away_score"]) for r, _ in eligible}) == 1
        opn = quote(r, "open") if r["book"] in consensus(op, 2) else None
        if opn and opn["home"] != q["home"]:
            opn = None
        direction = 1 if q["zone"] == "FAV" else -1
        # Unknown is never coded as an observed negative, including intersections.
        tests = dict(
            dual=(eligible[1][1]["zone"] == q["zone"]) if len(eligible) >= 2 else None,
            stable=(opn["zone"] == q["zone"]) if opn else None,
            strong=abs(q["g"]) >= 0.12,
            home55=q["home"] and q["p"] >= 0.55,
        )
        for threshold in (4, 8):
            tests[f"up{threshold}"] = (
                direction * (q["p"] - opn["p"]) >= threshold / 100 if opn else None
            )
        d = (float(r["home_score"]) - float(r["away_score"])) * (1 if q["home"] else -1)
        assert d != 0
        targets = {"ml": (d > 0, q["p"]), "rl": (d <= 1, 1 - q["c"]), "dog": (d < 0, 1 - q["p"])}
        obs = {
            key: (float(hit), prob, hit * q[key] - 1, hit - prob)
            for key, (hit, prob) in targets.items()
        }
        kept.append((date, q["zone"], tests, obs))
        if selected_rows is not None:
            selected_rows.append((r, q, tests))
    assert len(kept) == 10522
    assert [sum(x[1] == z for x in kept) for z in ("FAV", "DOG")] == [3554, 3259]
    return kept


def contrast(group, other, idx):
    """Day-clustered sandwich SE of contrast, retaining within-day covariance."""
    by_day = defaultdict(float)
    value = 0.0
    for rows, sign in ((group, 1), (other, -1)):
        if not rows:
            continue
        avg = st.mean(v[idx] for _, v in rows)
        value += sign * avg
        for day, v in rows:
            by_day[day] += sign * (v[idx] - avg) / len(rows)
    size = len(by_day)
    se = math.sqrt(sum(v * v for v in by_day.values()) * size / (size - 1)) if size > 1 else 0
    p = math.erfc(abs(value) / (math.sqrt(2) * se)) if se else 1.0
    return value, value - 1.96 * se, value + 1.96 * se, p


def compare(selected, zone, target, test):
    groups = [[], []]
    missing = 0
    for day, branch, tests, obs in selected:
        if branch != zone:
            continue
        flags = [tests[k] for k in test.split("_")]
        if None in flags:
            missing += 1
        else:
            groups[int(all(flags))].append((day, obs[target]))
    other, group = groups
    n, n_other = len(group), len(other)
    if not n or not n_other:
        raise ValueError(f"No control for {zone}/{test}")
    wins = sum(int(x[0]) for _, x in group)
    wins_other = sum(int(x[0]) for _, x in other)
    hit, hit_lo, hit_hi, _ = contrast(group, [], 0)
    roi, lo, hi, _ = contrast(group, [], 2)
    delta, dl, dh, p = contrast(group, other, 0)
    residual, sl, sh, p_gap = contrast(group, other, 3)
    valid = all(
        len({day for day, _ in g}) >= 30
        and min(sum(x[0] for _, x in g), sum(1 - x[0] for _, x in g)) >= 10
        for g in groups
    )
    return dict(
        n=n,
        wins=wins,
        hit=hit,
        hit_lo=max(0.0, hit_lo),
        hit_hi=min(1.0, hit_hi),
        fair=st.mean(x[1] for _, x in group),
        roi=roi,
        lo=lo,
        hi=hi,
        n_other=n_other,
        wins_other=wins_other,
        hit_other=wins_other / n_other,
        fair_other=st.mean(x[1] for _, x in other),
        roi_other=st.mean(x[2] for _, x in other),
        missing=missing,
        base_hit=(wins + wins_other) / (n + n_other),
        delta=delta,
        delta_lo=dl,
        delta_hi=dh,
        gap_delta=residual,
        gap_lo=sl,
        gap_hi=sh,
        valid=valid,
        p=p if valid else None,
        p_gap=p_gap if valid else None,
    )


def holm(rows, field, result):
    running = 0.0
    for idx, row in enumerate(sorted(rows, key=lambda r: 1.0 if r[field] is None else r[field])):
        if row[field] is None:
            row[result] = None
        else:
            running = min(1.0, max(running, row[field] * (len(rows) - idx)))
            row[result] = running


def evaluate(selected):
    train = [x for x in selected if x[0] < "2024"]
    held = [x for x in selected if x[0] >= "2024"]
    rows = []
    for zone, target, key, name in SPECS:
        dev = compare(train, zone, target, key)
        row = dict(
            id=f"{zone}_{target}_{key}",
            zone=zone,
            target=MARKET[target],
            label=name,
            **compare(held, zone, target, key),
        )
        row.update(
            {
                "dev_" + k: dev[k]
                for k in (
                    "n",
                    "wins",
                    "hit",
                    "fair",
                    "roi",
                    "n_other",
                    "hit_other",
                    "delta",
                    "gap_delta",
                    "missing",
                )
            }
        )
        rows.append(row)
    holm(rows, "p", "p_adj")
    holm(rows, "p_gap", "p_gap_adj")
    for row in rows:
        row["confirmed_hit"] = bool(
            row["valid"] and row["dev_delta"] > 0 and row["delta"] > 0 and row["p_adj"] < 0.05
        )
        row["confirmed_gap"] = bool(
            row["valid"]
            and row["dev_gap_delta"] > 0
            and row["gap_delta"] > 0
            and row["p_gap_adj"] < 0.05
        )
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    selected = select(args.archive)
    rows = evaluate(selected)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "mlb14.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (args.out / "mlb14.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    # Exploratory breakdown only. Never used for selecting the 19 fixed checks.
    extra = []
    for period in ("2021", "2022", "2023", "2024", "2025", "2024-25"):
        eligible = [
            g
            for g in selected
            if (g[0] >= "2024" if period == "2024-25" else g[0].startswith(period))
        ]
        for label, key, restrict in (
            ("strong", "strong", False),
            ("dual_stable_strong", "dual_stable_strong", False),
            ("dual_stable_within_strong", "dual_stable", True),
        ):
            obs = [g for g in eligible if not restrict or g[2]["strong"]]
            info = compare(obs, "FAV", "ml", key)
            extra.append(
                dict(
                    period=period,
                    test=label,
                    **{k: v for k, v in info.items() if k not in ("p", "p_gap")},
                )
            )
    with (args.out / "mlb14_context.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(extra[0]))
        writer.writeheader()
        writer.writerows(extra)
    print(
        "id wins n n_other hit% fair% roi% lo% hi% dev_delta_pp delta_pp p_adj% gap_delta_pp p_gap_adj%"
    )
    for row in rows:
        print(
            row["id"],
            row["wins"],
            row["n"],
            row["n_other"],
            *[
                (f"{row[key] * 100:.2f}" if row[key] is not None else "-")
                for key in (
                    "hit",
                    "fair",
                    "roi",
                    "lo",
                    "hi",
                    "dev_delta",
                    "delta",
                    "p_adj",
                    "gap_delta",
                    "p_gap_adj",
                )
            ],
        )


if __name__ == "__main__":
    main()
