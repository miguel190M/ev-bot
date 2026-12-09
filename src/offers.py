"""Betfair back offers that haven't matched yet.

The bot can't see your Betfair account, but it can see Betfair's best back price in the
odds feed. A back offer at price P that is still unmatched means the market's best back
price is below P. Once the feed shows the best back price at or above P, a lay at P or
better exists, so the offer must have been matched. That is the signal used here.

Commands (see telegram_commands.parse_offer_command):
    /offer <alert id> <stake> @<price>   start watching an offer you've just placed
    /offer <alert id> cancel             stop watching it
    /offers                              list what is being watched

If it's still unmatched ~90 and ~30 minutes before the start you get a reminder to reprice (re-send /offer with the new
price; that replaces the watch). When the offer looks matched you get a message with the /bet command to log it, and if the
event starts first you get a "never saw it reach your price" message. Matching is checked on
every scan that prices the event, so a spike between two scans can be missed.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import config, ev_calculator

BOOK_KEY = "betfair_ex_au"
OFFER_PATTERN = re.compile(r"^/offer\s+([a-f0-9]+)\s+(?:([\d.]+)\s*@\s*([\d.]+)|(cancel))\s*$", re.IGNORECASE)


def parse_offer_command(text: str):
    """('<id>', stake, price) for '/offer <id> <stake> @<price>'; ('<id>', None, None) for
    '/offer <id> cancel'; None if the text isn't an /offer command."""
    m = OFFER_PATTERN.match(text.strip())
    if not m:
        return None
    if m.group(4):
        return m.group(1).lower(), None, None
    return m.group(1).lower(), float(m.group(2)), float(m.group(3))


def is_offers_command(text: str) -> bool:
    return text.strip().lower() in ("/offers", "/pending")


def _path() -> Path:
    return Path(getattr(config, "OFFERS_FILE", "data/offers.json"))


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
    p.write_text(json.dumps(store, indent=2, sort_keys=True))


def add(store: dict, sid: str, stake: float, price: float, opp: dict, now: datetime | None = None) -> str | None:
    """Start watching an offer. Returns an error message, or None if it was added."""
    if opp.get("market_key", "h2h") != "h2h":
        return "Betfair is only priced for head-to-head in the odds feed, so I can't watch that offer."
    if not (1.01 <= price <= 1000):
        return f"Price {price:g} doesn't look right (decimal odds, e.g. /offer {sid} 20 @2.15)."
    if stake <= 0:
        return "Stake must be above zero."
    store[sid] = {
        "event_id": opp["event_id"], "sport_key": opp["sport_key"], "market_key": "h2h",
        "outcome": opp["outcome"], "home_team": opp.get("home_team"), "away_team": opp.get("away_team"),
        "commence_time": opp["commence_time"], "stake": stake, "price": price,
        "created_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "status": "waiting", "last_seen": None,
    }
    return None


def waiting(store: dict) -> dict:
    return {k: v for k, v in store.items() if v.get("status") == "waiting"}


def sports_to_keep_fresh(store: dict, now: datetime, window_hours: float) -> set:
    """Sports with a waiting offer that starts soon: scan them every run, like open bets."""
    out = set()
    for o in waiting(store).values():
        hrs = (datetime.fromisoformat(o["commence_time"].replace("Z", "+00:00")) - now).total_seconds() / 3600
        if 0 <= hrs <= window_hours:
            out.add(o["sport_key"])
    return out


def _matchup(o: dict) -> str:
    return f"{o['away_team']} @ {o['home_team']}" if o.get("away_team") else (o.get("home_team") or "")


def check_event(store: dict, event: dict, now: datetime | None = None) -> list:
    """Compare Betfair's best back price on this event with waiting offers. Returns
    [(offer id, message)] for offers that now look matched (they are marked 'matched')."""
    now = now or datetime.now(timezone.utc)
    notices = []
    mine = {k: o for k, o in waiting(store).items() if o["event_id"] == event.get("id")}
    if not mine:
        return notices
    book_prices, _ = ev_calculator._extract_book_prices(event, "h2h")
    bf = book_prices.get(BOOK_KEY, {})
    for sid, o in mine.items():
        price = bf.get(o["outcome"])
        if price is None:
            continue
        o["last_seen"] = price
        if price >= o["price"]:
            o["status"] = "matched"
            o["matched_seen_at"] = now.isoformat(timespec="seconds")
            notices.append((sid, (
                f"🔔 Betfair offer probably matched: ${o['stake']:g} on {o['outcome']} @ {o['price']:g} "
                f"({_matchup(o)}). Betfair's best back price is now {price:g}.\n"
                f"Log it: /bet {sid} {o['stake']:g} @{o['price']:g} on betfair")))
    return notices


def remind(store: dict, now: datetime | None = None) -> list:
    """Offers still waiting shortly before the start: nudge once per threshold in
    config.OFFER_REMIND_MINUTES so you can decide whether to move the price. If a scan jumps
    past several thresholds at once, only one reminder goes out."""
    now = now or datetime.now(timezone.utc)
    thresholds = sorted(config.OFFER_REMIND_MINUTES)
    notices = []
    for sid, o in waiting(store).items():
        mins = (datetime.fromisoformat(o["commence_time"].replace("Z", "+00:00")) - now).total_seconds() / 60
        if mins <= 0:
            continue
        due = [t for t in thresholds if mins <= t and t not in o.get("reminded", [])]
        if not due:
            continue
        o["reminded"] = sorted(set(o.get("reminded", [])) | {t for t in thresholds if mins <= t})
        gap = f"Betfair best back is {o['last_seen']:g} vs your {o['price']:g}." if o.get("last_seen") else "I haven't seen a Betfair price for it yet."
        notices.append((sid, (
            f"⏰ Betfair offer still unmatched, starts in ~{mins:.0f} min: ${o['stake']:g} on {o['outcome']} @ {o['price']:g} "
            f"({_matchup(o)}). {gap}\n"
            f"Reprice on Betfair, then tell me the new price: /offer {sid} {o['stake']:g} @<new price>  (or /offer {sid} cancel)")))
    return notices


def expire(store: dict, now: datetime | None = None) -> list:
    """Offers still waiting when their event has started: tell the user once."""
    now = now or datetime.now(timezone.utc)
    notices = []
    for sid, o in waiting(store).items():
        if datetime.fromisoformat(o["commence_time"].replace("Z", "+00:00")) > now:
            continue
        o["status"] = "expired"
        seen = f" Last Betfair price I saw: {o['last_seen']:g}." if o.get("last_seen") else ""
        notices.append((sid, (
            f"⌛ Betfair offer never reached your price: ${o['stake']:g} on {o['outcome']} @ {o['price']:g} "
            f"({_matchup(o)}) - the event has started.{seen} It may have matched between scans, so check Betfair; "
            f"if it did, /bet {sid} {o['stake']:g} @{o['price']:g} on betfair")))
    return notices


def prune(store: dict, now: datetime | None = None, keep_days: int = 3) -> None:
    now = now or datetime.now(timezone.utc)
    for k in [k for k, o in store.items() if o.get("status") != "waiting"
              and (now - datetime.fromisoformat(o["commence_time"].replace("Z", "+00:00"))).days >= keep_days]:
        del store[k]


def list_text(store: dict) -> str:
    w = waiting(store)
    if not w:
        return "No Betfair offers being watched. Add one with /offer <alert id> <stake> @<price>."
    lines = ["⏳ Betfair offers being watched:"]
    for sid, o in sorted(w.items(), key=lambda kv: kv[1]["commence_time"]):
        seen = f" (Betfair now {o['last_seen']:g})" if o.get("last_seen") else ""
        lines.append(f"  {sid} · {o['outcome']} ${o['stake']:g} @ {o['price']:g}{seen} · {_matchup(o)}")
    return "\n".join(lines)
