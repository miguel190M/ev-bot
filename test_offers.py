"""Betfair offer watching: notices when Betfair's back price reaches an unmatched offer."""
import os, tempfile
from datetime import datetime, timedelta, timezone
from unittest import mock

from src import offers, config

NOW = datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc)
OPP = {"event_id": "e1", "sport_key": "boxing_boxing", "market_key": "h2h", "outcome": "Rocha",
       "home_team": "Rocha", "away_team": "Walker", "commence_time": (NOW + timedelta(hours=5)).isoformat()}


def event(bf_price, start=None):
    def bk(key, a, b):
        return {"key": key, "title": key, "markets": [{"key": "h2h", "outcomes": [
            {"name": "Rocha", "price": a}, {"name": "Walker", "price": b}]}]}
    return {"id": "e1", "commence_time": start or OPP["commence_time"],
            "bookmakers": [bk("pinnacle", 1.50, 2.70), bk("betfair_ex_au", bf_price, 3.0)]}


def test_parse():
    assert offers.parse_offer_command("/offer 87EC4 20 @2.15") == ("87ec4", 20.0, 2.15)
    assert offers.parse_offer_command("/offer 87ec4 20@2.15") == ("87ec4", 20.0, 2.15)
    assert offers.parse_offer_command("/offer 87ec4 cancel") == ("87ec4", None, None)
    assert offers.parse_offer_command("/offer 87ec4 20") is None
    assert offers.parse_offer_command("/bet 87ec4 20 @2.15") is None
    assert offers.is_offers_command("/offers") and not offers.is_offers_command("/offer")


def test_add_validates():
    store = {}
    assert offers.add(store, "a1", 20, 1.60, OPP, NOW) is None and store["a1"]["status"] == "waiting"
    assert offers.add({}, "a1", 20, 1.60, {**OPP, "market_key": "totals"}, NOW)       # Betfair only prices h2h
    assert offers.add({}, "a1", 20, 0.5, OPP, NOW) and offers.add({}, "a1", 0, 1.6, OPP, NOW)


def test_notice_only_when_price_reaches_offer_and_only_once():
    store = {}
    offers.add(store, "a1", 20, 1.60, OPP, NOW)
    assert offers.check_event(store, event(1.52), NOW) == []                        # below the offer: still waiting
    assert store["a1"]["last_seen"] == 1.52 and store["a1"]["status"] == "waiting"
    (sid, msg), = offers.check_event(store, event(1.61), NOW)                       # reached it
    assert sid == "a1" and "/bet a1 20 @1.6 on betfair" in msg and store["a1"]["status"] == "matched"
    assert offers.check_event(store, event(1.70), NOW) == []                        # never twice
    assert offers.check_event({}, event(1.7), NOW) == []
    other = {"id": "zzz", **{k: v for k, v in event(1.9).items() if k != "id"}}
    s2 = {}; offers.add(s2, "a1", 20, 1.60, OPP, NOW)
    assert offers.check_event(s2, other, NOW) == []                                 # different event ignored


def test_expiry_and_prune_and_freshness():
    store = {}
    offers.add(store, "a1", 20, 1.60, OPP, NOW)
    offers.check_event(store, event(1.45), NOW)
    assert offers.expire(store, NOW) == []                                          # not started yet
    assert offers.sports_to_keep_fresh(store, NOW, 3) == set()                      # 5h away
    assert offers.sports_to_keep_fresh(store, NOW + timedelta(hours=3), 3) == {"boxing_boxing"}
    later = NOW + timedelta(hours=6)
    (sid, msg), = offers.expire(store, later)
    assert "never reached" in msg and "1.45" in msg and store["a1"]["status"] == "expired"
    assert offers.expire(store, later) == []
    offers.prune(store, later + timedelta(days=4))
    assert store == {}


def test_reminders():
    with mock.patch.object(config, "OFFER_REMIND_MINUTES", [90, 30]):
        _reminders()


def test_single_reminder_default():
    assert config.OFFER_REMIND_MINUTES == [40]
    store = {}; offers.add(store, "a1", 20, 1.60, OPP, NOW)            # starts NOW+5h
    assert offers.remind(store, NOW + timedelta(hours=4, minutes=10)) == []    # 50 min out
    (sid, msg), = offers.remind(store, NOW + timedelta(hours=4, minutes=25))  # 35 min out
    assert "~35 min" in msg
    assert offers.remind(store, NOW + timedelta(hours=4, minutes=45)) == []    # once only


def _reminders():
    store = {}
    offers.add(store, "a1", 20, 1.60, OPP, NOW)                       # starts NOW+5h
    offers.check_event(store, event(1.45), NOW)
    assert offers.remind(store, NOW + timedelta(hours=3)) == []         # 120 min out: too early
    (sid, msg), = offers.remind(store, NOW + timedelta(hours=3, minutes=40))   # 80 min out
    assert "~80 min" in msg and "1.45 vs your 1.6" in msg and "/offer a1 20 @<new price>" in msg
    assert offers.remind(store, NOW + timedelta(hours=3, minutes=50)) == []    # same threshold: once only
    assert len(offers.remind(store, NOW + timedelta(hours=4, minutes=40))) == 1  # 20 min out: second reminder
    assert offers.remind(store, NOW + timedelta(hours=4, minutes=50)) == []
    assert offers.remind(store, NOW + timedelta(hours=6)) == []                # started: expire() handles it
    s2 = {}; offers.add(s2, "b", 20, 1.6, OPP, NOW)
    assert len(offers.remind(s2, NOW + timedelta(hours=4, minutes=45))) == 1   # jumped past both: one message
    assert offers.remind(s2, NOW + timedelta(hours=4, minutes=50)) == []
    offers.add(s2, "b", 20, 1.55, OPP, NOW)                            # repricing resets reminders
    assert len(offers.remind(s2, NOW + timedelta(hours=4, minutes=45))) == 1
    m = {}; offers.add(m, "c", 20, 1.6, OPP, NOW); offers.check_event(m, event(1.7), NOW)
    assert offers.remind(m, NOW + timedelta(hours=4, minutes=45)) == []        # matched: no reminder


def test_logging_the_bet_stops_the_watch():
    import main
    store = {}; out = []
    offers.add(store, "a1", 20, 1.60, OPP, NOW)
    cands = {"a1": {**OPP, "bookmaker_key": "betfair_ex_au", "bookmaker_title": "Betfair", "price": 1.6,
                    "fair_odds": 1.5, "ev_pct": 5.0, "anchor": "pinnacle", "fair_probability": 0.66, "commission": 0.03, "suggested_stake": 20}}
    with mock.patch.object(main.telegram_commands, "get_new_messages", return_value=["/bet a1 20 @1.60 on betfair"]), \
         mock.patch.object(main.telegram_commands, "send_message", side_effect=out.append), \
         mock.patch.object(main.bets, "save_bets", create=True):
        ledger = {}
        main.process_commands(cands, ledger, store)
    assert len(ledger) == 1 and "a1" not in store


def test_help_and_start():
    from src import telegram_commands as tc
    assert tc.is_help_command("/start") and tc.is_help_command("/help") and tc.is_help_command("/HELP@my_bot")
    assert not tc.is_help_command("/starting") and not tc.is_help_command("help me")
    for cmd in ("/bet", "/offer", "/settle", "/open", "/stats", "/breakdown", "/quotes"):
        assert cmd in tc.HELP_TEXT


def test_roundtrip_and_list():
    store = {}
    offers.add(store, "a1", 20, 1.60, OPP, NOW)
    with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "OFFERS_FILE", os.path.join(d, "o.json")):
        offers.save(store); assert offers.load() == store
    assert "a1" in offers.list_text(store) and "No Betfair offers" in offers.list_text({})


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
    print("all passed")
