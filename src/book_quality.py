"""Which Australian bookmaker prices best against Pinnacle's fair line?

Every run, for each head-to-head market Pinnacle prices, every AU book quoting
the same outcomes is scored on:
  margin  - its overround (sum of 1/price - 1): lower = tighter prices
  edge    - average EV of backing every outcome at that book vs Pinnacle's
            de-vigged (Shin) probabilities, net of commission: higher = better
  >=fair  - share of outcomes priced at or above Pinnacle's fair odds
  best    - share of outcomes where the book had the highest price of all AU books
Totals are cumulative in data/book_quality.json; /bookquality prints the table.
Counts are market-scans (the same game is scored on every run that scans it), so
read them as ratios. This only measures prices: limits, service and payment
speed are not in the feed.
"""

import json
from pathlib import Path

from . import config
from . import ev_calculator as ev

AU_BOOKS = {"bet365_au", "betfair_ex_au", "betr_au", "betright", "dabble_au", "ladbrokes_au", "neds",
            "picklebet_au", "playup", "pointsbetau", "sportsbet", "swiftbet", "tab", "tabtouch", "unibet"}
BANDS = (("short (<1.5)", 1.5), ("mid (1.5-2.5)", 2.5), ("long (2.5+)", 1e9))
MIN_MARKETS_SHOWN = 20


def _load() -> dict:
    try:
        d = json.loads(Path(config.QUALITY_FILE).read_text())
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _band(price: float) -> str:
    return next(name for name, hi in BANDS if price < hi)


def update(store: dict, events_by_sport: dict) -> dict:
    books = store.setdefault("books", {})
    for sport, events in events_by_sport.items():
        for event in events:
            bms = {bm["key"]: bm for bm in event.get("bookmakers", [])}
            pin = bms.get("pinnacle")
            pm = next((m for m in (pin or {}).get("markets", []) if m["key"] == "h2h"), None)
            if not pm or len(pm.get("outcomes", [])) < 2:
                continue
            fair = ev.devig_probabilities(pm["outcomes"])
            if not fair:
                continue
            store.setdefault("ref_markets", {})[sport] = store.get("ref_markets", {}).get(sport, 0) + 1
            quoted = {}                                          # book -> {outcome: effective price}
            for key, bm in bms.items():
                if key not in AU_BOOKS:
                    continue
                m = next((m for m in bm.get("markets", []) if m["key"] == "h2h"), None)
                if not m or {ev._outcome_key(o) for o in m["outcomes"]} != set(fair):
                    continue
                comm = config.get_commission_rate(key, sport)
                quoted[key] = {ev._outcome_key(o): (o["price"], ev._effective_price(o["price"], comm))
                               for o in m["outcomes"] if o.get("price")}
                if len(quoted[key]) != len(fair):
                    del quoted[key]
            for key, prices in quoted.items():
                b = books.setdefault(key, {"title": bms[key].get("title", key), "sports": {}, "bands": {}})
                s = b["sports"].setdefault(sport, {"mkts": 0, "margin": 0.0, "outs": 0, "ev": 0.0, "pos": 0, "best": 0})
                s["mkts"] += 1
                s["margin"] += sum(1 / p for p, _ in prices.values()) - 1
                for out, (raw, eff) in prices.items():
                    e = fair[out] * eff - 1
                    s["outs"] += 1
                    s["ev"] += e
                    s["pos"] += e >= 0
                    s["best"] += eff >= max(q[out][1] for q in quoted.values()) - 1e-9
                    bd = b["bands"].setdefault(_band(raw), {"outs": 0, "ev": 0.0})
                    bd["outs"] += 1
                    bd["ev"] += e
    return store


def record_run(events_by_sport: dict) -> None:
    if not events_by_sport:
        return
    store = update(_load(), events_by_sport)
    store["runs"] = store.get("runs", 0) + 1
    Path(config.QUALITY_FILE).parent.mkdir(parents=True, exist_ok=True)
    Path(config.QUALITY_FILE).write_text(json.dumps(store, indent=1, sort_keys=True))


def _agg(b: dict, sport_filter: str):
    t = {"mkts": 0, "margin": 0.0, "outs": 0, "ev": 0.0, "pos": 0, "best": 0}
    for sport, s in b["sports"].items():
        if not sport_filter or sport_filter in sport.lower():
            for k in t:
                t[k] += s[k]
    return t


def _name(key: str, b: dict) -> str:
    return config.BOOK_KEY_ALIASES.get(key, (key, b.get("title", key)))[1]


def report(sport_filter: str | None = None) -> str:
    store = _load()
    f = (sport_filter or "").strip().lower()
    rows, thin = [], []
    for key, b in store.get("books", {}).items():
        t = _agg(b, f)
        if t["mkts"] >= MIN_MARKETS_SHOWN:
            rows.append((t["ev"] / t["outs"], key, b, t))
        elif t["mkts"]:
            thin.append(f"{_name(key, b)} ({t['mkts']})")
    if not rows:
        return ("Not enough data yet" + (f" for '{sport_filter}'" if f else "") +
                f" (a book needs {MIN_MARKETS_SHOWN}+ scored markets) - it builds up each scan.")
    ref = sum(n for sp, n in store.get("ref_markets", {}).items() if not f or f in sp.lower())
    rows.sort(reverse=True)
    out = [f"AU bookmakers ranked by price vs Pinnacle fair line{' - ' + sport_filter if f else ''}",
           f"({store.get('runs', 0)} scans, {ref} Pinnacle-priced h2h markets)", "",
           "#  book           margin   edge   >=fair  best   covers"]
    for i, (_, key, b, t) in enumerate(rows, 1):
        out.append(f"{i:<2} {_name(key, b)[:13]:13} {100 * t['margin'] / t['mkts']:5.1f}% {100 * t['ev'] / t['outs']:+5.1f}% "
                   f"{100 * t['pos'] / t['outs']:5.0f}% {100 * t['best'] / t['outs']:5.0f}% {100 * t['mkts'] / ref if ref else 0:5.0f}%")
    if thin:
        out += ["", f"Too few markets yet to rank: {', '.join(thin)}"]
    out += ["", "Ranked by edge = average EV of backing every outcome vs Pinnacle's fair odds. margin = overround",
            "(lower is tighter); >=fair = outcomes priced at/above fair; best = highest price of all AU books;",
            "covers = share of games the book priced. Prices only - not limits or service.",
            "Filter: /bookquality nba"]
    return "\n".join(out)
