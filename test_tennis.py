"""Tennis games totals + handicaps (added 2026-12-07)."""
from datetime import datetime, timezone
from src import config, bets, daily_digest

K = "tennis_atp_aus_open_singles"


def cost(k):
    return len(config.get_markets_for_sport(k).split(",")) * len(config.get_regions_for_sport(k).split(","))


def test_markets_cost_and_cadence():
    for k in (K, "tennis_wta_aus_open_singles", "tennis_atp_paris_masters"):
        assert config.get_markets_for_sport(k) == "h2h,totals,spreads"
        assert cost(k) == 6
        assert config.get_near_interval_minutes(k) == 60
    assert config.get_markets_for_sport("boxing_boxing") == "h2h"      # others untouched


def test_totals_and_handicaps_are_settled_by_hand():
    def bet(m):
        return {"sport_key": K, "market_key": m, "status": "open", "home_team": "A", "away_team": "B",
                "outcome": "Over 22.5" if m == "totals" else "A -3.5", "commence_time": "2026-01-20T01:00:00Z",
                "stake": 10.0, "price": 1.9, "commission": 0.0}
    assert config.needs_manual_settle(bet("totals")) and config.needs_manual_settle(bet("spreads"))
    assert not config.needs_manual_settle(bet("h2h"))
    assert config.needs_manual_settle({"sport_key": "boxing_boxing"})
    for m in ("totals", "spreads"):
        b = bet(m)
        assert bets.resolve_bet(b, {"A": 2, "B": 0}) is False and b["status"] == "open"   # sets must not be read as games
    h = bet("h2h"); h["outcome"] = "A"
    assert bets.resolve_bet(h, {"A": 2, "B": 0}) is True and h["status"] == "won"
    # shows up in the awaiting-settlement list once the match is long over
    ledger = {"t1": bet("totals")}
    assert [bid for bid, _ in daily_digest.awaiting_settlement(ledger, datetime(2026, 1, 21, tzinfo=timezone.utc))] == ["t1"]


if __name__ == "__main__":
    test_markets_cost_and_cadence(); test_totals_and_handicaps_are_settled_by_hand(); print("all passed")
