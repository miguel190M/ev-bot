"""
Positive-EV sports bet scanner, with bet tracking.

Each run does three things:
  1. Scan for +EV opportunities (credit-aware - see scheduling.py) and alert
     on new/changed ones. Every alert includes a short id.
  2. Check Telegram for any /bet or /stats commands you sent back, and act
     on them (log a bet, or reply with a running ROI summary).
  3. For any open bet whose game should have finished by now, pull the
     final score and resolve it automatically - won/lost/void plus profit.

Required env vars: ODDS_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional env vars: EV_THRESHOLD_SLOPE / EV_THRESHOLD_INTERCEPT (defaults
                    0.02 / -0.01, giving a scaling threshold rather than a
                    flat one), MIN_BOOKS (default 3),
                    SCAN_WINDOW_HOURS (default 3, dense near-zone checking),
                    FAR_WINDOW_HOURS / FAR_CHECK_INTERVAL_HOURS (default
                    12 / 4, sparse outer-zone checking - see scheduling.py),
                    ODDS_REGION (default au)
"""
import os
import sys
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from src import (
    closing_lines, config, offers, odds_fetcher, ev_calculator, state, telegram_alerts,
    scheduling, bets, scores, telegram_commands, daily_digest, breakdown, clv, health, scan_stats, coverage, quotes, book_quality,
)

RESOLUTION_BUFFER_HOURS = 4  # wait this long after commence_time before trying to resolve
FAR_SCAN_STATE_FILE = "data/far_scan_state.json"


def _load_far_scan_state() -> dict:
    p = Path(FAR_SCAN_STATE_FILE)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}


def _save_far_scan_state(far_scan_state: dict):
    p = Path(FAR_SCAN_STATE_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(far_scan_state, indent=2, sort_keys=True))


def run_scan(candidates: dict, bet_ledger: dict, odds_cache: dict) -> int:
    """Existing EV scan + alerting. Registers each fresh alert as a bet
    candidate so it can be referenced by /bet later. Also captures a CLV
    (Closing Line Value) snapshot for any open bet whose event gets
    re-scanned here as kickoff approaches - the last one captured before
    the event starts becomes the closing-line proxy. Returns credits used."""
    print("Fetching active sports (including in-season tennis and cricket competitions)...")
    sports_to_scan = odds_fetcher.get_sports_to_scan()
    print(f"Considering {len(sports_to_scan)} sport keys: {sports_to_scan}\n")

    all_opportunities = []
    total_credits_used = 0
    skipped = []
    seen_bookmakers = {}  # bookmaker_key -> title, across every event fetched this run
    coverage_input = {}   # sport_key -> events scanned this run (for /books)

    open_bets_by_event = {}
    held_by_event = {}   # event_id -> [(bet_id, bet)] for hedge/arb checks
    for bid, bet in bet_ledger.items():
        if bet["status"] == "open":
            open_bets_by_event.setdefault(bet["event_id"], []).append(bet)
            held_by_event.setdefault(bet["event_id"], []).append((bid, bet))
    arb_opportunities = []
    cross_arbs = []

    far_scan_state = _load_far_scan_state()
    run_stats = scan_stats.new_stats()

    # Sports where an open bet kicks off soon: never throttle those, so the
    # closing line is captured right before the start.
    sports_with_bet_soon = set()
    for bet in bet_ledger.values():
        if bet["status"] == "open":
            try:
                start = datetime.fromisoformat(bet["commence_time"].replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            if 0 <= (start - datetime.now(timezone.utc)).total_seconds() / 3600 <= config.SCAN_WINDOW_HOURS:
                sports_with_bet_soon.add(bet["sport_key"])

    offer_store = odds_cache.get("offers")
    if offer_store:
        sports_with_bet_soon |= offers.sports_to_keep_fresh(offer_store, datetime.now(timezone.utc), config.SCAN_WINDOW_HOURS)

    for sport_key in sports_to_scan:
        try:
            events_meta = odds_fetcher.get_events(sport_key)  # free
        except Exception as e:
            print(f"  {sport_key}: events check failed ({e}), skipping")
            continue

        far_window = config.get_far_window_hours(sport_key)
        tier = scheduling.scan_tier(events_meta, config.SCAN_WINDOW_HOURS, far_window)

        if tier == "none":
            skipped.append(sport_key)
            continue

        slack = config.INTERVAL_SLACK_MINUTES
        if tier == "far":
            if not scheduling.is_far_check_due(far_scan_state.get(sport_key),
                                               config.get_far_interval_hours(sport_key), slack_minutes=slack):
                skipped.append(f"{sport_key} (far zone, not due for another check yet)")
                continue
            far_scan_state[sport_key] = datetime.now(timezone.utc).isoformat()
        else:
            near_gap = config.get_near_interval_minutes(sport_key)
            if near_gap and sport_key not in sports_with_bet_soon:
                key = f"near:{sport_key}"
                if not scheduling.is_far_check_due(far_scan_state.get(key), near_gap / 60, slack_minutes=slack):
                    skipped.append(f"{sport_key} (near zone, throttled to every {near_gap:g} min)")
                    continue
            if near_gap:
                far_scan_state[f"near:{sport_key}"] = datetime.now(timezone.utc).isoformat()

        try:
            events, remaining, used = odds_fetcher.get_odds(sport_key)  # costs credits
        except Exception as e:
            print(f"  {sport_key}: odds fetch failed ({e}), skipping")
            odds_cache.setdefault("failures", []).append((sport_key, e))
            continue

        odds_cache["pulls_ok"] = odds_cache.get("pulls_ok", 0) + 1
        total_credits_used += int(used or 0)
        odds_cache["events"][sport_key] = events  # daily digest reuses this for free
        odds_cache["remaining"] = remaining
        # Evaluate everything within the FULL window of interest, not just
        # the near zone - a far-zone check that then discarded anything
        # beyond SCAN_WINDOW_HOURS would pay for data and throw away the
        # exact event that justified paying for it.
        near_term = scheduling.filter_starting_soon(events, far_window)
        regions_used = config.get_regions_for_sport(sport_key)
        markets_used = config.get_markets_for_sport(sport_key)
        print(f"  {sport_key}: {tier} zone - "
              f"pulled odds (region={regions_used}, markets={markets_used}, {len(events)} events returned, "
              f"{len(near_term)} within window, {used} credits used, {remaining} remaining)")
        coverage_input[sport_key] = near_term
        try:
            closing_lines.update(odds_cache["closing_lines"], events, sport_key)   # free: data already pulled
        except Exception as e:
            print(f"Could not record closing lines for {sport_key}: {e}")
        for event in near_term:
            if offer_store:
                try:
                    for _sid, msg in offers.check_event(offer_store, event):
                        telegram_commands.send_message(msg)
                        print(f"  Offer {_sid} looks matched")
                except Exception as e:
                    print(f"Offer check failed for {event.get('id')}: {e}")
            for bm in event.get("bookmakers", []):
                seen_bookmakers[bm["key"]] = bm.get("title", bm["key"])
            for bet in open_bets_by_event.get(event["id"], []):
                fair_odds = ev_calculator.get_reference_fair_odds(event, bet["outcome"], bet.get("market_key", "h2h"))
                if fair_odds:
                    bet["closing_fair_odds"] = fair_odds
            all_opportunities.extend(ev_calculator.find_positive_ev(event, run_stats))
            if event["id"] in held_by_event:
                arb_opportunities.extend(ev_calculator.find_hedge_arbs(event, held_by_event[event["id"]]))
            else:
                try:
                    cross_arbs.extend(ev_calculator.find_cross_arbs(event))
                except Exception as e:
                    print(f"Cross-book arb check failed for {event.get('id')}: {e}")

    _save_far_scan_state(far_scan_state)
    capped_picks = run_stats.pop("capped_picks", [])
    try:
        scan_stats.record_suppressed(capped_picks)
    except Exception as e:
        print(f"Could not record suppressed picks: {e}")
    try:
        coverage.record_run(coverage_input)
    except Exception as e:
        print(f"Could not record bookmaker coverage: {e}")
    try:
        book_quality.record_run(coverage_input)
    except Exception as e:
        print(f"Could not record book price quality: {e}")
    try:
        quotes.record_run(coverage_input)
    except Exception as e:
        print(f"Could not record latest prices: {e}")
    try:
        scan_stats.record_run(run_stats)
    except Exception as e:
        print(f"Could not record scan stats: {e}")

    if (config.USE_SHARP_REFERENCE and seen_bookmakers
            and not any(b in seen_bookmakers for b in config.SHARP_REFERENCE_BOOKS)):
        print(f"WARNING: sharp reference book(s) {config.SHARP_REFERENCE_BOOKS} not present in any "
              f"pulled event this run - falling back to retail consensus.")

    if seen_bookmakers:
        Path("data").mkdir(exist_ok=True)
        Path("data/seen_bookmakers.json").write_text(json.dumps(seen_bookmakers, indent=2, sort_keys=True))
        print(f"\nBookmaker keys seen this run: {seen_bookmakers}")

    if skipped:
        print(f"\nSkipped (no credits spent): {skipped}")

    print(f"\nFound {len(all_opportunities)} +EV opportunities (needed edge: "
          f"{config.get_edge_threshold(1.5, 'pinnacle') * 100:.1f}% at odds of 1.5 / "
          f"{config.get_edge_threshold(3.0, 'pinnacle') * 100:.1f}% at 3.0 / "
          f"{config.get_edge_threshold(10.0, 'pinnacle') * 100:.1f}% at 10.0 vs Pinnacle; vs soft-book consensus "
          f"{config.get_ev_threshold(2.0) * 100:.1f}% at odds of 2.0, "
          f"{config.get_ev_threshold(4.0) * 100:.1f}% at odds of 4.0)")

    before = len(all_opportunities)
    all_opportunities = bets.drop_logged(all_opportunities, bet_ledger)
    if len(all_opportunities) != before:
        print(f"Skipped {before - len(all_opportunities)} +EV pick(s) you've already logged a bet on.")

    # Other side of a game you already hold: only alert it if it's an arbitrage.
    before = len(all_opportunities)
    all_opportunities = bets.drop_opposing(all_opportunities, bet_ledger)
    if len(all_opportunities) != before:
        print(f"Skipped {before - len(all_opportunities)} +EV pick(s) on the other side of a bet you hold (no arb).")
    arb_opportunities = bets.drop_logged(arb_opportunities, bet_ledger)
    for a in arb_opportunities:
        print(f"  ARB: hold {a['arb']['held_outcome']}, back {a['outcome']} @ {a['price']} ({a['bookmaker_title']}) "
              f"${a['arb']['stake']} -> +${a['arb']['profit']} ({a['arb']['profit_pct']}%)")
    all_opportunities = all_opportunities + arb_opportunities

    st = state.load_state()
    now_iso = datetime.now(timezone.utc).isoformat()
    state.prune_expired(st, now_iso)
    fresh = state.filter_new_or_changed(all_opportunities, st)

    print(f"{len(fresh)} are new or meaningfully changed - alerting on those")
    for opp in sorted(fresh, key=lambda o: -o["ev_pct"]):
        bet_id = bets.register_candidate(opp, candidates)
        candidates[bet_id]["alerted_at"] = now_iso
        telegram_alerts.send_alert(opp, bet_id)
        print(f"  Alerted [{bet_id}]: {opp['bookmaker_title']} {opp['outcome']} @ {opp['price']} ({opp['ev_pct']}% EV)")

    _alert_cross_arbs(cross_arbs, candidates, st)

    state.save_state(st)
    return total_credits_used


def _alert_cross_arbs(cross_arbs: list, candidates: dict, st: dict):
    """Arbitrage between two bettable books with no bet held. Re-alerts only if the locked profit
    improves by MIN_EV_DELTA_TO_REALERT points over the last alert (same rule as +EV alerts)."""
    if not cross_arbs:
        return
    pseudo = [{"event_id": a["event_id"], "bookmaker_key": "xarb", "outcome": f"{a['market_key']}|{a['pair']}",
               "ev_pct": a["profit_pct"], "commence_time": a["commence_time"], "_arb": a} for a in cross_arbs]
    for p in state.filter_new_or_changed(pseudo, st):
        arb = p["_arb"]
        ids = [bets.register_candidate(leg, candidates) for leg in arb["legs"]]
        for bid in ids:
            candidates[bid]["alerted_at"] = datetime.now(timezone.utc).isoformat()
        telegram_alerts.send_cross_arb(arb, ids)
        print(f"  CROSS ARB [{', '.join(ids)}]: {arb['pair']} +${arb['profit']} ({arb['profit_pct']}%) "
              f"{' / '.join(l['bookmaker_title'] + ' ' + str(l['price']) for l in arb['legs'])}")


def _clv_line(s: dict) -> str:
    if s["avg_clv_pct"] is None:
        return "Avg CLV: not enough data yet"
    line = f"Avg Raw CLV: {s['avg_clv_pct']:+.1f}% (n={s['clv_sample_size']})"
    if s.get("avg_net_clv_pct") is not None:
        line += f"\nAvg Net CLV: {s['avg_net_clv_pct']:+.1f}%"
    return line


def process_commands(candidates: dict, bet_ledger: dict, offer_store: dict | None = None):
    """Handle any /bet, /stats or /breakdown messages sent back since the last run."""
    try:
        messages = telegram_commands.get_new_messages()
    except Exception as e:
        print(f"Telegram command check failed: {e}")
        return

    if not messages:
        print("No new Telegram commands.")
        return

    for text in messages:
        print(f"  Command received: {text}")
        parsed = telegram_commands.parse_bet_command(text)
        if parsed:
            sid, stake = parsed
            opp = candidates.get(sid)
            if not opp:
                telegram_commands.send_message(
                    f"Couldn't find an alert with id '{sid}' - it may have expired "
                    f"(candidates drop off once the event starts) or been mistyped."
                )
                continue
            dup = bets.find_logged(opp, bet_ledger, "book")
            if dup and not telegram_commands.is_bet_again(text):
                telegram_commands.send_message(
                    f"Already logged: {bet_ledger[dup]['outcome']} @ {bet_ledger[dup]['price']} "
                    f"(${bet_ledger[dup]['stake']:g}, id {dup}). Not logged again. "
                    f"To add a second bet on it anyway: /bet {sid} {stake:g} again")
                print(f"    -> Skipped duplicate of {dup}")
                continue
            taken = telegram_commands.parse_bet_price(text)
            if taken is not None and not (1.01 <= taken <= 1000):
                telegram_commands.send_message(f"Price {taken:g} doesn't look right (use decimal odds, e.g. @1.65). Not logged.")
                continue
            book = None
            if (raw_book := telegram_commands.parse_bet_book(text)):
                if raw_book not in config.PLACEABLE_BOOKS:
                    names = ", ".join(sorted({t for _, t in config.PLACEABLE_BOOKS.values()}))
                    telegram_commands.send_message(f"Don't know the book '{raw_book}'. Use one of: {names} "
                                                   f"(e.g. /bet {sid} {stake:g} on nextbet). Not logged.")
                    continue
                bkey, btitle = config.PLACEABLE_BOOKS[raw_book]
                book = (bkey, btitle, config.get_commission_rate(bkey, opp["sport_key"]))
            bet_id, bet = bets.place_bet(sid, stake, opp, bet_ledger, price=taken, book=book)
            if offer_store is not None and offer_store.pop(sid, None) is not None:
                print(f"    -> Logged bet; stopped watching offer {sid}")   # no more "still unmatched" reminders
            matchup = f"{bet.get('away_team')} @ {bet.get('home_team')}" if bet.get("away_team") else bet.get("home_team", "")
            price_note = ""
            if "alert_bookmaker_title" in bet:
                price_note += (f"\nPlaced at {bet['bookmaker_title']} (alert was for {bet['alert_bookmaker_title']}); "
                               f"edge {bet['ev_pct']:+.1f}% after that book's commission")
            if "alert_price" in bet:
                price_note += (f"\nPrice taken {bet['price']} (alert said {bet['alert_price']}); "
                              f"edge now {bet['ev_pct']:+.1f}%"
                              + (" ⚠️ no longer +EV" if bet["ev_pct"] <= 0 else ""))
            telegram_commands.send_message(
                f"✅ Logged [{bet_id}]: ${stake:g} on {bet['outcome']} @ {bet['price']} at {bet['bookmaker_title']} ({matchup}). "
                f"I'll let you know once it resolves.{price_note}"
            )
            print(f"    -> Logged bet {bet_id}: ${stake} on {bet['outcome']} @ {bet['price']}")
        elif (settle := telegram_commands.parse_settle_command(text)):
            sid, result = settle
            bet = bet_ledger.get(sid)
            if not bet:
                telegram_commands.send_message(f"No bet with id '{sid}'. Check the id in the daily report.")
                continue
            was = bet["status"]
            bets.settle_manually(bet, result)
            bet["resolved_at"] = datetime.now(timezone.utc).isoformat()
            matchup = f"{bet.get('away_team')} @ {bet.get('home_team')}" if bet.get("away_team") else bet.get("home_team", "")
            verdict = {"won": "✅ WON", "lost": "❌ LOST", "void": "➖ VOID"}[bet["status"]]
            note = f" (was {was})" if was != "open" else ""
            telegram_commands.send_message(
                f"{verdict}{note}: {bet['outcome']} @ {bet['price']} ({matchup})\n"
                f"Profit: ${bet['profit']:g}"
            )
            print(f"    -> Settled {sid} manually: {bet['status']} (${bet['profit']})")
        elif (pc := telegram_commands.parse_price_command(text)):
            bid, new_price = pc
            bet = bet_ledger.get(bid)
            if not bet:
                telegram_commands.send_message(f"No bet with id '{bid}'.")
            elif not (1.01 <= new_price <= 1000):
                telegram_commands.send_message(f"Price {new_price:g} doesn't look right (decimal odds, e.g. /price {bid} 1.65).")
            else:
                old_price = bet["price"]
                bets.set_taken_price(bet, new_price)
                extra = f" Profit now ${bet['profit']:g}." if bet.get("profit") is not None else ""
                telegram_commands.send_message(
                    f"✏️ [{bid}] {bet['outcome']}: price {old_price} → {new_price}; "
                    f"edge now {bet['ev_pct']:+.1f}%.{extra}")
                print(f"    -> Corrected price on {bid}: {old_price} -> {new_price}")
        elif offer_store is not None and (offer := offers.parse_offer_command(text)) is not None:
            sid, stake, price = offer
            if stake is None:   # /offer <id> cancel
                if offer_store.pop(sid, None) is not None:
                    telegram_commands.send_message(f"Stopped watching the Betfair offer [{sid}].")
                else:
                    telegram_commands.send_message(f"I'm not watching an offer with id '{sid}'.")
                continue
            opp = candidates.get(sid)
            if not opp:
                telegram_commands.send_message(
                    f"Couldn't find an alert with id '{sid}' - it may have expired or been mistyped. Offer not watched.")
                continue
            err = offers.add(offer_store, sid, stake, price, opp)
            if err:
                telegram_commands.send_message(err)
            else:
                telegram_commands.send_message(
                    f"👀 Watching your Betfair offer: ${stake:g} on {opp['outcome']} @ {price:g}. "
                    f"I'll message you when Betfair's back price reaches it (checked each scan). "
                    f"Stop with /offer {sid} cancel.")
                print(f"    -> Watching offer {sid}: ${stake} @ {price}")
        elif offer_store is not None and offers.is_offers_command(text):
            telegram_commands.send_message(offers.list_text(offer_store))
            print("    -> Replied with watched offers")
        elif telegram_commands.is_suppressed_command(text):
            telegram_commands.send_message(scan_stats.suppressed_report())
            print("    -> Replied with suppressed picks")
        elif telegram_commands.parse_books_command(text) is not None:
            telegram_commands.send_message(coverage.report(telegram_commands.parse_books_command(text) or None))
            print("    -> Replied with bookmaker coverage")
        elif telegram_commands.parse_bookquality_command(text) is not None:
            telegram_commands.send_message(book_quality.report(telegram_commands.parse_bookquality_command(text) or None))
            print("    -> Replied with AU bookmaker price quality")
        elif telegram_commands.parse_quotes_command(text) is not None:
            telegram_commands.send_message(quotes.report(telegram_commands.parse_quotes_command(text) or None))
            print("    -> Replied with latest feed prices")
        elif telegram_commands.is_prompt_command(text):
            telegram_commands.send_message(telegram_commands.ARB_PROMPT)
            print("    -> Replied with the arb prompt")
        elif telegram_commands.is_help_command(text):
            telegram_commands.send_message(telegram_commands.HELP_TEXT)
            print("    -> Replied with help")
        elif telegram_commands.is_record_command(text):
            telegram_commands.send_message(breakdown.record(bet_ledger))
            print("    -> Replied with record by sport")
        elif telegram_commands.is_open_command(text):
            telegram_commands.send_message(
                daily_digest.open_bets_text(bet_ledger, datetime.now(timezone.utc)))
            print("    -> Replied with open bets")
        elif (dim := telegram_commands.parse_breakdown_command(text)):
            telegram_commands.send_message(breakdown.build(bet_ledger, dim))
            print(f"    -> Replied with breakdown ({dim})")
        elif telegram_commands.is_stats_command(text):
            s = bets.compute_stats(bet_ledger)
            telegram_commands.send_message(
                f"📊 Bet stats\n"
                f"Resolved: {s['resolved_count']} ({s['wins']}W-{s['losses']}L)\n"
                f"Open: {s['open_count']}\n"
                f"Staked: ${s['total_staked']:g}\n"
                f"Profit: ${s['total_profit']:g}\n"
                f"ROI: {s['roi_pct']}%\n"
                f"{_clv_line(s)}"
            )
            print(f"    -> Replied with stats: {s}")


def resolve_open_bets(bet_ledger: dict):
    """For open bets old enough that their game should have finished, pull
    the final score and resolve won/lost/void + profit automatically."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=RESOLUTION_BUFFER_HOURS)

    eligible_sports = set()
    for bet in bet_ledger.values():
        if bet["status"] != "open":
            continue
        commence = datetime.fromisoformat(bet["commence_time"].replace("Z", "+00:00"))
        if config.needs_manual_settle(bet):
            continue  # can't be auto-resolved; don't burn credits retrying
        if now - commence > timedelta(days=4):
            continue  # scores endpoint only goes back 3 days; nothing left to fetch
        if commence <= cutoff:
            eligible_sports.add(bet["sport_key"])

    if not eligible_sports:
        print("No open bets old enough to resolve yet.")
        return

    for sport_key in eligible_sports:
        try:
            score_events = scores.get_scores(sport_key, days_from=3)
        except Exception as e:
            print(f"  Scores fetch failed for {sport_key}: {e}")
            continue
        by_id = {e["id"]: e for e in score_events}

        for bet_id, bet in bet_ledger.items():
            if bet["status"] != "open" or bet["sport_key"] != sport_key:
                continue
            score_event = by_id.get(bet["event_id"])
            if not score_event:
                continue
            final = scores.extract_final_scores(score_event)
            if not final:
                continue
            if bets.resolve_bet(bet, final):
                bet["resolved_at"] = now.isoformat()
                matchup = f"{bet.get('away_team')} @ {bet.get('home_team')}" if bet.get("away_team") else bet.get("home_team", "")
                verdict = {"won": "✅ WON", "lost": "❌ LOST", "void": "➖ VOID"}[bet["status"]]
                clv_line = ""
                if bet.get("clv_pct") is not None:
                    if bet.get("net_clv_pct") is not None and bet.get("commission", 0.0) > 0:
                        clv_line = f"\nRaw CLV: {bet['clv_pct']:+.1f}% | Net CLV: {bet['net_clv_pct']:+.1f}%"
                    else:
                        clv_line = f"\nCLV: {bet['clv_pct']:+.1f}%"
                telegram_commands.send_message(
                    f"{verdict}: {bet['outcome']} @ {bet['price']} ({matchup})\n"
                    f"Profit: ${bet['profit']:g}"
                    f"{clv_line}"
                )
                print(f"  Resolved {bet_id}: {bet['status']} (${bet['profit']}, CLV={bet.get('clv_pct')}, net={bet.get('net_clv_pct')})")


def send_monthly_digest_if_due(bet_ledger: dict):
    """Send an unprompted /stats-style summary on the 1st of the month
    (Sydney time), so you get a running check-in without having to
    remember to ask for one."""
    digest_state = bets.load_digest_state()
    last_sent = digest_state.get("last_sent_month", "")
    due, current_month = scheduling.is_monthly_digest_due(last_sent)
    if not due:
        return

    s = bets.compute_stats(bet_ledger)
    telegram_commands.send_message(
        f"📅 Monthly summary ({current_month})\n"
        f"Resolved: {s['resolved_count']} ({s['wins']}W-{s['losses']}L, {s['voids']} void)\n"
        f"Open: {s['open_count']}\n"
        f"Staked: ${s['total_staked']:g}\n"
        f"Profit: ${s['total_profit']:g}\n"
        f"ROI: {s['roi_pct']}%\n"
        f"{_clv_line(s)}"
    )
    digest_state["last_sent_month"] = current_month
    bets.save_digest_state(digest_state)
    print(f"Sent monthly digest for {current_month}: {s}")


def _read_json(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_json(path: str, data: dict):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f)


def main():
    if scheduling.is_sleep_window(config.SLEEP_START_HOUR, config.SLEEP_END_HOUR):
        local_now = datetime.now(timezone.utc).astimezone(scheduling.SYDNEY)
        print(f"In sleep window ({config.SLEEP_START_HOUR}:00-{config.SLEEP_END_HOUR}:00 Sydney time, "
              f"currently {local_now.strftime('%I:%M %p %Z')}) - no scanning or alerts.")
        # Still take closing snapshots for bets kicking off overnight (e.g.
        # EPL), otherwise those never get CLV. Costs nothing unless an open
        # bet starts within CLV_CAPTURE_MINUTES.
        if config.ODDS_API_KEY:
            ledger = bets.load_bets()
            cache = {"events": {}, "remaining": None, "credits_used": 0}
            used = clv.capture_closing(ledger, cache)
            bets.save_bets(ledger)
            print(f"Credits used: {used}")
        return

    if scheduling.in_slow_mode(config.SLOW_MODE_START, config.SLOW_MODE_END):
        last = _read_json(config.SLOW_MODE_FILE).get("last_full_scan")
        if scheduling.slow_mode_skip(last, config.SLOW_MODE_INTERVAL_MINUTES):
            print(f"Slow mode ({config.SLOW_MODE_START} to {config.SLOW_MODE_END}): last full scan {last}, "
                  f"next one at least {config.SLOW_MODE_INTERVAL_MINUTES} min after it - skipping.")
            if config.ODDS_API_KEY:
                ledger = bets.load_bets()
                cache = {"events": {}, "remaining": None, "credits_used": 0}
                used = clv.capture_closing(ledger, cache)
                bets.save_bets(ledger)
                print(f"Credits used: {used}")
            return
        _write_json(config.SLOW_MODE_FILE, {"last_full_scan": datetime.now(timezone.utc).isoformat()})

    if not config.ODDS_API_KEY:
        print("ERROR: ODDS_API_KEY not set.")
        sys.exit(1)

    candidates = bets.load_candidates()
    bet_ledger = bets.load_bets()

    # Commands first: a /bet sent since the last run must be in the ledger before
    # the scan decides what to alert on, or the pick you just logged alerts again.
    offer_store = offers.load()
    process_commands(candidates, bet_ledger, offer_store)

    # Closing prices for bets logged late (after the last pre-kickoff scan): fill from
    # the snapshots stored by earlier runs, so CLV isn't lost.
    closing_store = closing_lines.load()
    def _redo_clv(b):
        b["clv_pct"] = bets.compute_clv_pct(b)
        b["net_clv_pct"] = bets.compute_net_clv_pct(b)
    try:
        filled = closing_lines.fill_missing(bet_ledger, closing_store, _redo_clv)
        if filled:
            print(f"Filled closing price from stored snapshots for {len(filled)} bet(s): {', '.join(filled)}")
    except Exception as e:
        print(f"Closing-line fill failed: {e}")

    archived = bets.archive_before(bet_ledger, config.PINNACLE_ERA_START)
    if archived:
        telegram_commands.send_message(
            f"🗄️ Archived {len(archived)} bet(s) from before Pinnacle became the reference line "
            f"(12 Oct) - a different model. They're kept in {bets.ARCHIVE_FILE} but no longer "
            f"count in /record, /stats, /breakdown or the daily report.")

    config.set_current_bankroll(config.bankroll_from_ledger(bet_ledger))   # stake suggestions follow your P&L

    fixed = bets.fix_soccer_draw_voids(bet_ledger)
    if fixed:
        lines = [f"🔧 Corrected {len(fixed)} soccer bet(s) that were wrongly voided on a draw "
                 f"(a drawn match loses a bet on a team):"]
        for bid in fixed:
            b = bet_ledger[bid]
            lines.append(f"{bid} · {b['outcome']} @ {b['price']} · {b['away_team']} @ {b['home_team']} "
                         f"-> LOST ${b['stake']:g}")
        telegram_commands.send_message("\n".join(lines))

    odds_cache = {"events": {}, "remaining": None, "credits_used": 0, "closing_lines": closing_store, "offers": offer_store}
    credits_used = run_scan(candidates, bet_ledger, odds_cache)

    # Surface silent odds-pull failures (e.g. out of credits) and low credits.
    try:
        health.report(odds_cache.get("failures", []), odds_cache.get("pulls_ok", 0),
                      odds_cache.get("remaining"))
    except Exception as e:
        print(f"Health check failed: {e}")

    # After commands, so a bet logged this run gets a snapshot straight away.
    clv.capture_closing(bet_ledger, odds_cache)
    try:
        for _sid, msg in offers.remind(offer_store) + offers.expire(offer_store):
            telegram_commands.send_message(msg)
        offers.prune(offer_store)
        offers.save(offer_store)
    except Exception as e:
        print(f"Offer expiry/save failed: {e}")
    try:
        closing_lines.prune(closing_store)
        closing_lines.fill_missing(bet_ledger, closing_store, _redo_clv)
        closing_lines.save(closing_store)
    except Exception as e:
        print(f"Closing-line save failed: {e}")

    now_iso = datetime.now(timezone.utc).isoformat()
    bets.prune_candidates(candidates, now_iso)
    bets.save_candidates(candidates)

    resolve_open_bets(bet_ledger)
    try:
        daily_digest.remind_awaiting_settlement(bet_ledger, datetime.now(timezone.utc),
                                                telegram_commands.send_message)
    except Exception as e:
        print(f"Settle reminder failed (will retry next run): {e}")
    send_monthly_digest_if_due(bet_ledger)
    try:
        daily_digest.send_daily_digest_if_due(candidates, bet_ledger, odds_cache)
    except Exception as e:
        print(f"Daily digest failed (will retry next run): {e}")
    bets.save_candidates(candidates)  # digest may have registered slate ids
    bets.save_bets(bet_ledger)

    print(f"\nTotal credits used this run: {credits_used + odds_cache['credits_used']}")


if __name__ == "__main__":
    main()
