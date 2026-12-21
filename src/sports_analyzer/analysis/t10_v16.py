"""Record only in-window observations. Keep A/B available if later upgrades fail."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import DATA_DIR
from ..models import arms16, baseball16, bats16
from . import t10_v14 as prices
from . import t10_v15 as players

Row = dict[str, Any]
JOURNAL = "t10_v16.jsonl"
log = logging.getLogger(__name__)


def _now():
    return datetime.now(UTC)


def _load(folder: Path, now: datetime):
    for path in sorted(folder.glob("*/" + JOURNAL)):
        for line in path.read_text(encoding="utf8").splitlines():
            try:
                r = json.loads(line)
                if r["version"] == baseball16.VERSION and prices.instant(r["seen"]) <= now:
                    yield r
            except (KeyError, TypeError, ValueError):
                log.warning("Skipped invalid v1.6 snapshot")


def _store(quote, raw, prior, arms, bats, model):
    seen = _now()
    row = {
        k: quote[k]
        for k in (
            "game_pk",
            "kickoff_utc",
            "home",
            "away",
            "phase",
            "intl_at",
            "fav",
            "zone",
            "p",
            "c",
        )
    }
    row.update(
        version=baseball16.VERSION,
        seen=seen.isoformat(),
        v15_seen=prior["seen"],
        as_of=prior["as_of"],
        identities=players._names(prior),
        team_ids=[raw[s]["team_id"] for s in ("home", "away")],
        venue_id=raw.get("venue_id"),
        reasons=[],
        flags={},
    )
    start = prices.instant(quote["kickoff_utc"])
    if (
        not prices.instant(prior["seen"]) <= seen < start
        or prices.window((start - seen).total_seconds()) != quote["phase"]
    ):
        row["reasons"].append("新版資料完成時已超出本輪時窗")
        return row
    if arms.get("as_of") != prior["as_of"]:
        arms = {"gaps": ["缺相符日期的投手資料"]}
    if bats.get("split_through") != prior["as_of"]:
        bats = {"reasons": bats.get("reasons") or ["缺相符日期的打線資料"]}
    row["reasons"].extend(arms.get("gaps", []) + bats.get("reasons", []))
    row["inputs"] = {**arms, **bats}
    side = (
        quote["fav"] if quote["zone"] == "FAV" else ("away" if quote["fav"] == "home" else "home")
    )
    fair = quote["p"] if quote["zone"] == "FAV" else 1 - quote["c"]
    row["flags"] = baseball16.predict(row["inputs"], side, quote["zone"], fair, model)
    return row


def capture(folder: Path, batch: list[tuple[Row, Row, Row]]) -> None:
    """Run both feature collectors in parallel, only after v1.5 was persisted."""
    if not batch:
        return
    model = json.loads((DATA_DIR / "mlb16_model.json").read_text())
    tasks = []
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        for q, r, v in batch:
            if not (
                v.get("status") == "ready"
                and q["zone"] in ("DOG", "FAV")
                and all(r[s].get("team_id") for s in ("home", "away"))
                and prices.window((prices.instant(q["kickoff_utc"]) - _now()).total_seconds())
                == q["phase"]
                and int(r["official_date"][:4]) > model["through"]
            ):
                continue
            h, a = r["home"], r["away"]
            common = (
                r["official_date"],
                h["team_id"],
                a["team_id"],
                h["starter"]["id"],
                a["starter"]["id"],
            )
            orders = ([b["id"] for b in h["lineup"]], [b["id"] for b in a["lineup"]])
            tasks.append(
                (
                    q,
                    r,
                    v,
                    pool.submit(arms16.arms, *common),
                    pool.submit(bats16.bats, *common, *orders, r.get("venue_id")),
                )
            )
        if not tasks:
            return
        done, _ = wait([j for *_, x, y in tasks for j in (x, y)], timeout=21)

        def result(job):
            if job in done:
                try:
                    return job.result()
                except Exception:
                    log.exception("MLB live feature unavailable")
            return {}

        with (folder / JOURNAL).open("a", encoding="utf8") as f:
            for q, r, v, x, y in tasks:
                try:
                    row = _store(q, r, v, result(x), result(y), model)
                    f.write(
                        json.dumps(row, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
                        + "\n"
                    )
                except (KeyError, TypeError, ValueError, OverflowError):
                    log.exception("v1.6 skipped incomplete game")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _worked_both(record):
    """Number of road core relievers with pitches on both prior calendar days."""
    try:
        core = record["inputs"]["evidence"]["away_pen"]["core"]
        if len(core) != 4 or len({p["id"] for p in core}) != 4:
            return None
        for p in core:
            if (
                type(p["id"]) is not int
                or p["id"] <= 0
                or not isinstance(p["pitches"], list)
                or len(p["pitches"]) != 3
                or not all(type(n) is int and n >= 0 for n in p["pitches"])
            ):
                return None
        return sum(min(p["pitches"][:2]) > 0 for p in core)
    except (KeyError, TypeError, IndexError):
        return None


def _platoon28(a, b, player):
    """Require both prior-day splits and confirmed opposing hands. Return B only."""
    try:
        season = player["season28"]
        sides = ("home", "away")
        if (
            a["v15_seen"] != season["first_seen"]
            or a["intl_at"] != season["first_at"]
            or b["as_of"] != season["as_of"]
            or tuple(map(tuple, b["identities"])) != season["identities"]
            or b["team_ids"] != [season[s]["team_id"] for s in sides]
        ):
            return {}
        out = dict(
            as_of=b["as_of"],
            first_seen=a["v15_seen"],
            seen=b["v15_seen"],
            observed_a=a["seen"],
            observed_b=b["seen"],
        )
        for r in (a, b):
            x = r["inputs"]
            if (
                x["as_of"] != b["as_of"]
                or x["split_through"] != b["as_of"]
                or type(x["split_first_year"]) is not int
                or x["split_first_year"] != 2025
            ):
                return {}
            for side, opp in (("home", "away"), ("away", "home")):
                hand = x[opp + "_sp_hand"]
                pa = x[side + "_pa_by_slot"]
                n = x[side + "_split_n"]
                split, long = (baseball16.number(x[side + k]) for k in ("_split_ops", "_long_ops"))
                if (
                    hand not in ("L", "R")
                    or hand != a["inputs"][opp + "_sp_hand"]
                    or len(pa) != 9
                    or any(type(p) is not int or p < 0 for p in pa)
                    or type(n) is not int
                    or n < 7
                    or n != sum(p >= 30 for p in pa)
                    or x[side + "_split_pa"] != sum(pa)
                    or not (0 < split < 5 and 0 < long < 5)
                ):
                    return {}
                out[side] = dict(split_ops=split, long_ops=long, opp_hand=hand)
        return out
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, ArithmeticError):
        return {}


def _paired(base, player, records, duplicates=()):
    keys = [(players._key(base), p, base[k]) for p, k in (("A", "first_at"), ("B", "intl_at"))]
    a, b = (records.get(k) for k in keys)
    if not a or not b:
        return {}, ["新版缺相符的兩輪資料"]
    why = list(dict.fromkeys([*a["reasons"], *b["reasons"]]))
    if (
        a["identities"] != b["identities"]
        or a["team_ids"] != b["team_ids"]
        or a["venue_id"] != b["venue_id"]
        or a["as_of"] != b["as_of"]
        or b["v15_seen"] != player["seen"]
        or b["p"] != base["p"]
        or b["c"] != base["c"]
        or any(r["fav"] != base["fav"] or r["zone"] != base["zone"] for r in (a, b))
    ):
        return {}, ["先發、球場或報價身分不符"]
    start = prices.instant(base["kickoff_utc"])
    if (
        any(
            not prices.instant(r["intl_at"])
            <= prices.instant(r["v15_seen"])
            <= prices.instant(r["seen"])
            < start
            or prices.window((start - prices.instant(r["seen"])).total_seconds()) != r["phase"]
            for r in (a, b)
        )
        or (prices.instant(b["seen"]) - prices.instant(a["seen"])).total_seconds() < 120
    ):
        return {}, why + ["新版兩輪逾時或間隔不足 120 秒"]
    out = {k: b["flags"].get(k) for k in ("fip", "pen", "split")}
    for name in "CDE":
        if all(type(r["flags"].get(name)) is bool for r in (a, b)):
            out[name] = b["flags"][name]
        else:
            out[name] = None
    if out["E"] is not None:
        out["prob"] = b["flags"]["prob"]
    if start.year == 2027 and base["zone"] == "DOG" and not any(k in duplicates for k in keys):
        out["platoon28"] = _platoon28(a, b, player)
    if start.year == 2027 and base["fav"] == "home" and base["zone"] == "DOG":
        if type(a.get("c")) in (int, float) and 0 < a["c"] < 1:
            out["q_first26"] = 1 - a["c"]
        out["core26"] = _worked_both(b)
    out.update(observed_a=a["seen"], observed_b=b["seen"])
    return out, why


def dashboard(folder: Path, v14: Row, v15: list[Row], now: datetime) -> list[Row]:
    records = {}
    duplicates = set()
    for row in _load(folder, now):
        key = (players._key(row), row["phase"], row["intl_at"])
        if key in records:
            duplicates.add(key)
        records.setdefault(key, row)
    models = {players._key(r): r for r in v15}
    out = []
    for base in v14["rows"]:
        if base["scope"] != "v1.4" or not base.get("both") or not base.get("target"):
            continue
        row = {
            k: base[k]
            for k in (
                "game_pk",
                "kickoff_utc",
                "team",
                "local",
                "home",
                "away",
                "zone",
                "g",
                "g_first",
                "first_at",
                "intl_at",
                "score",
                "hit",
                "intl_price",
                "intl_book",
            )
            if k in base
        }
        row.update(
            A=True,
            B=None,
            C=None,
            D=None,
            E=None,
            fair=base["p"] if base["zone"] == "FAV" else 1 - base["c"],
            tw_reason=base["reason"],
        )
        if base["eligible"]:
            row["tw_price"] = base["price"]
        v = models.get(players._key(base), {})
        if not v.get("locked"):
            row["reasons"] = v.get("reasons") or ["缺球員資料"]
        else:
            row["B"] = all(v[k] for k in ("sp", "pen", "bat", "mc"))
            row["mc_prob"] = v["prob"]
            extra, why = _paired(base, v, records, duplicates)
            row.update(extra, reasons=why)
        out.append(row)
    return out
