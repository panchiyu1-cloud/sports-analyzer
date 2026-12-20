"""T-10 v1.4 MLB sampler. The scout needs only the standard library.

The two jobs use fresh checkouts so an intervening phone upload can run.
Neither a late runner nor an old phone price is backdated to the desired time.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import budget
from .config import MODEL, ODDS_BUDGET_PATH, SNAPSHOT_DIR, Settings

log = logging.getLogger(__name__)
SLOTS = (11, 8)
PENDING = {"Scheduled", "Pre-Game", "Warmup"}
MAX_WAIT = 45  # seconds in the shared write queue
Card = dict[str, Any]


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else None


def _funded(now: datetime) -> bool:
    day = now.date()
    state = budget.load(ODDS_BUDGET_PATH, day)
    left = budget.allowance_today(state, day, extra=budget.PREGAME_EXTRA)
    return left is None or left >= 2


def _cards(snaps: list[Card]) -> list[tuple[Card, Card, datetime]]:
    """A moved or cancelled game in the newest slate suppresses its old listing."""
    seen: set[str] = set()
    cards = []
    for snap in reversed(snaps):
        for card in snap.get("games", []):
            pk = str(card.get("game_pk", ""))
            if not pk.isdecimal() or pk in seen:
                continue
            seen.add(pk)
            start = _stamp(card.get("kickoff_utc"))
            if start and card.get("status") in PENDING:
                cards.append((snap, card, start))
    return cards


def _needed(card: Card, start: datetime, slot: int) -> bool:
    """Never buy the same round twice, including when a phone upload bought it."""
    market = card.get("market") or {}
    goal = start - timedelta(minutes=slot)
    observed = _stamp((market.get("v14") or {}).get("observed"))
    for name in ("h2h", "spread"):
        block = market.get(name) or {}
        stamp = observed or _stamp(block.get("odds_at"))
        if (
            not block
            or block.get("stale")
            or stamp is None
            or abs((stamp - goal).total_seconds()) > 60
        ):
            return True
    return False


def _next(snaps: list[Card], now: datetime) -> tuple[datetime, int] | None:
    options = [
        (start, slot)
        for _, card, start in _cards(snaps)
        for slot in SLOTS
        if -50 <= (start - now).total_seconds() - slot * 60 <= 22 * 60
        and _needed(card, start, slot)
    ]
    return min(options, key=lambda x: x[0].timestamp() - 60 * x[1], default=None)


def scout() -> None:
    now = _now()
    paths = sorted(SNAPSHOT_DIR.glob("*/mlb.json"))[-2:]
    slot = _next([json.loads(p.read_text(encoding="utf-8")) for p in paths], now)
    if slot is None or not _funded(now):
        log.info("No upcoming MLB window or no remaining two-market allowance")
        return
    start, lead = slot
    # Wait outside the daily write lock. Allow setup time for the writer.
    time.sleep(max(0, (start - now).total_seconds() - lead * 60 - MAX_WAIT))
    log.info("MLB scheduled %s, first target T-%s", start.isoformat(), lead)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"start={int(start.timestamp())}\nslot={lead}\n")


def _confirmed(card: Card, start: datetime, goal: datetime) -> bool:
    """Reject fuzzy matches, the wrong half of a doubleheader, and cached fetches."""
    source = ((card.get("market") or {}).get("v14")) or {}
    observed = _stamp(source.get("observed"))
    scheduled = _stamp(source.get("scheduled"))
    return bool(
        observed
        and abs((observed - goal).total_seconds()) <= 60
        and scheduled
        and scheduled == start
        and source.get("home")
        and source.get("home") == card.get("home_key")
        and source.get("away")
        and source.get("away") == card.get("away_key")
    )


def _pair_upload(cards: list[Card], start: datetime, goal: datetime) -> list[Card]:
    """An upload can be in main before its normal comparison job gets the lock."""
    from . import pipeline as pipe
    from .analysis.taiwan import compare

    tw = pipe.taiwan
    cfg = replace(MODEL, value_threshold=MODEL.mlb_value_threshold)
    try:
        games, path, _ = tw.load_latest(pipe.TW_DIR, "baseball")
        if not path or not games:
            return []
        captured = (
            tw.captured_at(path)
            if tw.CANONICAL_UPLOAD.match(path.name)
            else tw._arrival_time(path, strict=True)
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        log.warning("Phone input unavailable (%s)", type(exc).__name__)
        return []
    if not captured or captured > _now() or abs((goal - captured).total_seconds()) > 60:
        return []
    paired = []
    for card in cards:
        old = card.get("tw") or {}
        previous = _stamp((old.get("v14") or {}).get("observed") or old.get("captured_at"))
        if previous and previous > captured:
            continue
        exact = [
            game
            for game in games
            if game.sport_id == tw.SPORT_IDS["baseball"]
            and game.kickoff == start
            and game.home_key == card["home_key"]
            and game.away_key == card["away_key"]
            and (not old.get("id") or str(old["id"]) == game.id)
        ]
        if len(exact) == 1:
            card["tw"] = compare(card, exact[0], captured, cfg)
            paired.append(card)
    return paired


def collect(start: datetime, slot: int, settings: Settings) -> int:
    """One batch for all games starting together. Budget is rechecked at purchase."""
    from . import pipeline as pipe
    from .http import Session

    if slot not in SLOTS or not settings.odds_api_key or "," in settings.odds_regions:
        log.warning("Need a clock slot, ODDS_API_KEY and one odds region")
        return 0
    now = _now()
    goal = start - timedelta(minutes=slot)
    wait = (goal - now).total_seconds()
    if wait < -50 or wait > MAX_WAIT or not _funded(now):
        return 0
    snaps = pipe._latest_snapshots("mlb", 2)
    candidates = [
        (snap, card)
        for snap, card, kickoff in _cards(snaps)
        if kickoff == start and _needed(card, start, slot)
    ]
    if not candidates:
        return 0
    # Keep the official check close to the target, with no long network retries.
    time.sleep(max(0, (goal - _now()).total_seconds() - 8))
    client = pipe.MlbClient(session=Session(timeout=7, max_retries=0, min_interval=0.5))
    verified: dict[str, Any] = {}
    for day in {snap["date"] for snap, _ in candidates}:
        try:
            for game in client.schedule(date.fromisoformat(day)):
                verified[str(game.game_pk)] = game
        except (pipe.requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            log.warning("Official schedule unavailable (%s)", type(exc).__name__)
            return 0
    due = []
    for _, card in candidates:
        current = verified.get(str(card["game_pk"]))
        if (
            current
            and current.status in PENDING
            and current.game_date == start
            and current.home == card.get("home")
            and current.away == card.get("away")
        ):
            due.append(card)
    if not due:
        log.info("No confirmed, unchanged starts at %s", start.isoformat())
        return 0

    time.sleep(max(0, (goal - _now()).total_seconds()))
    request = _now()
    if abs((request - goal).total_seconds()) > 50:
        return 0
    # The shared refresh routine mutates cards. Stage replacements separately
    # until their actual provider identifiers and timestamps have been checked.
    original = {str(card["game_pk"]): card for card in due}
    _, bought = pipe._buy_fresh(
        "mlb",
        [dict(c) for c in due],
        settings,
        request,
        MODEL,
        {"due": len(due)},
        essential_only=True,
    )
    fresh = [c for c in bought if _confirmed(c, start, goal)]
    if not fresh or abs((_now() - goal).total_seconds()) > 60:
        log.info("No fresh prices in T-%d window", slot)
        return 0
    paired = _pair_upload(fresh, start, goal)
    if paired:
        pipe.moves_mod.record(pipe.MOVES_DIR, pipe.moves_mod.tw_rows(paired, "mlb"))
    changed = set()
    for card in fresh:
        market = card["market"]
        card["t10"] = pipe.g_value_block(market, MODEL)
        card["t10v"] = pipe.t10_value_block(card, MODEL)
        card["notes"] = [x for x in card.get("notes", []) if "賠率" not in x]
        original[str(card["game_pk"])].update(card)
        changed.add(str(card["game_pk"]))
    pipe.moves_mod.record(pipe.MOVES_DIR, pipe.moves_mod.intl_rows(fresh, "mlb"))
    for snap in snaps:
        if any(parent is snap and str(card["game_pk"]) in changed for parent, card in candidates):
            pipe._write_snapshot(date.fromisoformat(snap["date"]), "mlb", snap)
    return len(fresh)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--start", type=int, help="scheduled first pitch, UTC epoch seconds")
    parser.add_argument("--slot", type=int, choices=SLOTS)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.gate:
        scout()
        return 0

    from . import pipeline as pipe

    if args.start and args.slot:
        target = datetime.fromtimestamp(args.start, UTC), args.slot
    else:
        target = _next(pipe._latest_snapshots("mlb", 2), _now())
    if target:
        settings = Settings.from_env(offline=True)
        if not settings.odds_api_key:
            raise SystemExit("Missing ODDS_API_KEY")
        count = collect(*target, settings)
        log.info("T-%d refreshed %d MLB game(s)", target[1], count)
        if count:
            pipe.render_latest()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
