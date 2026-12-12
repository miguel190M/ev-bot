"""A pick must not be re-alerted just because its edge wobbles, and keeps one id."""
from src import bets, state, config


def opp(ev, price=2.35, book="sportsbet", outcome="Bostan", market="h2h"):
    return {"event_id": "e1", "bookmaker_key": book, "bookmaker_title": book, "outcome": outcome, "market_key": market,
            "price": price, "ev_pct": ev, "commence_time": "2030-01-01T00:00:00Z"}


def test_wobble_does_not_realert_but_a_real_improvement_does():
    st = {}
    assert len(state.filter_new_or_changed([opp(15.9)], st)) == 1            # first time
    assert state.filter_new_or_changed([opp(14.7)], st) == []                # dips ~1pp: nothing new
    assert state.filter_new_or_changed([opp(15.9)], st) == []                # back to where we alerted: still nothing
    assert state.filter_new_or_changed([opp(16.5)], st) == []                # +0.6pp over the alert: below the threshold
    assert state.filter_new_or_changed([opp(11.6, price=2.25)], st) == []    # worse: never
    assert state.filter_new_or_changed([opp(15.0)], st) == []
    assert len(state.filter_new_or_changed([opp(17.0)], st)) == 1            # +1.1pp over the 15.9 we alerted on
    assert state.filter_new_or_changed([opp(17.5)], st) == []                # compared with 17.0 now
    assert len(state.filter_new_or_changed([opp(18.2)], st)) == 1


def test_old_state_entries_without_alerted_ev_still_work():
    st = {"e1:sportsbet:Bostan": {"ev_pct": 10.0, "commence_time": "2030-01-01T00:00:00Z"}}
    assert state.filter_new_or_changed([opp(10.4)], st) == []
    assert len(state.filter_new_or_changed([opp(11.5)], st)) == 1


def test_other_books_and_arbs_are_separate_picks():
    st = {}
    assert len(state.filter_new_or_changed([opp(5.0), opp(5.0, book="betfair_ex_au")], st)) == 2
    assert state.filter_new_or_changed([opp(5.0), opp(5.0, book="betfair_ex_au")], st) == []


def test_realert_reuses_the_candidate_id():
    cands = {}
    first = bets.register_candidate(opp(15.9), cands)
    again = bets.register_candidate(opp(17.2, price=2.4), cands)
    assert again == first and len(cands) == 1 and cands[first]["price"] == 2.4
    other = bets.register_candidate(opp(6.0, book="betfair_ex_au"), cands)      # a different book is its own pick
    assert other != first and len(cands) == 2
    arb = dict(opp(3.0), arb={"profit_pct": 3.0})
    assert bets.register_candidate(arb, cands) not in (first, other)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
    print("all passed")
