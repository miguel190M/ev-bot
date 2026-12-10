"""Closing-line store: late-logged bets still get CLV."""
import json, os, tempfile
from datetime import datetime, timedelta, timezone
from unittest import mock

from src import closing_lines as cl, bets, config

NOW = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)


def event(start, pin=(1.20, 4.50)):
    def bk(key, a, b):
        return {"key": key, "title": key, "markets": [{"key": "h2h", "outcomes": [
            {"name": "Sirenko", "price": a}, {"name": "Martin", "price": b}]}]}
    return {"id": "e1", "sport_key": "boxing_boxing", "commence_time": start.isoformat().replace("+00:00", "Z"),
            "home_team": "Sirenko", "away_team": "Martin", "bookmakers": [bk("pinnacle", *pin), bk("sportsbet", 1.33, 3.4)]}


def test_update_stores_only_events_inside_window_and_fill_uses_last_pre_kickoff_snapshot():
    store = {}
    ev = event(NOW + timedelta(hours=2))
    assert cl.update(store, [ev], "boxing_boxing", now=NOW) >= 2
    assert cl.update({}, [event(NOW + timedelta(hours=9))], "boxing_boxing", now=NOW) == 0     # too early
    assert cl.update({}, [event(NOW - timedelta(minutes=5))], "boxing_boxing", now=NOW) == 0   # already started
    snap = store["e1|h2h|Sirenko"]["f"]
    assert 1.1 < snap < 1.3

    # a bet logged after kickoff (no closing price) gets the stored one and CLV is redone
    bet = {"event_id": "e1", "market_key": "h2h", "outcome": "Sirenko", "commence_time": ev["commence_time"],
           "status": "won", "price": 1.34, "stake": 10.0, "commission": 0.03, "profit": 1.0}
    done = []
    assert cl.fill_missing({"b": bet}, store, lambda b: done.append(b)) == ["b"]
    assert bet["closing_fair_odds"] == snap and done == [bet]
    # never overwrites an existing closing price
    bet["closing_fair_odds"] = 9.99
    assert cl.fill_missing({"b": bet}, store, lambda b: None) == []


def test_betfair_closing_view_is_stored_normalised_and_kept_on_the_bet():
    ev = event(NOW + timedelta(hours=2))
    ev["bookmakers"].append({"key": "betfair_ex_au", "title": "Betfair", "markets": [{"key": "h2h", "outcomes": [
        {"name": "Sirenko", "price": 1.25}, {"name": "Martin", "price": 4.2}]}]})
    f = cl.betfair_fair_odds(ev, "Sirenko")
    total = 1 / 1.25 + 1 / 4.2
    assert abs(f - round(total * 1.25, 3)) < 1e-9 and 1.2 < f < 1.3
    assert cl.betfair_fair_odds(event(NOW + timedelta(hours=2)), "Sirenko") is None       # no Betfair quote
    store = {}
    cl.update(store, [ev], "boxing_boxing", now=NOW)
    assert store["e1|h2h|Sirenko"]["b"] == f
    bet = {"event_id": "e1", "market_key": "h2h", "outcome": "Sirenko", "commence_time": ev["commence_time"],
           "status": "open", "price": 1.3, "closing_fair_odds": 1.22}                       # already has Pinnacle closing
    assert cl.fill_missing({"b": bet}, store, lambda b: None) == [] and bet["closing_betfair_odds"] == f
    assert bet["closing_fair_odds"] == 1.22


def test_snapshot_taken_after_kickoff_is_not_used():
    ev = event(NOW + timedelta(hours=1))
    store = {}
    cl.update(store, [ev], "boxing_boxing", now=NOW)
    store["e1|h2h|Sirenko"]["t"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    bet = {"event_id": "e1", "market_key": "h2h", "outcome": "Sirenko", "commence_time": ev["commence_time"], "status": "open"}
    assert cl.fill_missing({"b": bet}, store, lambda b: None) == [] and "closing_fair_odds" not in bet


def test_prune_and_roundtrip():
    store = {}
    cl.update(store, [event(NOW + timedelta(hours=2))], "boxing_boxing", now=NOW)
    with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "CLOSING_LINES_FILE", os.path.join(d, "c.json")):
        cl.save(store)
        assert cl.load() == store
    cl.prune(store, now=NOW + timedelta(days=cl.KEEP_DAYS + 1))
    assert store == {}


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
    print("all passed")
