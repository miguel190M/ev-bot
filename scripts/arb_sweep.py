"""Sweep the last saved scan (data/quotes.json) for 2-way head-to-head arbs across the bettable books.
Usage: git pull && python scripts/arb_sweep.py [min_profit_pct, default -1 = show near misses too]
Snapshots are from the last full scan, so check live prices before betting. h2h only, 2-way only."""
import json, sys
from datetime import datetime, timezone
sys.path.insert(0, ".")
from src import config

min_pct = float(sys.argv[1]) if len(sys.argv) > 1 else -1.0
quotes = json.load(open("data/quotes.json"))
now = datetime.now(timezone.utc)
rows = []
for sport, blob in quotes.items():
    age = (now - datetime.fromisoformat(blob["ts"])).total_seconds() / 60
    for e in blob["events"]:
        start = datetime.fromisoformat(e["start"].replace("Z", "+00:00"))
        if start < now:
            continue
        best = {}
        for book, prices in e["books"].items():
            key = "nextbet" if book == "playup" else book
            if key not in config.BETTABLE_BOOKS:
                continue
            comm = config.get_commission_rate(key, sport)
            for out, p in prices.items():
                if p and p > 1.01:                    # 1.00 / 100 artefacts
                    eff = 1 + (p - 1) * (1 - comm)
                    if out not in best or eff > best[out][0]:
                        best[out] = (eff, key, p)
        if len(best) != 2 or len({v[1] for v in best.values()}) < 2:
            continue
        inv = sum(1 / v[0] for v in best.values())
        rows.append(((1 / inv - 1) * 100, sport, e, best, age))
for pct, sport, e, best, age in sorted(rows, key=lambda r: -r[0]):
    if pct < min_pct:
        break
    legs = "  vs  ".join(f"{o} {v[2]} @ {v[1]}" for o, v in best.items())
    print(f"{pct:+.2f}%  {sport}  {e['away']} @ {e['home']}  start {e['start']}  (scan {age:.0f} min old)\n         {legs}")
print(f"\n{len(rows)} two-way events checked; quotes saved {quotes[next(iter(quotes))]['ts']}")
