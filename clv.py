#!/usr/bin/env python3
"""Closing line value check, run shortly before the evening games.
Re-prices today's picks on games starting in the next 75 minutes against
Pinnacle's current (near-closing) line and saves the result to clv/DATE.json.
CLV = bet price x closing fair chance - 1. Positive means the bet beat the close.
Spends at most CLV_BUDGET credits. The key is injected by the network proxy."""
import json, os, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ODDS = "https://api.the-odds-api.com/v4"
UA = {"User-Agent": "ev-scan/1.0"}
CLV_BUDGET = 2
RESERVE = 20
WINDOW_MIN = 75
SPORT_KEYS = {"NBA": "basketball_nba", "NFL": "americanfootball_nfl", "NHL": "icehockey_nhl",
              "NCAAB": "basketball_ncaab", "NCAAF": "americanfootball_ncaaf", "MLB": "baseball_mlb"}
PICKEM = {"prizepicks", "pick6", "underdog"}


def get(url):
    req = urllib.request.Request(url, headers={"x-api-key": "proxy-injects", **UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r), r.headers.get("x-requests-remaining")


def devig(a, b):
    return (1 / a) / (1 / a + 1 / b)


def main():
    et = ZoneInfo("America/New_York")
    now = datetime.now(timezone.utc)
    day = f"{now.astimezone(et):%Y-%m-%d}"
    path = f"picks/{day}.json"
    if not os.path.exists(path):
        print("No picks file for today.")
        return
    picks = json.load(open(path))["picks"]
    lo, hi = now + timedelta(minutes=5), now + timedelta(minutes=WINDOW_MIN)
    soon = [p for p in picks if p.get("event_id") and p["sport"] in SPORT_KEYS
            and lo <= datetime.fromisoformat(p["start"].replace("Z", "+00:00")) <= hi]
    out_path = f"clv/{day}.json"
    done = json.load(open(out_path)) if os.path.exists(out_path) else []
    done_keys = {(d["event_id"], d["bet"]) for d in done}
    soon = [p for p in soon if (p["event_id"], p["bet"]) not in done_keys]
    if not soon:
        print("No picks start in the next window.")
        return
    left, results = CLV_BUDGET, []
    for event_id, _ in Counter(p["event_id"] for p in soon).most_common():
        ev_picks = [p for p in soon if p["event_id"] == event_id]
        markets = [m for m, _ in Counter(p["market"] for p in ev_picks).most_common()][:left]
        if not markets:
            break
        data, rem = get(f"{ODDS}/sports/{SPORT_KEYS[ev_picks[0]['sport']]}/events/{event_id}/odds"
                        f"?markets={','.join(markets)}&oddsFormat=decimal&bookmakers=pinnacle")
        left -= len(markets)
        if rem is not None and int(float(rem)) < RESERVE:
            left = 0
        pin = {}
        for bk in data.get("bookmakers", []):
            for m in bk["markets"]:
                for o in m["outcomes"]:
                    pin.setdefault((m["key"], o.get("description"), o.get("point")), {})[o["name"]] = o["price"]
        for p in ev_picks:
            if p["market"] not in markets:
                continue
            row = pin.get((p["market"], p.get("player"), p["point"]))
            rec = dict(event_id=event_id, bet=p["bet"], book_key=p["book_key"], sport=p["sport"],
                       open_fair=p["fair"], price=p["price"])
            if not row or len(row) != 2 or p["side"] not in row:
                rec.update(status="line moved")          # Pinnacle no longer offers that number
            else:
                other = next(n for n in row if n != p["side"])
                close = devig(row[p["side"]], row[other])
                rec.update(status="ok", close_fair=close,
                           clv=(close - p["fair"]) if p["book_key"] in PICKEM else p["price"] * close - 1)
            results.append(rec)
        if left <= 0:
            break
    os.makedirs("clv", exist_ok=True)
    json.dump(done + results, open(out_path, "w"), indent=1)
    for r in results:
        print(r["bet"], r["status"], f"{r['clv']:+.1%}" if r.get("clv") is not None else "")
    print(f"Credits used: {CLV_BUDGET - max(left, 0)}")


if __name__ == "__main__":
    main()
