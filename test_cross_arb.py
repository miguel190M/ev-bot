"""Cross-book arbitrage with nothing held (Stars v Heat, 20 Dec 2026, was the first real one)."""
from unittest import mock

from src import bets, config, ev_calculator as ev, state, telegram_alerts


def book(key, market, outs):
    return {"key": key, "title": key, "markets": [{"key": market, "outcomes": [{"name": n, "price": p, **({"point": pt} if pt else {})} for n, p, pt in outs]}]}


def event(bf=(2.72, 1.55), sb=(2.05, 1.76), tab=None, totals=None):
    bms = [book("betfair_ex_au", "h2h", [("Brisbane Heat", bf[0], None), ("Melbourne Stars", bf[1], None)]),
           book("sportsbet", "h2h", [("Brisbane Heat", sb[0], None), ("Melbourne Stars", sb[1], None)]),
           book("pinnacle", "h2h", [("Brisbane Heat", 2.40, None), ("Melbourne Stars", 1.60, None)])]
    if tab:
        bms.append(book("tab", "h2h", [("Brisbane Heat", tab[0], None), ("Melbourne Stars", tab[1], None)]))
    if totals:
        for key, (o, u) in totals.items():
            bms.append(book(key, "totals", [("Over", o, 340.5), ("Under", u, 340.5)]))
    return {"id": "e1", "sport_key": "cricket_big_bash", "commence_time": "2030-12-21T08:15:00Z",
            "home_team": "Melbourne Stars", "away_team": "Brisbane Heat", "bookmakers": bms}


def test_finds_the_stars_heat_arb_with_balanced_stakes():
    with mock.patch.object(config, "DEFAULT_COMMISSION_RATE", 0.03):
        (arb,) = ev.find_cross_arbs(event(), outlay=250)
    heat, stars = sorted(arb["legs"], key=lambda l: l["outcome"])
    assert (heat["bookmaker_key"], heat["price"]) == ("betfair_ex_au", 2.72)
    assert (stars["bookmaker_key"], stars["price"]) == ("sportsbet", 1.76)
    assert abs(arb["outlay"] - 250) < 0.05 and 5.5 < arb["profit_pct"] < 6.5
    heat_pay = heat["xarb_stake"] * (1 + 1.72 * 0.97)                       # Betfair pays net of commission
    stars_pay = stars["xarb_stake"] * 1.76
    assert abs(heat_pay - stars_pay) < 1.0 and min(heat_pay, stars_pay) > arb["outlay"]


def test_no_arb_when_prices_are_normal_or_both_best_prices_are_at_one_book():
    assert ev.find_cross_arbs(event(bf=(2.30, 1.62), sb=(2.05, 1.76))) == []     # sum of implied > 1
    one_book = event(bf=(1.5, 1.5), sb=(2.8, 2.8))                                # best on both sides is Sportsbet: no arb possible
    assert ev.find_cross_arbs(one_book) == []


def test_threshold_and_commission_matter():
    with mock.patch.object(config, "CROSS_ARB_MIN_PROFIT_PCT", 8.0):
        assert ev.find_cross_arbs(event()) == []
    with mock.patch.object(config, "DEFAULT_COMMISSION_RATE", 0.10):
        thin = ev.find_cross_arbs(event(), outlay=100)
        assert all(a["profit_pct"] < 5 for a in thin)                             # 10% commission eats most of it


def test_best_price_can_come_from_any_bettable_book_and_pinnacle_is_never_a_leg():
    arbs = ev.find_cross_arbs(event(sb=(2.05, 1.50), tab=(1.9, 1.78)))
    (arb,) = arbs
    assert {l["bookmaker_key"] for l in arb["legs"]} == {"betfair_ex_au", "tab"}


def test_totals_over_under():
    ev_ = event(bf=(1.5, 1.5), sb=(2.8, 2.8), totals={"sportsbet": (2.20, 1.60), "tab": (1.60, 2.20)})
    arbs = [a for a in ev.find_cross_arbs(ev_) if a["market_key"] == "totals"]
    assert len(arbs) == 1 and arbs[0]["profit_pct"] > 3
    assert {l["outcome"] for l in arbs[0]["legs"]} == {"Over 340.5", "Under 340.5"}


def test_alert_text_and_candidates_and_dedupe():
    with mock.patch.object(config, "DEFAULT_COMMISSION_RATE", 0.03):
        (arb,) = ev.find_cross_arbs(event(), outlay=250)
    cands = {}
    ids = [bets.register_candidate(l, cands) for l in arb["legs"]]
    text = telegram_alerts.format_cross_arb(arb, ids)
    assert "ARBITRAGE" in text and f"/bet {ids[0]} " in text and f"/bet {ids[1]} " in text and "Betfair leg first" in text
    st = {}
    pseudo = lambda pct: [{"event_id": "e1", "bookmaker_key": "xarb", "outcome": "h2h|x", "ev_pct": pct, "commence_time": "2030-12-21T08:15:00Z"}]
    assert len(state.filter_new_or_changed(pseudo(5.4), st)) == 1
    assert state.filter_new_or_changed(pseudo(5.0), st) == [] and state.filter_new_or_changed(pseudo(5.9), st) == []
    assert len(state.filter_new_or_changed(pseudo(6.5), st)) == 1


def test_prompt_command():
    from src import telegram_commands as tc
    assert tc.is_prompt_command("/prompt") and tc.is_prompt_command("/Prompt@my_bot") and not tc.is_prompt_command("prompt")
    assert "scripts/arb_sweep.py" in tc.ARB_PROMPT and "/prompt" in tc.HELP_TEXT


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
    print("all passed")
