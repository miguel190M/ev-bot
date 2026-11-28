"""AU book price quality vs Pinnacle. Run: python test_bookquality.py"""
import os
import tempfile
from unittest import mock

from src import book_quality as bq, config, telegram_commands as tc
import main


def bm(key, *prices, names=("A", "B")):
    return {"key": key, "title": key, "markets": [{"key": "h2h", "outcomes": [
        {"name": n, "price": p} for n, p in zip(names, prices)]}]}


def ev(*books, sport="basketball_nba"):
    return {"id": "e", "sport_key": sport, "home_team": "A", "away_team": "B", "bookmakers": list(books)}


def _fresh():
    return mock.patch.object(config, "QUALITY_FILE", os.path.join(tempfile.mkdtemp(), "q.json"))


def test_scoring():
    store = bq.update({}, {"basketball_nba": [ev(
        bm("pinnacle", 1.95, 1.95), bm("tab", 1.90, 1.90), bm("neds", 2.00, 1.80), bm("sportsbet", 2.00, 1.95),
        bm("bet365_au", 1.90, 1.90, names=("A", "C")),       # different outcomes: not comparable
        bm("williamhill_us", 2.5, 2.5))]}, )                 # not an AU book
    b = store["books"]
    assert set(b) == {"tab", "neds", "sportsbet"} and store["ref_markets"]["basketball_nba"] == 1
    t = b["tab"]["sports"]["basketball_nba"]
    assert abs(t["margin"] - (2 / 1.9 - 1)) < 1e-9 and abs(t["ev"] - (-0.10)) < 1e-9 and t["pos"] == 0 and t["best"] == 0
    n = b["neds"]["sports"]["basketball_nba"]
    assert abs(n["margin"] - (1 / 2 + 1 / 1.8 - 1)) < 1e-9 and abs(n["ev"] - (0.0 - 0.10)) < 1e-9 and n["pos"] == 1
    s = b["sportsbet"]["sports"]["basketball_nba"]
    assert s["best"] == 2 and abs(s["ev"] - (-0.025)) < 1e-9 and s["pos"] == 1     # 2.00 (tie) and 1.95 are the top prices
    assert n["best"] == 1                                                              # neds only ties on A


def test_no_pinnacle_no_score_and_three_way_and_commission():
    assert bq.update({}, {"x": [ev(bm("tab", 1.9, 1.9))]}) == {"books": {}}
    three = ev(bm("pinnacle", 2.5, 3.2, 3.0, names=("A", "B", "Draw")), bm("tab", 2.6, 3.0, 3.0, names=("A", "B", "Draw")),
               sport="soccer_epl")
    store = bq.update({}, {"soccer_epl": [three]})
    assert store["books"]["tab"]["sports"]["soccer_epl"]["outs"] == 3
    # Betfair: commission lowers the effective price, so its edge is lower than the same raw price at a no-commission book
    e = ev(bm("pinnacle", 2.0, 2.0), bm("betfair_ex_au", 2.1, 2.1), bm("tab", 2.1, 2.1), sport="icehockey_nhl")
    b = bq.update({}, {"icehockey_nhl": [e]})["books"]
    assert b["betfair_ex_au"]["sports"]["icehockey_nhl"]["ev"] < b["tab"]["sports"]["icehockey_nhl"]["ev"]


def test_report_and_command():
    with _fresh():
        assert "Not enough data" in bq.report()
        for _ in range(25):
            bq.record_run({"basketball_nba": [ev(bm("pinnacle", 1.95, 1.95), bm("tab", 1.90, 1.90), bm("neds", 2.00, 1.80),
                                                  bm("sportsbet", 2.00, 1.95), bm("playup", 1.95, 1.95))]})
        r = bq.report()
        assert "25 scans, 25 Pinnacle-priced h2h markets" in r
        assert r.index("sportsbet") < r.index("tab")                               # sorted best edge first
        assert [l.split()[0] for l in r.splitlines() if l[:2] in ("1 ", "2 ", "3 ", "4 ")] == ["1", "2", "3", "4"]   # numbered ranks
        bq.record_run({"basketball_nba": [ev(bm("pinnacle", 1.95, 1.95), bm("neds", 2.0, 1.9), bm("dabble_au", 2.1, 1.8))]})
        assert "Too few markets yet to rank: dabble_au (1)" in bq.report()         # thin books listed, not hidden
        assert "NextBet" in r and "Not enough data yet for 'soccer'" in bq.report("soccer") and "- nba" in bq.report("nba")
    assert tc.parse_bookquality_command("/bookquality") == "" and tc.parse_bookquality_command("/margins nba") == "nba"
    assert tc.parse_bookquality_command("/books") is None
    sent = []
    with _fresh(), mock.patch.object(tc, "get_new_messages", return_value=["/bookquality"]), \
            mock.patch.object(tc, "send_message", side_effect=sent.append):
        main.process_commands({}, {})
    assert sent and "Not enough data" in sent[0]


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
    print("all passed")
