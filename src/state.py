"""Simple JSON-file state so we don't re-alert the same opportunity every run.
Persisted by committing data/state.json back to the repo after each GitHub
Actions run (see .github/workflows/scan.yml)."""

import json
from pathlib import Path

from . import config


def load_state() -> dict:
    path = Path(config.STATE_FILE)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return {}


def save_state(state: dict):
    path = Path(config.STATE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2))


def make_key(opp: dict) -> str:
    return f"{opp['event_id']}:{opp['bookmaker_key']}:{opp['outcome']}" + (":arb" if opp.get("arb") else "")


def _metric(opp: dict) -> float:
    """What a re-alert is judged on: the locked profit % for an arb, else the edge."""
    return opp["arb"]["profit_pct"] if opp.get("arb") else opp["ev_pct"]


def filter_new_or_changed(opportunities: list[dict], state: dict) -> list[dict]:
    """Return opportunities that are new, or that have got better since the LAST ALERT by at
    least MIN_EV_DELTA_TO_REALERT percentage points.

    The comparison is against the edge we last alerted on, not the previous scan: judging
    against the previous scan let an edge that wobbles by about a point (15.9 -> 14.7 -> 15.9)
    re-alert the same pick every few scans. A drop is never re-alerted, because there is
    nothing new to act on."""
    fresh = []
    for opp in opportunities:
        key = make_key(opp)
        prev = state.get(key)
        metric = _metric(opp)
        last_alerted = None if prev is None else prev.get("alerted_ev", prev["ev_pct"])
        alert = last_alerted is None or metric - last_alerted >= config.MIN_EV_DELTA_TO_REALERT
        if alert:
            fresh.append(opp)
        state[key] = {"ev_pct": metric, "alerted_ev": metric if alert else last_alerted,
                      "commence_time": opp["commence_time"]}
    return fresh


def prune_expired(state: dict, now_iso: str):
    """Drop state entries for events that have already started, so keys don't
    grow forever and so a repeat matchup later isn't seen as 'already alerted'."""
    for key in list(state.keys()):
        if state[key].get("commence_time", "9999") < now_iso:
            del state[key]
