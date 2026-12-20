"""
+EV detection for a set of bettable bookmakers: every OTHER bookmaker acts
purely as the reference market, and only prices from config.BETTABLE_BOOKS
are ever evaluated or alerted on.

This generalizes the earlier Betfair-only design to any number of books you
can actually place bets through (e.g. Betfair Exchange AND Sportsbet). The
reasoning is the same either way: a bettable book's own price can't be
compared to a "fair line" that already includes it, so all bettable books
are excluded from the consensus - only the remaining, non-bettable books
build the fair-value line that gets checked against.

Multiple markets: an event can carry more than one market (h2h, and totals
for sports configured in config.SPORT_MARKET_OVERRIDES). Each market is
evaluated completely independently - a moneyline fair line and a totals
fair line are unrelated bets, so mixing them into one consensus would be
meaningless. Outcomes within a market are identified by name AND line where
a line exists (e.g. "Over 224.5"), since different books quoting "Over" at
different points are not the same bet - comparing them directly would
silently compare unrelated wagers. The practical effect: totals alerts will
fire less often than moneyline ones, since fewer books tend to agree on the
exact same line. That's correct, careful behavior, not a bug.

Commission: Betfair charges commission on NET WINNINGS only (see
config.get_commission_rate). The EV% here is always calculated on the
commission-adjusted payout, not the raw quoted price - a bet that looks
like a solid edge on Betfair's displayed odds can be barely breakeven once
its cut comes out, especially on NRL's much higher rate. `price` in the
resulting opportunity is still the RAW quoted price (what you'll actually
see and click), so the two are reported side by side rather than one
silently overwriting the other.

EV% = (commission-adjusted payout on a bettable book's price x
       fair probability) - 1
where the fair probability is the sharp book's (Pinnacle) de-vigged line when
it quotes the outcome, else the retail median consensus - see _fair_probabilities.
"""

import statistics

from . import config


def _power_devig(implied: dict[str, float]) -> dict[str, float]:
    """Power-method de-vig: find the exponent c > 1 such that sum(q_i ** c) == 1
    and return q_i ** c. Unlike simple proportional scaling, this takes MORE
    margin off long shots than favourites - which is where bookmakers
    actually hide it (the favourite-longshot bias). Proportional scaling
    leaves long shots' fair probability too high, so their fair odds look too
    short and a low-margin price (e.g. Betfair) on a long shot looks like
    value when it isn't. Falls back to proportional scaling if there is no
    overround to remove or any implied probability is >= 1 (degenerate)."""
    total = sum(implied.values())
    if total <= 1.0 or any(q >= 1.0 for q in implied.values()):
        return {k: q / total for k, q in implied.items()}
    lo, hi = 1.0, 20.0  # sum(q**c) is strictly decreasing in c; root lies inside
    for _ in range(100):
        mid = (lo + hi) / 2
        if sum(q ** mid for q in implied.values()) > 1.0:
            lo = mid
        else:
            hi = mid
    c = (lo + hi) / 2
    probs = {k: q ** c for k, q in implied.items()}
    norm = sum(probs.values())  # ~1.0; guards residual bisection error
    return {k: p / norm for k, p in probs.items()}


def _shin_devig(implied: dict[str, float]) -> dict[str, float]:
    """Shin's method: models the overround as protection against a fraction z
    of insider money and solves for z so the fair probabilities sum to 1:
        p_i = (sqrt(z^2 + 4(1-z) q_i^2 / sum(q)) - z) / (2(1-z))
    Like the power method it takes more margin off long shots than favourites
    (the favourite-longshot bias), but it is the standard published method
    and less aggressive than power on very lopsided markets. Falls back to
    proportional scaling when there is no overround to remove or any implied
    probability is >= 1."""
    total = sum(implied.values())
    if total <= 1.0 or any(q >= 1.0 for q in implied.values()):
        return {k: q / total for k, q in implied.items()}

    def probs(z: float) -> dict[str, float]:
        return {k: (((z * z + 4 * (1 - z) * q * q / total) ** 0.5) - z) / (2 * (1 - z))
                for k, q in implied.items()}

    lo, hi = 0.0, 0.5   # sum(probs(z)) falls as z rises; root lies inside
    for _ in range(100):
        mid = (lo + hi) / 2
        if sum(probs(mid).values()) > 1.0:
            lo = mid
        else:
            hi = mid
    out = probs((lo + hi) / 2)
    norm = sum(out.values())
    return {k: p / norm for k, p in out.items()}


def devig_probabilities(outcomes: list[dict]) -> dict[str, float]:
    """Given one bookmaker's outcomes [{name, price, point?}, ...], return
    de-vigged (margin-free) probabilities keyed by outcome identity (see
    _outcome_key). Method set by config.DEVIG_METHOD: "shin" (default),
    "power" (most aggressive on long shots) or "multiplicative" (legacy,
    scales every outcome equally - overstates long shots)."""
    implied = {_outcome_key(o): 1.0 / o["price"] for o in outcomes if o.get("price")}
    total = sum(implied.values())
    if total <= 0:
        return {}
    if config.DEVIG_METHOD == "multiplicative":
        return {key: p / total for key, p in implied.items()}
    if config.DEVIG_METHOD == "power":
        return _power_devig(implied)
    return _shin_devig(implied)


def _outcome_key(outcome: dict) -> str:
    """Identity for one outcome within a market. For h2h this is just the
    team/selection name. For totals (and spreads, if ever added), the same
    name ("Over"/"Under") can refer to completely different bets depending
    on the line, so the line is folded into the key - two books' "Over"
    only count as the same outcome if they're quoting the exact same
    point. Stricter than name-matching alone, but the alternative
    (treating Over 224.5 and Over 227.5 as interchangeable) would silently
    compare unrelated bets."""
    point = outcome.get("point")
    return outcome["name"] if point is None else f"{outcome['name']} {point}"


def _extract_book_prices(event: dict, market_key: str) -> tuple[dict, dict]:
    """Return (book_key -> {outcome_key: price}, book_key -> title) for
    every bookmaker quoting this specific market on this event."""
    book_prices, book_titles = {}, {}
    for bm in event.get("bookmakers", []):
        market = next((m for m in bm.get("markets", []) if m["key"] == market_key), None)
        if not market:
            continue
        outcomes = market.get("outcomes", [])
        if len(outcomes) < 2:
            continue
        key, title = config.BOOK_KEY_ALIASES.get(bm["key"], (bm["key"], bm.get("title", bm["key"])))
        book_prices[key] = {_outcome_key(o): o["price"] for o in outcomes}
        book_titles[key] = title
    return book_prices, book_titles


def _reference_consensus(book_prices: dict) -> tuple[dict, int]:
    """De-vig every non-bettable book and return the MEDIAN probability per
    outcome across all of them. No leave-one-out needed here - none of
    these books are being individually evaluated, they're all just
    contributing to one shared consensus line that the bettable books get
    checked against. The sharp book (Pinnacle) is deliberately left OUT of
    this soft-book median so it can be used as an independent cross-check
    against it (see _fair_probabilities)."""
    reference_devig = {
        k: devig_probabilities([{"name": n, "price": p} for n, p in v.items()])
        for k, v in book_prices.items()
        if k not in config.BETTABLE_BOOKS and k not in config.REFERENCE_EXCLUDE_BOOKS
        and not (config.USE_SHARP_REFERENCE and k in config.SHARP_REFERENCE_BOOKS)
    }
    outcome_keys = set()
    for probs in reference_devig.values():
        outcome_keys.update(probs.keys())

    consensus = {}
    for key in outcome_keys:
        probs = [d[key] for d in reference_devig.values() if key in d]
        if probs:
            consensus[key] = statistics.median(probs)
    return consensus, len(reference_devig)


def _sharp_probabilities(book_prices: dict) -> tuple[str | None, dict]:
    """De-vigged probabilities from the first available sharp reference book
    (config.SHARP_REFERENCE_BOOKS, i.e. Pinnacle), or (None, {})."""
    if not config.USE_SHARP_REFERENCE:
        return None, {}
    for book_key in config.SHARP_REFERENCE_BOOKS:
        prices = book_prices.get(book_key)
        if prices and len(prices) >= 2:
            return book_key, devig_probabilities([{"name": n, "price": p} for n, p in prices.items()])
    return None, {}


def _fair_probabilities(book_prices: dict) -> dict[str, dict]:
    """outcome -> {prob, ref_prob, anchor, n_books, disagree, sharp_prob, consensus_prob}.

    Base layer is the retail median consensus (needs MIN_BOOKS non-bettable
    books). Where the sharp book quotes an outcome, its de-vigged line takes
    over - a single sharp book is trusted over many soft ones, so MIN_BOOKS
    isn't required for it. An outcome the sharp book doesn't quote (e.g. a
    different totals line) keeps the consensus value if there is one.

    Cross-check: if both a sharp line and a consensus exist for an outcome and
    differ by more than config.SHARP_DISAGREE_PCT (relative), `disagree` is
    set and `prob` (used for EV) is the LOWER of the two, so a bet only
    alerts if it still has an edge under both. `ref_prob` is the un-adjusted
    best reference (sharp if present, else consensus) - used for CLV."""
    fair = {}
    consensus, n_ref = _reference_consensus(book_prices)
    if n_ref >= config.MIN_BOOKS:
        for key, prob in consensus.items():
            fair[key] = {"prob": prob, "ref_prob": prob, "anchor": "retail_consensus", "n_books": n_ref,
                         "disagree": False, "sharp_prob": None, "consensus_prob": prob}
    sharp_key, sharp = _sharp_probabilities(book_prices)
    for key, sp in sharp.items():
        cons = fair[key]["consensus_prob"] if key in fair else None
        disagree = bool(cons) and abs(sp - cons) / cons * 100 > config.SHARP_DISAGREE_PCT
        fair[key] = {"prob": min(sp, cons) if disagree else sp, "ref_prob": sp, "anchor": sharp_key,
                     "n_books": 1, "disagree": disagree, "sharp_prob": sp, "consensus_prob": cons}
    return fair


def describe_anchor(opp: dict) -> str:
    """Human label for where an opportunity's fair price came from."""
    anchor = opp.get("anchor", "retail_consensus")
    if anchor == "retail_consensus":
        return f"retail consensus, {opp.get('num_books', '?')} books"
    label = f"{anchor.title()} no-vig line"
    return label + " ⚠️ books disagree" if opp.get("sharp_disagreement") else label


def _effective_price(price: float, commission: float) -> float:
    """Decimal price after commission on net winnings. Only the profit
    portion is taxed - your stake back is untouched - so it's 1 (stake
    returned) plus the winnings reduced by the commission rate, not the
    whole price scaled down."""
    return 1 + (price - 1) * (1 - commission)


def _make_opportunity(event, market_key, book_key, book_title, price, outcome, fair_prob, num_books, commission, ev,
                      anchor="retail_consensus", sharp_prob=None, consensus_prob=None, disagree=False,
                      large_edge=False):
    return {
        "event_id": event["id"],
        "sport_key": event["sport_key"],
        "commence_time": event["commence_time"],
        "home_team": event.get("home_team"),
        "away_team": event.get("away_team"),
        "market_key": market_key,  # "h2h", "totals", etc - needed to resolve the bet correctly later
        "bookmaker_key": book_key,
        "bookmaker_title": book_title,
        "outcome": outcome,  # e.g. "Lakers" for h2h, "Over 224.5" for totals
        "price": price,  # raw quoted price - what you'll actually see and click
        "commission": commission,  # 0.0 for books that don't charge one (e.g. Sportsbet)
        "fair_probability": round(fair_prob, 4),
        "fair_odds": round(1 / fair_prob, 3),
        "ev_pct": round(ev * 100, 2),  # already commission-adjusted
        "anchor": anchor,  # "retail_consensus" or the sharp book key (e.g. "pinnacle")
        "num_books": num_books,
        # Cross-check (see _fair_probabilities): fair_probability above is the
        # one used for EV - the lower of the two when they disagree.
        "sharp_disagreement": disagree,
        "sharp_probability": round(sharp_prob, 4) if sharp_prob else None,
        "consensus_probability": round(consensus_prob, 4) if consensus_prob else None,
        # Edge above MAX_EV_PCT but price short enough to alert anyway, with a warning
        "large_edge": large_edge,
        # Fractional-Kelly stake on a shrunk edge (see config.suggested_stake)
        "suggested_stake": config.suggested_stake(ev * 100, price, commission, large_edge),
    }


def split_outcome(outcome: str) -> tuple[str, float | None]:
    """"Over 224.5" -> ("Over", 224.5); a plain selection name -> (name, None)."""
    head, _, tail = outcome.rpartition(" ")
    try:
        return head, float(tail)
    except ValueError:
        return outcome, None


def find_hedge_arbs(event: dict, held: list) -> list[dict]:
    """Arbitrage against bets you already hold. `held` = [(bet_id, bet)], open bets
    on this event. For each market where you hold one side of a 2-way market, look
    for the best price on the other side at a bettable book; if backing it at the
    stake that equalises the payout locks in a profit whichever side wins, return it
    as an opportunity with an "arb" block (stake, locked profit, what you hold).
    Several bets on the same side are treated as one position."""
    out = []
    by_pos = {}
    for bid, bet in held:
        by_pos.setdefault((bet.get("market_key", "h2h"), bet["outcome"]), []).append((bid, bet))
    for (market_key, held_outcome), legs in by_pos.items():
        book_prices, book_titles = _extract_book_prices(event, market_key)
        names = {n for prices in book_prices.values() for n in prices}
        if market_key == "spreads":
            # books can quote different lines, so there may be >2 names: the other
            # side of a handicap is the other team at the mirrored line (-5.5 <-> +5.5)
            hn, hp = split_outcome(held_outcome)
            mirrors = [n for n in names if split_outcome(n)[1] is not None and hp is not None
                       and abs(split_outcome(n)[1] + hp) < 1e-9 and split_outcome(n)[0] != hn]
            if held_outcome not in names or len(mirrors) != 1:
                continue
            counter = mirrors[0]
        else:
            if len(names) != 2 or held_outcome not in names:
                continue                               # 3-way (draw) or missing: no 2-leg arb
            counter = next(n for n in names if n != held_outcome)
        outlay_a = sum(b["stake"] for _, b in legs)
        payout_a = sum(b["stake"] * _effective_price(b["price"], b.get("commission", 0.0)) for _, b in legs)
        best = None
        for book_key, prices in book_prices.items():
            if book_key not in config.BETTABLE_BOOKS or not prices.get(counter):
                continue
            comm = config.get_commission_rate(book_key, event["sport_key"])
            eff_b = _effective_price(prices[counter], comm)
            if best is None or eff_b > best[0]:
                best = (eff_b, book_key, prices[counter], comm)
        if best is None:
            continue
        eff_b, book_key, price_b, comm = best
        stake_b = payout_a / eff_b                      # equal payout on either result
        profit = payout_a - outlay_a - stake_b
        outlay = outlay_a + stake_b
        pct = 100 * profit / outlay
        if profit <= 0 or pct < config.ARB_MIN_PROFIT_PCT:
            continue
        fair = _fair_probabilities(book_prices).get(counter)
        if fair:
            fair_prob, n_books = fair["prob"], fair["n_books"]
            anchor, sharp_p, cons_p, dis = fair["anchor"], fair["sharp_prob"], fair["consensus_prob"], fair["disagree"]
        else:                                           # no reference line: use the arb-neutral split
            fair_prob = (1 / eff_b) / (1 / eff_b + outlay_a / payout_a)
            n_books, anchor, sharp_p, cons_p, dis = 0, "retail_consensus", None, None, False
        opp = _make_opportunity(event, market_key, book_key, book_titles[book_key], price_b, counter, fair_prob,
                                n_books, comm, eff_b * fair_prob - 1, anchor=anchor, sharp_prob=sharp_p,
                                consensus_prob=cons_p, disagree=dis)
        first = legs[0][1]
        opp["arb"] = {
            "held_ids": [bid for bid, _ in legs], "held_outcome": held_outcome,
            "held_price": first["price"] if len(legs) == 1 else None,
            "held_book": first.get("bookmaker_title"), "held_stake": round(outlay_a, 2),
            "held_payout": round(payout_a, 2), "stake": round(stake_b, 2),
            "payout": round(payout_a, 2), "profit": round(profit, 2), "profit_pct": round(pct, 2),
            "outlay": round(outlay, 2),
        }
        out.append(opp)
    return out


def _arb_pairs(market_key: str, names: set) -> list:
    """Complementary outcome pairs that can be backed against each other: a 2-way head-to-head, or
    Over X / Under X for the same line. 3-way (draw) markets and spreads are skipped."""
    if market_key == "h2h":
        return [tuple(sorted(names))] if len(names) == 2 else []
    if market_key == "totals":
        return [(n, "Under " + n[5:]) for n in sorted(names) if n.startswith("Over ") and "Under " + n[5:] in names]
    return []


def find_cross_arbs(event: dict, outlay: float | None = None) -> list[dict]:
    """Arbitrage with nothing held: for each 2-way market, take the best commission-adjusted price on
    each side across the bettable books; if those are at two different books and the implied
    probabilities sum to under 1 by at least CROSS_ARB_MIN_PROFIT_PCT, return the pair of legs with
    stakes that pay the same whichever side wins. Each leg is an ordinary opportunity so /bet can log it."""
    outlay = outlay or config.CROSS_ARB_OUTLAY
    out = []
    for market_key in ("h2h", "totals"):
        book_prices, book_titles = _extract_book_prices(event, market_key)
        names = {n for prices in book_prices.values() for n in prices}
        for a, b in _arb_pairs(market_key, names):
            best = {}
            for outcome in (a, b):
                for book_key, prices in book_prices.items():
                    if book_key not in config.BETTABLE_BOOKS or not prices.get(outcome):
                        continue
                    comm = config.get_commission_rate(book_key, event["sport_key"])
                    eff = _effective_price(prices[outcome], comm)
                    if outcome not in best or eff > best[outcome][0]:
                        best[outcome] = (eff, book_key, prices[outcome], comm)
            if len(best) != 2 or best[a][1] == best[b][1]:
                continue
            inv = 1 / best[a][0] + 1 / best[b][0]
            if inv >= 1:
                continue
            stakes = {o: round(outlay * (1 / best[o][0]) / inv, 2) for o in (a, b)}
            total = sum(stakes.values())
            payouts = {o: stakes[o] * best[o][0] for o in (a, b)}
            profit = min(payouts.values()) - total
            pct = 100 * profit / total
            if pct < config.CROSS_ARB_MIN_PROFIT_PCT:
                continue
            fair = _fair_probabilities(book_prices)
            legs = []
            for o in (a, b):
                eff, book_key, price, comm = best[o]
                f = fair.get(o)
                if f:
                    fp, nb, anchor, sp, cp, dis = f["prob"], f["n_books"], f["anchor"], f["sharp_prob"], f["consensus_prob"], f["disagree"]
                else:
                    fp, nb, anchor, sp, cp, dis = (1 / eff) / inv, 0, "retail_consensus", None, None, False
                leg = _make_opportunity(event, market_key, book_key, book_titles[book_key], price, o, fp, nb, comm,
                                        eff * fp - 1, anchor=anchor, sharp_prob=sp, consensus_prob=cp, disagree=dis)
                leg["xarb_stake"] = stakes[o]
                legs.append(leg)
            out.append({"event_id": event["id"], "sport_key": event["sport_key"], "market_key": market_key,
                        "commence_time": event["commence_time"], "home_team": event.get("home_team"),
                        "away_team": event.get("away_team"), "legs": legs, "outlay": round(total, 2),
                        "profit": round(profit, 2), "profit_pct": round(pct, 2),
                        "pair": f"{a}|{b}"})
    return out


def get_reference_fair_odds(event: dict, outcome: str, market_key: str = "h2h") -> float | None:
    """Fair odds for one specific outcome from the current reference
    consensus in the given market - independent of any bettable book's own
    price. Used for CLV tracking: called each time an open bet's event
    gets re-scanned as kickoff approaches, so the last value captured
    before the game starts becomes the closing-line proxy. Returns None if
    there aren't enough reference books to trust the consensus, or the
    outcome isn't quoted."""
    book_prices, _ = _extract_book_prices(event, market_key)
    entry = _fair_probabilities(book_prices).get(outcome)
    if not entry or not entry["ref_prob"]:
        return None
    return round(1 / entry["ref_prob"], 3)


def _find_positive_ev_for_market(event: dict, market_key: str, stats: dict | None = None) -> list[dict]:
    """Same logic as find_positive_ev, scoped to one specific market. If a
    `stats` dict (see scan_stats.new_stats) is passed, it is updated with how
    many markets/outcomes were checked and the closest call to an alert."""
    opportunities = []
    book_prices, book_titles = _extract_book_prices(event, market_key)

    bettable_present = {k: v for k, v in book_prices.items() if k in config.BETTABLE_BOOKS}
    if not bettable_present:
        return opportunities  # none of your bettable books are quoting this market

    fair = _fair_probabilities(book_prices)
    if not fair:
        return opportunities  # no sharp line and not enough reference books to trust a consensus

    market_used_sharp = False
    matchup = (f"{event.get('away_team')} @ {event.get('home_team')}" if event.get("away_team")
               else event.get("home_team", ""))
    for book_key, prices in bettable_present.items():
        commission = config.get_commission_rate(book_key, event["sport_key"])
        for outcome, price in prices.items():
            entry = fair.get(outcome)
            if not entry or not price:
                continue
            fair_prob = entry["prob"]
            effective_price = _effective_price(price, commission)
            ev = effective_price * fair_prob - 1
            threshold = config.get_edge_threshold(price, entry["anchor"])
            if stats is not None:
                stats["outcomes"] += 1
                market_used_sharp = market_used_sharp or entry["anchor"] != "retail_consensus"
            large_edge = False
            if ev * 100 > config.MAX_EV_PCT:
                large_edge = price <= config.CAPPED_ALERT_MAX_PRICE
                verdict = "alerting with a warning" if large_edge else "suppressed"
                print(f"    {verdict} {book_key} {outcome} @ {price}: {ev * 100:.1f}% edge exceeds "
                      f"MAX_EV_PCT={config.MAX_EV_PCT:g} (likely stale/bad price)")
                if stats is not None:
                    counter = "flagged" if large_edge else "capped"
                    stats[counter] = stats.get(counter, 0) + 1
                    stats.setdefault("capped_picks", []).append({
                        "sport_key": event["sport_key"], "matchup": matchup, "market": market_key,
                        "outcome": outcome, "book": book_titles[book_key], "price": price,
                        "ev_pct": round(ev * 100, 1), "anchor": entry["anchor"],
                        "fair_odds": round(1 / fair_prob, 3) if fair_prob else None,
                        "sharp_odds": round(1 / entry["sharp_prob"], 3) if entry.get("sharp_prob") else None,
                        "consensus_odds": round(1 / entry["consensus_prob"], 3) if entry.get("consensus_prob") else None,
                        "commence_time": event.get("commence_time"),
                        "alerted": large_edge,
                    })
                if not large_edge:
                    continue
            if stats is not None and not large_edge:  # a large-edge pick is never the "closest call"
                from . import scan_stats
                scan_stats.note_candidate(stats, {
                    "gap": round((ev - threshold) * 100, 3), "ev_pct": round(ev * 100, 2),
                    "threshold_pct": round(threshold * 100, 2), "price": price, "outcome": outcome,
                    "book": book_titles[book_key], "matchup": matchup, "sport_key": event["sport_key"],
                    "anchor": entry["anchor"],
                })
            if ev >= threshold:
                opportunities.append(_make_opportunity(
                    event, market_key, book_key, book_titles[book_key], price, outcome, fair_prob,
                    entry["n_books"], commission, ev, anchor=entry["anchor"],
                    sharp_prob=entry["sharp_prob"], consensus_prob=entry["consensus_prob"],
                    disagree=entry["disagree"], large_edge=large_edge,
                ))
    if stats is not None:
        stats["markets"] += 1
        stats["markets_sharp"] += 1 if market_used_sharp else 0
    return opportunities


def find_positive_ev(event: dict, stats: dict | None = None) -> list[dict]:
    """Scan a single event across every market present (h2h, and totals for
    sports where that's configured) for +EV prices on any bettable book.
    Each market is evaluated completely independently - see module
    docstring. Nothing is ever flagged for a book outside
    config.BETTABLE_BOOKS. `stats` (optional) collects scan statistics."""
    market_keys = set()
    for bm in event.get("bookmakers", []):
        for m in bm.get("markets", []):
            market_keys.add(m["key"])

    opportunities = []
    for market_key in market_keys:
        opportunities.extend(_find_positive_ev_for_market(event, market_key, stats))
    return opportunities
