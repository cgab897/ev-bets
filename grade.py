#!/usr/bin/env python3
"""Nightly grader. Grades every saved pick whose game is over, using ESPN's free
scores and box scores, saves results/DATE.json, and emails the running record.
Uses no Odds API credits. The Resend key is injected by the network proxy."""
import glob, json, os, re, unicodedata, urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UA = {"User-Agent": "Mozilla/5.0"}
ET = ZoneInfo("America/New_York")
TO_EMAIL = os.environ.get("EV_TO_EMAIL")
PATH = {"NBA": "basketball/nba", "NFL": "football/nfl", "NHL": "hockey/nhl",
        "NCAAB": "basketball/mens-college-basketball", "NCAAF": "football/college-football"}
EXTRA = {"NCAAB": "&groups=50&limit=500", "NCAAF": "&groups=80&limit=300"}
STAT = {"player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
        "player_pass_yds": "pass yds", "player_rush_yds": "rush yds",
        "player_reception_yds": "rec yds", "player_shots_on_goal": "shots on goal"}
PICKEM = {"prizepicks", "pick6", "underdog"}
EXCHANGES = {"novig", "prophetx", "kalshi"}
STOP = {"st", "state", "university", "the", "of"}
_cache = {}


def get(url):
    if url not in _cache:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            _cache[url] = json.load(r)
    return _cache[url]


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z ]", "", s.replace("-", " "))
    return " ".join(w for w in s.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def toks(s):
    return set(norm(s).split()) - STOP


def find_game(sport, game, start):
    """ESPN event whose two teams best match the Odds API game name."""
    away, home = game.split(" vs ")
    day = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(ET).date()
    best = None
    for d in (day, day + timedelta(days=1)):
        sb = get(f"https://site.api.espn.com/apis/site/v2/sports/{PATH[sport]}/scoreboard"
                 f"?dates={d:%Y%m%d}{EXTRA.get(sport, '')}")
        for e in sb.get("events", []):
            names = [" ".join([c["team"].get("displayName", ""), c["team"].get("shortDisplayName", ""),
                               c["team"].get("location", "")]) for c in e["competitions"][0]["competitors"]]
            fits = [max(len(toks(x) & toks(n)) / max(1, len(toks(x))) for n in names) for x in (away, home)]
            if min(fits) >= 0.5 and (best is None or sum(fits) > best[0]):
                best = (sum(fits), e)
    return best[1] if best else None


def actual(p, e, sport):
    """The number the bet settles on, 'pending' if the game isn't over, None if void."""
    if not e["competitions"][0]["status"]["type"]["completed"]:
        return "pending"
    if p["market"] == "totals":
        return sum(float(c["score"]) for c in e["competitions"][0]["competitors"])
    s = get(f"https://site.api.espn.com/apis/site/v2/sports/{PATH[sport]}/summary?event={e['id']}")
    target = norm(p["player"])
    vals = {}
    for team in s.get("boxscore", {}).get("players", []):
        for grp in team["statistics"]:
            for a in grp.get("athletes", []):
                n = norm(a["athlete"]["displayName"])
                if not n or not (n == target or (n.split()[-1] == target.split()[-1] and n[0] == target[0])):
                    continue
                st = dict(zip(grp.get("labels", []), a.get("stats", [])))
                if not st:
                    continue
                try:
                    if sport == "NBA":
                        if st.get("MIN") in (None, "", "0", "--"):
                            continue
                        vals.update(points=float(st["PTS"]), rebounds=float(st["REB"]),
                                    assists=float(st["AST"]))
                    elif sport == "NHL":    # ESPN's "S" column is shots on goal; its "SOG" column reads 0
                        vals.update(points=float(st["G"]) + float(st["A"]), **{"shots on goal": float(st["S"])})
                    elif sport == "NFL":
                        vals["played"] = True
                        key = {"passing": "pass yds", "rushing": "rush yds", "receiving": "rec yds"}.get(grp.get("name"))
                        if key:
                            vals[key] = float(st["YDS"])
                except (KeyError, ValueError):
                    pass
    stat = STAT[p["market"]]
    if stat in vals:
        return vals[stat]
    return 0.0 if vals.get("played") else None


def grade(p):
    sport = p["sport"]
    if sport not in PATH or (p["market"] != "totals" and p["market"] not in STAT):
        return "ungraded", None             # tennis, moneylines and spreads: no free box score here
    e = find_game(sport, p["game"], p["start"])
    if not e:
        return "pending", None
    v = actual(p, e, sport)
    if v == "pending":
        return "pending", None
    if v is None:
        return "void", None
    if v == p["point"]:
        return "push", v
    return ("win" if (v > p["point"]) == (p["side"] == "Over") else "loss"), v


def units(r):
    if r["book_key"] in PICKEM or r["res"] not in ("win", "loss"):
        return 0.0
    return r["price"] - 1 if r["res"] == "win" else -1.0


def line(label, rows):
    w = sum(r["res"] == "win" for r in rows)
    l = sum(r["res"] == "loss" for r in rows)
    if not w + l:
        return None
    u = sum(units(r) for r in rows)
    priced = sum(r["res"] in ("win", "loss") and r["book_key"] not in PICKEM for r in rows)
    roi = f", ROI {u / priced:+.0%}" if priced else ""
    return f"  {label}: {w}-{l} ({w / (w + l):.0%}), {u:+.1f} units{roi}"


def main():
    now = datetime.now(timezone.utc)
    if not glob.glob("picks/*.json"):
        print("No saved picks yet; nothing to grade and no email sent.")
        return
    os.makedirs("results", exist_ok=True)
    newly = []
    for path in sorted(glob.glob("picks/*.json")):
        day = os.path.basename(path)[:-5]
        saved = json.load(open(path))
        out = f"results/{day}.json"
        prev = json.load(open(out)) if os.path.exists(out) else {"picks": [], "pair": []}
        done = {r["bet"] + r["game"]: r for r in prev["picks"] if r["res"] != "pending"}
        rows = []
        for p in saved["picks"]:
            key = p["bet"] + p["game"]
            if key in done:
                rows.append(done[key])
                continue
            res, val = grade(p)
            r = dict(day=day, bet=p["bet"], game=p["game"], sport=p["sport"], book=p["book"],
                     book_key=p["book_key"], price=p["price"], ev=p["ev"], market=p["market"],
                     res=res, actual=val)
            rows.append(r)
            if res not in ("pending", "ungraded"):
                newly.append(r)
        pair = []
        for leg in saved.get("pair", []):
            res, val = grade(leg)
            pair.append(dict(bet=leg["bet"], res=res, actual=val))
        json.dump({"picks": rows, "pair": pair}, open(out, "w"), indent=1)

    allr, pairs = [], []
    for path in sorted(glob.glob("results/*.json")):
        d = json.load(open(path))
        allr += [r for r in d["picks"] if r["res"] in ("win", "loss", "push")]
        if d["pair"] and all(l["res"] in ("win", "loss", "push", "void") for l in d["pair"]):
            pairs.append(all(l["res"] == "win" for l in d["pair"]))
    clv = []
    for path in glob.glob("clv/*.json"):
        clv += [c for c in json.load(open(path)) if c.get("status") == "ok"]

    yday = f"{(now.astimezone(ET) - timedelta(days=1)):%b %d}"
    head = line("New results", newly) or "  No new results."
    body = [f"EV BETS RESULTS (graded {now.astimezone(ET):%a %b %d, %-I:%M %p} ET)", "",
            "Since the last report:", head, ""]
    for r in newly:
        a = "" if r["actual"] is None else f" (actual {r['actual']:g})"
        body.append(f"  {r['res'].upper():5} {r['bet']} on {r['book']}{a}")
    body += ["", "Running record since the Dec 26 changes:"]
    groups = [("All picks", allr),
              ("+2-4% EV", [r for r in allr if r["ev"] < 0.04]),
              ("+4-6% EV", [r for r in allr if 0.04 <= r["ev"] < 0.06]),
              ("+6% EV and up", [r for r in allr if r["ev"] >= 0.06]),
              ("Player props", [r for r in allr if r["market"] != "totals"]),
              ("Game totals", [r for r in allr if r["market"] == "totals"]),
              ("DraftKings", [r for r in allr if r["book_key"] == "draftkings"]),
              ("Exchanges", [r for r in allr if r["book_key"] in EXCHANGES]),
              ("Pick'em legs (no units)", [r for r in allr if r["book_key"] in PICKEM])]
    by_sport = defaultdict(list)
    for r in allr:
        by_sport[r["sport"]].append(r)
    groups += sorted(by_sport.items())
    body += [l for l in (line(n, rs) for n, rs in groups) if l]
    if pairs:
        body.append(f"  PrizePicks 2-pick entries: {sum(pairs)} of {len(pairs)} hit "
                    f"({sum(pairs) * 3 - len(pairs):+.0f} units at 3x)")
    if clv:
        beat = sum(c["clv"] > 0 for c in clv)
        avg = sum(c["clv"] for c in clv) / len(clv)
        body += ["", f"Closing line value ({len(clv)} picks checked before game time):",
                 f"  Beat the closing line on {beat} of {len(clv)} ({beat / len(clv):.0%}), average {avg:+.1%}.",
                 "  Beating the close more than half the time is the best early sign of a real edge."]
    body += ["", "Before the Dec 26 changes (Dec 21-24): 68-91, -19.1 units.",
             "Units assume 1 unit per bet at the listed price. Voids (player didn't play) are left out.",
             "Tennis, moneylines and spreads aren't graded yet."]
    text = "\n".join(body)
    print(text)

    w = sum(r["res"] == "win" for r in newly)
    l = sum(r["res"] == "loss" for r in newly)
    u = sum(units(r) for r in newly)
    W = sum(r["res"] == "win" for r in allr)
    L = sum(r["res"] == "loss" for r in allr)
    U = sum(units(r) for r in allr)
    subject = f"EV results {yday}: {w}-{l}, {u:+.1f}u (running {W}-{L}, {U:+.1f}u)"
    if not TO_EMAIL:
        raise SystemExit("EV_TO_EMAIL is not set; no email sent.")
    payload = json.dumps({"from": "EV Scanner <onboarding@resend.dev>", "to": [TO_EMAIL],
                          "subject": subject, "text": text}).encode()
    req = urllib.request.Request("https://api.resend.com/emails", data=payload, method="POST",
                                 headers={"User-Agent": "ev-scan/1.0", "Authorization": "Bearer proxy-injects",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("email sent:", r.status)


if __name__ == "__main__":
    main()
