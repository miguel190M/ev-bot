"""Bet ledger: log bets the user actually placed after seeing an alert, and
resolve them automatically once the game finishes, using the Odds API's
scores endpoint. This is what lets /stats report real, realized ROI instead
of just alerted-but-unacted-on EV.

Two files back this:
  data/alert_candidates.json - every alerted opportunity, keyed by a short id,
    kept only until its event starts (you can't meaningfully log a pre-game
    bet on something already underway).
  data/bets.json - bets actually logged via /bet, keyed by the same short id
    (or a suffixed variant on id collision), each with a status of
    open / won / lost / void.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ALERTS_FILE = "data/alert_candidates.json"
BETS_FILE = "data/bets.json"
DIGEST_STATE_FILE = "data/digest_state.json"
ARCHIVE_FILE = "data/bets_archive_pre_pinnacle.json"   # pre-Pinnacle-era bets, kept out of all stats


def _load(path):
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}


def _save(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2))


def load_candidates() -> dict:
    return _load(ALERTS_FILE)


def save_candidates(candidates: dict):
    _save(ALERTS_FILE, candidates)


def short_id(opp: dict, existing: dict) -> str:
    """A short, stable id derived from the opportunity, long enough to avoid
    colliding with whatever's currently in `existing`."""
    base = f"{opp['event_id']}:{opp['bookmaker_key']}:{opp['outcome']}"
    digest = hashlib.sha1(base.encode()).hexdigest()
    for length in (4, 5, 6, 8, 12):
        candidate = digest[:length]
        if candidate not in existing:
            return candidate
    return digest  # astronomically unlikely fallback


def register_candidate(opp: dict, candidates: dict) -> str:
    """Store this alerted opportunity so a later /bet command can reference
    it by a short id, and return that id."""
    # A pick that's alerted again (its edge improved) keeps the id it already has, so the
    # chat doesn't fill up with several ids for one bet and an old /bet command still works.
    for sid, c in candidates.items():
        if (c.get("event_id") == opp.get("event_id") and c.get("bookmaker_key") == opp.get("bookmaker_key")
                and c.get("outcome") == opp.get("outcome") and c.get("market_key", "h2h") == opp.get("market_key", "h2h")
                and bool(c.get("arb")) == bool(opp.get("arb"))):
            candidates[sid] = opp
            return sid
    sid = short_id(opp, candidates)
    candidates[sid] = opp
    return sid


def prune_candidates(candidates: dict, now_iso: str, grace_hours: float = 24):
    """Drop candidates whose event started more than `grace_hours` ago - not
    the instant it starts. There's normal, expected delay between placing a
    bet and getting around to sending the /bet confirmation (mid-game,
    after work, whenever you next check your phone), and that delay
    shouldn't silently break the lookup just because the game has already
    kicked off."""
    now = datetime.fromisoformat(now_iso)
    cutoff = (now - timedelta(hours=grace_hours)).isoformat()
    for sid in list(candidates.keys()):
        if candidates[sid]["commence_time"] < cutoff:
            del candidates[sid]


def load_bets() -> dict:
    return _load(BETS_FILE)


def save_bets(bets: dict):
    _save(BETS_FILE, bets)


def archive_before(ledger: dict, cutoff_iso: str, archive_path: str | None = None) -> list:
    """Move bets that kicked off before `cutoff_iso` out of the live ledger into the
    archive file (merged, never overwritten), so stats only cover the current model.
    Returns the archived ids (idempotent: later runs find nothing older)."""
    old = {bid: b for bid, b in ledger.items() if b.get("commence_time", "9") < cutoff_iso}
    if not old:
        return []
    path = archive_path or ARCHIVE_FILE
    archive = _load(path)
    archive.update(old)
    _save(path, archive)          # written first: if this fails, nothing is dropped from the ledger
    for bid in old:
        del ledger[bid]
    return sorted(old)


def load_digest_state() -> dict:
    return _load(DIGEST_STATE_FILE)


def save_digest_state(state: dict):
    _save(DIGEST_STATE_FILE, state)


def _lead_hours(opp: dict) -> float | None:
    """Hours between the alert/digest flagging this pick and kickoff - i.e.
    how early the price was taken. Placement time itself isn't known (only
    when /bet was sent), so the flag time is the best proxy."""
    if not opp.get("alerted_at"):
        return None
    start = datetime.fromisoformat(opp["commence_time"].replace("Z", "+00:00"))
    flagged = datetime.fromisoformat(opp["alerted_at"])
    return round((start - flagged).total_seconds() / 3600, 1)


def find_logged(opp: dict, ledger: dict, scope: str = "outcome") -> str | None:
    """Id of an already-logged bet on this same pick, else None. scope="outcome":
    same event + market + outcome at any bookmaker; scope="book": same bookmaker too."""
    for bid, b in ledger.items():
        if (b.get("event_id") != opp.get("event_id")
                or b.get("market_key", "h2h") != opp.get("market_key", "h2h")
                or b.get("outcome") != opp.get("outcome")):
            continue
        if scope == "book" and b.get("alert_bookmaker_title", b.get("bookmaker_title")) != opp.get("bookmaker_title"):
            continue
        return bid
    return None


def drop_logged(opps: list[dict], ledger: dict) -> list[dict]:
    """Remove picks you've already bet on (per config.DEDUPE_LOGGED_BETS)."""
    from . import config
    scope = config.DEDUPE_LOGGED_BETS
    if scope not in ("outcome", "book"):
        return opps
    return [o for o in opps if find_logged(o, ledger, scope) is None]


def is_opposing(opp: dict, bet: dict) -> bool:
    """True if `bet` (an open bet) is on the other side of the same market as `opp`.
    Totals only oppose at the same line (Over 224.5 vs Under 224.5); spreads only
    oppose at the mirrored line (Celtics -5.5 vs Lakers +5.5); other markets
    oppose on any different outcome."""
    from .ev_calculator import split_outcome
    if (bet.get("status") != "open" or bet.get("event_id") != opp.get("event_id")
            or bet.get("market_key", "h2h") != opp.get("market_key", "h2h")
            or bet.get("outcome") == opp.get("outcome")):
        return False
    (n1, p1), (n2, p2) = split_outcome(opp["outcome"]), split_outcome(bet["outcome"])
    if opp.get("market_key") == "spreads":
        return n1 != n2 and p1 is not None and p2 is not None and abs(p1 + p2) < 1e-9
    if p1 is not None or p2 is not None:
        return p1 == p2
    return True


def drop_opposing(opps: list[dict], ledger: dict) -> list[dict]:
    """Remove +EV picks on the other side of a game you already hold a bet on
    (arbitrage hedges are added separately and are not affected)."""
    open_bets = [b for b in ledger.values() if b.get("status") == "open"]
    return [o for o in opps if not any(is_opposing(o, b) for b in open_bets)]


def set_taken_price(bet: dict, price: float) -> None:
    """Record the price you actually got (it can differ from the alert's). The edge
    is recomputed against the same fair odds, and if the bet is already settled its
    profit and CLV are redone at the new price. The alert's own figures are kept."""
    comm = bet.get("commission", 0.0)
    if "alert_price" not in bet:
        bet["alert_price"] = bet["price"]
        bet["alert_ev_pct"] = bet.get("ev_pct")
    ev = bet.get("alert_ev_pct")
    bet["price"] = price
    if ev is not None:
        fair = _effective_price(bet["alert_price"], comm) / (1 + ev / 100)
        bet["ev_pct"] = round((_effective_price(price, comm) / fair - 1) * 100, 2)
    if bet.get("status") in ("won", "lost"):
        _apply_win_loss(bet, won=(bet["status"] == "won"))
    if bet.get("status") in ("won", "lost", "void"):
        bet["clv_pct"] = compute_clv_pct(bet)
        bet["net_clv_pct"] = compute_net_clv_pct(bet)


def place_bet(sid: str, stake: float, opp: dict, bets: dict, price: float | None = None,
              book: tuple | None = None) -> tuple[str, dict]:
    """Record a new bet against an alerted opportunity. Returns (bet_id, bet).
    `book` = (key, title, commission) when you placed it somewhere other than the
    alerted book (e.g. NextBet): the bet is booked there, with that book's commission."""
    bet_id = sid if sid not in bets else f"{sid}-{sum(1 for k in bets if k.startswith(sid))}"
    bet = {
        "event_id": opp["event_id"],
        "sport_key": opp["sport_key"],
        "commence_time": opp["commence_time"],
        "home_team": opp.get("home_team"),
        "away_team": opp.get("away_team"),
        "market_key": opp.get("market_key", "h2h"),
        "bookmaker_title": opp["bookmaker_title"],
        "outcome": opp["outcome"],
        "price": opp["price"],
        "commission": opp.get("commission", 0.0),
        "ev_pct": opp["ev_pct"],
        "anchor": opp["anchor"],
        "sharp_disagreement": opp.get("sharp_disagreement", False),
        "large_edge": opp.get("large_edge", False),  # alerted despite exceeding MAX_EV_PCT (tracked separately)
        "arb_hedge": bool(opp.get("arb")),  # the second leg of an arbitrage against a bet you held
        "stake": stake,
        "status": "open",
        "profit": None,
        # Segment tags for /breakdown (see src/breakdown.py)
        "source": opp.get("source", "live"),  # "live" alert or "daily_digest"
        "bookmaker_key": opp.get("bookmaker_key"),
        "alerted_at": opp.get("alerted_at"),
        "lead_hours": _lead_hours(opp),
        "logged_at": datetime.now(timezone.utc).isoformat(),
    }
    if book is not None and (book[1] != bet["bookmaker_title"] or abs(book[2] - bet["commission"]) > 1e-12):
        key, title, comm = book
        fair = _effective_price(bet["price"], bet["commission"]) / (1 + bet["ev_pct"] / 100)
        bet["alert_bookmaker_title"] = bet["bookmaker_title"]      # the book the alert was for
        bet["bookmaker_title"], bet["bookmaker_key"], bet["commission"] = title, key, comm
        bet["ev_pct"] = round((_effective_price(bet["price"], comm) / fair - 1) * 100, 2)   # edge net of the new book's commission
    if price is not None and abs(price - bet["price"]) > 1e-9:
        set_taken_price(bet, price)
    bets[bet_id] = bet
    return bet_id, bet


def _effective_price(price: float, commission: float) -> float:
    """Decimal price after commission on net winnings - identical logic to
    ev_calculator's version, duplicated here rather than imported to avoid
    a cross-module dependency for one line of math."""
    return 1 + (price - 1) * (1 - commission)


def compute_clv_pct(bet: dict) -> float | None:
    """Closing Line Value: how the price you got compares to the reference
    market's fair line right before kickoff (see ev_calculator's
    get_reference_fair_odds, captured each time this bet's event gets
    re-scanned as game time approaches). Positive means you beat the
    closing line - the market moved toward your side after you bet, which
    is the strongest available signal of a genuine edge at low sample
    sizes, well before win/loss numbers mean much on their own. None if no
    closing snapshot was ever captured (e.g. the event's whole pre-game
    window happened to fall in the sleep window, or a run was missed).

    This is calculated on the RAW quoted price deliberately - it answers
    "was my price call good", independent of what it costs to bet through
    a given venue. See compute_net_clv_pct for the commission-adjusted
    version, which answers a different question: how much of that edge
    actually survives the fee."""
    closing = bet.get("closing_fair_odds")
    if not closing:
        return None
    return round((bet["price"] / closing - 1) * 100, 2)


def compute_net_clv_pct(bet: dict) -> float | None:
    """Same comparison as compute_clv_pct, but using the price you'd
    actually realize after commission (0 for books like Sportsbet that
    don't charge one). Always <= the raw CLV for any commission-charging
    bet, since commission only ever reduces the effective price - and the
    gap can be large: on NRL's 10% rate specifically, raw CLV can overstate
    the real, fee-adjusted edge by more than 2x."""
    closing = bet.get("closing_fair_odds")
    if not closing:
        return None
    effective_price = _effective_price(bet["price"], bet.get("commission", 0.0))
    return round((effective_price / closing - 1) * 100, 2)


def _apply_win_loss(bet: dict, won: bool):
    """Shared profit math for a decided (non-void) bet, used by both the
    h2h and totals resolution paths."""
    if won:
        bet["status"] = "won"
        commission = bet.get("commission", 0.0)
        gross_profit = bet["stake"] * (bet["price"] - 1)
        bet["profit"] = round(gross_profit * (1 - commission), 2)
    else:
        bet["status"] = "lost"
        # a bonus bet (bet["bonus_stake"] of the stake) risks no cash: a loss costs only the cash part
        bet["profit"] = round(-(bet["stake"] - bet.get("bonus_stake", 0.0)), 2)


def is_three_way_sport(sport_key: str) -> bool:
    """Sports whose h2h market has a Draw outcome, so a draw is a loss for a team bet."""
    return sport_key.startswith("soccer_")


def fix_soccer_draw_voids(ledger: dict) -> list:
    """One-off repair: soccer bets on a team that were auto-voided when the match
    was drawn (old behaviour) are really losses. An auto-void on a soccer h2h bet
    can only have come from a draw. Manually settled bets are left alone.
    Returns the ids fixed (idempotent - nothing left to fix on later runs)."""
    fixed = []
    for bid, b in ledger.items():
        if (b.get("status") == "void" and is_three_way_sport(b.get("sport_key", ""))
                and b.get("market_key", "h2h") == "h2h" and b.get("outcome") != "Draw"
                and not b.get("settled_by")):
            _apply_win_loss(b, won=False)
            fixed.append(bid)
    return fixed


def _resolve_h2h(bet: dict, home_score: int, away_score: int):
    home, away = bet.get("home_team"), bet.get("away_team")
    if home_score > away_score:
        winner = home
    elif away_score > home_score:
        winner = away
    else:
        winner = "Draw"  # only a real outcome to bet on in sports like soccer

    if bet["outcome"] == winner:
        _apply_win_loss(bet, won=True)
    elif winner == "Draw" and is_three_way_sport(bet.get("sport_key", "")):
        # soccer h2h is 3-way (home / draw / away): a draw loses a bet on either team
        _apply_win_loss(bet, won=False)
    elif winner == "Draw":
        # a tie happened but this market never offered "Draw" as a bettable
        # outcome (e.g. NBA/NFL/AFL/NRL/tennis) - can't score this cleanly
        bet["status"] = "void"
        bet["profit"] = 0.0
    else:
        _apply_win_loss(bet, won=False)


def _resolve_totals(bet: dict, home_score: int, away_score: int):
    """Outcome is stored as e.g. 'Over 224.5' (see ev_calculator._outcome_key) -
    split it back into side and line, then compare to the actual combined
    score."""
    side, _, point_str = bet["outcome"].partition(" ")
    point = float(point_str)
    total = home_score + away_score

    if total == point:
        bet["status"] = "void"  # push - exact tie on the total, stake returned
        bet["profit"] = 0.0
        return

    won = (total > point and side == "Over") or (total < point and side == "Under")
    _apply_win_loss(bet, won)


def _resolve_spreads(bet: dict, home_score: int, away_score: int):
    """Handicap bet. Outcome is stored as e.g. 'Boston Celtics -5.5' (team + signed
    line): the team's score plus the line is compared with the opponent's score.
    Exactly level is a push (void, stake returned)."""
    from .ev_calculator import split_outcome
    team, point = split_outcome(bet["outcome"])
    if point is None:
        raise ValueError(f"spread outcome has no line: {bet['outcome']!r}")
    mine, theirs = (home_score, away_score) if team == bet.get("home_team") else (away_score, home_score)
    adjusted = mine + point
    if adjusted == theirs:
        bet["status"] = "void"
        bet["profit"] = 0.0
        return
    _apply_win_loss(bet, adjusted > theirs)


def settle_manually(bet: dict, result: str) -> None:
    """Settle a bet by hand (result: 'won' | 'lost' | 'void') - for sports whose
    results the scores API can't provide. Same profit/CLV math as auto-settling."""
    if result == "void":
        bet["status"] = "void"
        bet["profit"] = 0.0
    else:
        _apply_win_loss(bet, won=(result == "won"))
    bet["settled_manually"] = True
    bet["clv_pct"] = compute_clv_pct(bet)
    bet["net_clv_pct"] = compute_net_clv_pct(bet)


def resolve_bet(bet: dict, final_scores: dict) -> bool:
    """final_scores: {team_name: int_score}. Mutates bet in place if it can
    be resolved. Returns True if the bet's status changed."""
    home, away = bet.get("home_team"), bet.get("away_team")
    if home not in final_scores or away not in final_scores:
        return False
    if bet.get("sport_key", "").startswith("tennis_") and bet.get("market_key", "h2h") != "h2h":
        return False   # the feed's tennis scores are sets, not games: settle totals/handicaps by hand

    home_score, away_score = final_scores[home], final_scores[away]
    if bet.get("market_key") == "totals":
        _resolve_totals(bet, home_score, away_score)
    elif bet.get("market_key") == "spreads":
        _resolve_spreads(bet, home_score, away_score)
    else:
        _resolve_h2h(bet, home_score, away_score)

    bet["clv_pct"] = compute_clv_pct(bet)  # independent of win/loss - it's about price movement, not outcome
    bet["net_clv_pct"] = compute_net_clv_pct(bet)
    return True


def compute_stats(bets: dict) -> dict:
    won = [b for b in bets.values() if b["status"] == "won"]
    lost = [b for b in bets.values() if b["status"] == "lost"]
    void = [b for b in bets.values() if b["status"] == "void"]
    open_bets = [b for b in bets.values() if b["status"] == "open"]

    # Void bets (a tie on a market that never offered "Draw") never had stake
    # genuinely at risk, so they're excluded from win/loss and ROI math -
    # counted as resolved, but kept separate from the profit calculation.
    decided = won + lost
    total_staked = sum(b["stake"] - b.get("bonus_stake", 0.0) for b in decided)   # bonus bets risk no cash
    total_profit = sum(b["profit"] for b in decided)
    roi = (total_profit / total_staked * 100) if total_staked > 0 else 0.0

    # CLV applies across won/lost/void alike - it's about price movement,
    # not outcome, so a void bet still tells you whether you beat the line.
    resolved_all = won + lost + void
    clv_values = [b["clv_pct"] for b in resolved_all if b.get("clv_pct") is not None]
    avg_clv = round(sum(clv_values) / len(clv_values), 2) if clv_values else None
    net_clv_values = [b["net_clv_pct"] for b in resolved_all if b.get("net_clv_pct") is not None]
    avg_net_clv = round(sum(net_clv_values) / len(net_clv_values), 2) if net_clv_values else None

    return {
        "resolved_count": len(decided) + len(void),
        "open_count": len(open_bets),
        "wins": len(won),
        "losses": len(lost),
        "voids": len(void),
        "total_staked": round(total_staked, 2),
        "total_profit": round(total_profit, 2),
        "roi_pct": round(roi, 2),
        "avg_clv_pct": avg_clv,
        "clv_sample_size": len(clv_values),
        "avg_net_clv_pct": avg_net_clv,
    }
