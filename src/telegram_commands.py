"""Poll Telegram for commands you send back (e.g. '/bet 7f3a 50' after
placing a bet on an alert, or '/stats' for a running ROI summary). Uses a
stored offset so each run only processes messages it hasn't seen yet."""

import json
import re
import time
from pathlib import Path

import requests

from . import config

OFFSET_FILE = "data/telegram_offset.json"
# /bet <id> <stake> [@<price you actually got>] [again]  (@price and "again" in either order)
BET_PATTERN = re.compile(r"^/bet\s+([a-f0-9]+)\s+([\d.]+)((?:\s+(?:again|@\s*[\d.]+|on\s+[a-z0-9.]+))*)\s*$", re.IGNORECASE)
_BOOK_TOKEN = re.compile(r"\bon\s+([a-z0-9.]+)", re.IGNORECASE)
_PRICE_TOKEN = re.compile(r"@\s*([\d.]+)")


def _load_offset() -> int:
    p = Path(OFFSET_FILE)
    if not p.exists():
        return 0
    try:
        return json.loads(p.read_text()).get("offset", 0)
    except json.JSONDecodeError:
        return 0


def _save_offset(offset: int):
    p = Path(OFFSET_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"offset": offset}))


RETRY_DELAYS = (1, 3, 8)       # seconds between attempts; a Telegram hiccup shouldn't kill a whole scan


def telegram_request(method: str, url: str, **kwargs):
    """requests.get/post with retries on connection resets, timeouts and 5xx/429 (GitHub's runners
    occasionally get 'Connection reset by peer' from Telegram, which used to abort the whole scan)."""
    kwargs.setdefault("timeout", 15)
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            resp = requests.request(method, url, **kwargs)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < len(RETRY_DELAYS):
                time.sleep(max(RETRY_DELAYS[attempt], float(resp.headers.get("Retry-After", 0) or 0)))
                continue
            resp.raise_for_status()
            return resp
        except (requests.ConnectionError, requests.Timeout) as e:
            if attempt >= len(RETRY_DELAYS):
                raise
            print(f"  Telegram {method} failed ({type(e).__name__}); retry {attempt + 1}/{len(RETRY_DELAYS)}")
            time.sleep(RETRY_DELAYS[attempt])


def get_new_messages() -> list[str]:
    """Return new message texts from the configured chat since the last
    processed update, and advance the stored offset so they aren't re-read
    on the next run."""
    offset = _load_offset()
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/getUpdates"
    resp = telegram_request("GET", url, params={"offset": offset, "timeout": 0})
    updates = resp.json().get("result", [])

    texts = []
    max_update_id = offset - 1
    for update in updates:
        max_update_id = max(max_update_id, update["update_id"])
        msg = update.get("message", {})
        chat_id = str(msg.get("chat", {}).get("id", ""))
        text = msg.get("text", "")
        if chat_id == str(config.TELEGRAM_CHAT_ID) and text:
            texts.append(text.strip())

    if updates:
        _save_offset(max_update_id + 1)
    return texts


def parse_bet_command(text: str):
    """Return (short_id, stake) if text matches '/bet <id> <stake>', else None."""
    m = BET_PATTERN.match(text)
    if not m:
        return None
    return m.group(1).lower(), float(m.group(2))


def is_bet_again(text: str) -> bool:
    """True for '/bet <id> <stake> again' - deliberately logging a second bet on a pick."""
    m = BET_PATTERN.match(text)
    return bool(m and re.search(r"\bagain\b", m.group(3), re.IGNORECASE))


def parse_bet_price(text: str):
    """The '@<price>' in '/bet <id> <stake> @1.65' (price you actually got), else None."""
    m = BET_PATTERN.match(text)
    if not m:
        return None
    pm = _PRICE_TOKEN.search(m.group(3))
    try:
        return float(pm.group(1)) if pm else None
    except ValueError:
        return None


def parse_bet_book(text: str):
    """The book named in '/bet <id> <stake> [@price] on nextbet' (lower-case, as typed), else None."""
    m = BET_PATTERN.match(text)
    if not m:
        return None
    bm = _BOOK_TOKEN.search(m.group(3))
    return bm.group(1).lower() if bm else None


PRICE_PATTERN = re.compile(r"^/price\s+([0-9a-f]+(?:-\d+)?)\s+@?\s*([\d.]+)\s*$", re.IGNORECASE)


def parse_price_command(text: str):
    """'/price <bet id> <price>' -> (id, price): correct the price on an already-logged bet."""
    m = PRICE_PATTERN.match(text.strip())
    if not m:
        return None
    try:
        return m.group(1).lower(), float(m.group(2))
    except ValueError:
        return None


SETTLE_PATTERN = re.compile(
    r"^/(?:settle\s+(?P<id1>[0-9a-f]+(?:-\d+)?)\s+(?P<res1>won|win|lost|loss|lose|void)"
    r"|(?P<res2>won|lost|void)\s+(?P<id2>[0-9a-f]+(?:-\d+)?))\s*$", re.IGNORECASE)


def parse_settle_command(text: str):
    """'/settle 5b88 won' or '/won 5b88' (also /lost, /void) -> (id, 'won'|'lost'|'void'),
    else None. For bets the bot can't settle itself (boxing, MMA, cricket)."""
    m = SETTLE_PATTERN.match(text.strip())
    if not m:
        return None
    sid = (m.group("id1") or m.group("id2")).lower()
    res = (m.group("res1") or m.group("res2")).lower()
    res = {"win": "won", "loss": "lost", "lose": "lost"}.get(res, res)
    return sid, res


HELP_TEXT = (
    "👋 EV bot - I message you +EV bets and track the ones you place. Commands:\n"
    "\n"
    "Logging a bet\n"
    "/bet <id> <stake> - log a bet from an alert (add @<price> if you got a different price, "
    "on <book> if it was placed elsewhere, again for a second bet on the same pick)\n"
    "/price <id> <price> - fix the price on a logged bet\n"
    "/settle <id> won|lost|void - settle by hand (boxing, MMA, cricket, tennis totals/handicaps)\n"
    "\n"
    "Betfair offers not matched yet\n"
    "/offer <id> <stake> @<price> - watch it; I message you when it looks matched, and once ~40 min before the start if not\n"
    "/offers - list watched offers   ·   /offer <id> cancel - stop\n"
    "\n"
    "Reports\n"
    "/open - open bets   ·   /stats - results and CLV   ·   /record - record by sport\n"
    "/breakdown [price|book|sport|market|flag] - results by slice\n"
    "/suppressed - picks I skipped   ·   /books - book coverage   ·   /bookquality - margins vs Pinnacle\n"
    "/quotes <team> - current prices for a team\n"
    "/prompt - a ready-to-paste prompt for asking Claude to sweep for arbs\n"
    "\n"
    "/help - this list"
)


ARB_PROMPT = (
    "Pull the latest ev-bot repo and run `python scripts/arb_sweep.py`. List any cross-book arbs and "
    "near misses (best price per side across Betfair, Sportsbet, NextBet and TAB, after Betfair commission). "
    "For anything above 2%, give the stakes for a $250 outlay and the /bet commands. "
    "Tell me how old the scan is and whether the price has moved since the last alert."
)


def is_prompt_command(text: str) -> bool:
    return text.strip().lower().split("@")[0] == "/prompt"


def is_help_command(text: str) -> bool:
    return text.strip().lower().split("@")[0] in ("/start", "/help")


def is_open_command(text: str) -> bool:
    return text.strip().lower() in ("/open", "/outstanding")


def is_suppressed_command(text: str) -> bool:
    return text.strip().lower() in ("/suppressed", "/toogood")


def parse_books_command(text: str):
    """'/books' -> "" (summary); '/books pinnacle' -> "pinnacle"; anything else -> None."""
    t = text.strip()
    head, _, rest = t.partition(" ")
    if head.lower().split("@")[0] not in ("/books", "/coverage"):
        return None
    return rest.strip()


def parse_bookquality_command(text: str):
    """'/bookquality' -> "" ; '/bookquality nba' -> "nba" ; anything else -> None."""
    head, _, rest = text.strip().partition(" ")
    if head.lower().split("@")[0] not in ("/bookquality", "/margins"):
        return None
    return rest.strip()


def parse_quotes_command(text: str):
    """'/quotes' -> "" ; '/quotes knicks' -> "knicks" ; anything else -> None."""
    head, _, rest = text.strip().partition(" ")
    if head.lower().split("@")[0] != "/quotes":
        return None
    return rest.strip()


def is_record_command(text: str) -> bool:
    return text.strip().lower() in ("/record", "/sports")


def is_stats_command(text: str) -> bool:
    return text.strip().lower() == "/stats"


def send_message(text: str):
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    telegram_request("POST", url, json={"chat_id": config.TELEGRAM_CHAT_ID, "text": text})


def parse_breakdown_command(text: str):
    """'/breakdown' -> "all"; '/breakdown sport' -> "sport"; else None."""
    parts = text.strip().lower().split()
    if not parts or parts[0] != "/breakdown":
        return None
    return parts[1] if len(parts) > 1 else "all"
