"""Closing-line store, so CLV works for bets logged late.

CLV needs the reference (Pinnacle) fair price just before kickoff. That used to be
captured only for bets that already existed when the event was scanned, so a bet
logged after the last pre-kickoff scan - e.g. a Betfair offer that matched late and
was logged afterwards - ended up with no CLV.

Every scan now remembers the latest fair price for every outcome of events starting
within the next WINDOW_HOURS (free: the odds were already pulled). `fill_missing`
then gives any bet without a closing price the last snapshot taken before its
kickoff, and redoes CLV for bets that are already settled.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, ev_calculator

WINDOW_HOURS = 6
KEEP_DAYS = 5


def _path() -> Path:
    return Path(getattr(config, "CLOSING_LINES_FILE", "data/closing_lines.json"))


def load() -> dict:
    p = _path()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except ValueError:
            pass
    return {}


def save(store: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(store, separators=(",", ":"), sort_keys=True))


def betfair_fair_odds(event: dict, outcome: str, market_key: str = "h2h") -> float | None:
    """Betfair exchange's own closing view of an outcome: its best back prices with the
    (small) overround normalised away. Stored next to Pinnacle's price so, once there are
    enough games, we can see which of the two predicts results better (e.g. in NBL)."""
    book_prices, _ = ev_calculator._extract_book_prices(event, market_key)
    bf = book_prices.get("betfair_ex_au")
    if not bf or outcome not in bf or len(bf) < 2:
        return None
    total = sum(1 / p for p in bf.values())
    return round(total * bf[outcome], 3)      # 1 / ((1/price) / total)


def _key(event_id: str, market_key: str, outcome: str) -> str:
    return f"{event_id}|{market_key}|{outcome}"


def _start(commence_time: str) -> datetime:
    return datetime.fromisoformat(commence_time.replace("Z", "+00:00"))


def update(store: dict, events: list, sport_key: str, now: datetime | None = None) -> int:
    """Record the current fair odds of every outcome of events starting within
    WINDOW_HOURS. Returns how many entries were written."""
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(hours=WINDOW_HOURS)
    written = 0
    for event in events:
        try:
            start = _start(event["commence_time"])
        except (KeyError, ValueError):
            continue
        if not (now < start <= horizon):
            continue
        for market_key in config.get_markets_for_sport(sport_key).split(","):
            book_prices, _ = ev_calculator._extract_book_prices(event, market_key)
            for outcome, entry in ev_calculator._fair_probabilities(book_prices).items():
                if not entry or not entry.get("ref_prob"):
                    continue
                snap = {
                    "f": round(1 / entry["ref_prob"], 3),
                    "t": now.isoformat(timespec="seconds"),
                    "c": event["commence_time"],
                }
                if (bf := betfair_fair_odds(event, outcome, market_key)):
                    snap["b"] = bf
                store[_key(event["id"], market_key, outcome)] = snap
                written += 1
    return written


def prune(store: dict, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=KEEP_DAYS)
    for k in [k for k, v in store.items() if _start(v["c"]) < cutoff]:
        del store[k]


def fill_missing(ledger: dict, store: dict, recompute) -> list:
    """Give bets that have no closing price the last stored snapshot taken before
    kickoff. `recompute(bet)` redoes CLV for settled bets. Also keeps each bet's
    `closing_betfair_odds` (Betfair's own closing view) up to date from the same snapshot.
    Returns the bet ids whose Pinnacle closing price was filled."""
    filled = []
    for bid, b in ledger.items():
        snap = store.get(_key(b["event_id"], b.get("market_key", "h2h"), b["outcome"]))
        if not snap or snap["t"] >= b["commence_time"].replace("Z", "+00:00"):
            continue
        had_closing = bool(b.get("closing_fair_odds"))
        if not had_closing:
            b["closing_fair_odds"] = snap["f"]
            b["closing_captured_at"] = snap["t"]
        if snap.get("b"):
            b["closing_betfair_odds"] = snap["b"]
        if not had_closing:
            if b["status"] in ("won", "lost", "void"):
                recompute(b)
            filled.append(bid)
    return filled
