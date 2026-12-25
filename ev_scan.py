#!/usr/bin/env python3
"""Daily +EV scan.
Tennis: one tournament (match winner, game handicap, total games), plus set bets on one match.
US sports: game totals, plus player props on as many random NBA/NFL/NHL games as the budget allows.
Only apps usable in NH are listed (DraftKings, pick'em apps, exchanges). Fair odds: Pinnacle de-vigged; markets Pinnacle doesn't price are skipped.
Spends at most DAILY_BUDGET credits so a month stays under the free 500.
Keys are injected by the network proxy, so the placeholders below are never real."""
import json, os, random, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UA = {"User-Agent": "ev-scan/1.0"}
ODDS = "https://api.the-odds-api.com/v4"
TOTALS_SPORTS = ["americanfootball_nfl", "basketball_nba", "icehockey_nhl",
                 "basketball_ncaab", "americanfootball_ncaaf", "baseball_mlb"]
# 10 books max: an 11th doubles the credit cost of every request.
BOOKS = ["pinnacle", "fanduel", "betmgm",                        # pricing only
         "draftkings", "prizepicks", "pick6", "underdog",        # bettable in NH
         "novig", "prophetx", "kalshi"]
BOOK_NAMES = {"draftkings": "DraftKings", "fanduel": "FanDuel", "betmgm": "BetMGM",
              "prizepicks": "PrizePicks", "pick6": "DK Pick6", "underdog": "Underdog",
              "novig": "Novig", "prophetx": "ProphetX", "kalshi": "Kalshi"}
TENNIS_MAIN = ["h2h", "spreads", "totals"]
TENNIS_SETS = ["alternate_set_totals", "alternate_set_spreads"]
PROPS = {"basketball_nba": ["player_points", "player_rebounds", "player_assists"],
         "americanfootball_nfl": ["player_pass_yds", "player_rush_yds", "player_reception_yds"],
         "icehockey_nhl": ["player_points", "player_shots_on_goal"]}
LABELS = {"h2h": "to win", "spreads": "games", "totals": "total",
          "alternate_set_totals": "total sets", "alternate_set_spreads": "sets",
          "player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
          "player_pass_yds": "pass yds", "player_rush_yds": "rush yds",
          "player_reception_yds": "rec yds", "player_shots_on_goal": "shots on goal"}
TO_EMAIL = os.environ.get("EV_TO_EMAIL")
PICKEM = {"prizepicks", "pick6", "underdog"}     # flat-payout apps: judged by hit rate, not price
EXCHANGES = {"novig", "prophetx", "kalshi"}       # real prices, but thin markets can show stale quotes
BET_BOOKS = {"draftkings"} | PICKEM | EXCHANGES  # what you can use in NH; the rest only set the price
PRICING = {"pinnacle", "draftkings", "fanduel", "betmgm"}   # books trusted to set the fair price
PICKEM_BREAKEVEN = 0.5425   # per-leg hit rate a 6-pick Flex needs to break even
MAX_EXCHANGE_EDGE = 0.08    # bigger exchange "edges" are almost always stale quotes
MIN_EV = 0.02           # under +2% is mostly noise
PP_POWER2_PAYOUT = 3.0  # PrizePicks 2-pick Power Play payout (check the app; it can change)
PP_MIN_LEG = 0.55       # legs below this are close to coin flips
PARLAY_LEGS = []        # every PrizePicks leg with a Pinnacle price, for the 2-pick
PAIR = []               # the 2-pick chosen today, saved for grading
HOURS_AHEAD = 30
DAILY_BUDGET = 13       # credits per run; the evening closing-line check gets 2 more (15 x 31 = 465)
MAX_TENNIS_EVENTS = 1   # tournaments to price fully (3 credits each)
SET_MATCHES = 1         # tennis matches to price set markets on (2 credits each)
TOTALS_FIRST = ["americanfootball_nfl", "basketball_nba"]   # priced before props
SAVE_FOR_TOTALS = 2     # credits props leave for the remaining game totals
RESERVE = 20            # never let the monthly balance drop below this


class Budget:
    def __init__(self, daily):
        self.left, self.monthly = daily, None

    def can(self, cost):
        if self.monthly is not None and self.monthly - cost < RESERVE:
            return False
        return cost <= self.left

    def spend(self, cost, remaining):
        self.left -= cost
        if remaining is not None:
            self.monthly = int(float(remaining))


def get(url):
    req = urllib.request.Request(url, headers={"x-api-key": "proxy-injects", **UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r), r.headers.get("x-requests-remaining")


def devig(a, b):
    pa, pb = 1 / a, 1 / b
    return pa / (pa + pb)


def american(dec):
    return f"+{round((dec - 1) * 100)}" if dec >= 2 else f"{round(-100 / (dec - 1))}"


def bet_label(market, player, name, point):
    label = LABELS[market]
    if market == "h2h":
        return f"{name} to win"
    if "spreads" in market:
        return f"{name} {label}"
    if player:
        return f"{player} {name.upper()} {point} {label}"
    return f"{name.upper()} {point} {label}"


def scan_event(ev, sport_title):
    # A two-way market is keyed by (market, player, line). Spread sides carry
    # opposite signs, so they share abs(line) and keep the sign in the side name.
    groups = {}
    for bk in ev.get("bookmakers", []):
        for m in bk["markets"]:
            if m["key"] not in LABELS:
                continue
            for o in m["outcomes"]:
                pt = o.get("point")
                spread = "spreads" in m["key"] and pt is not None
                side = f"{o['name']} {pt:+g}" if spread else o["name"]
                key = (m["key"], o.get("description"), abs(pt) if spread else pt)
                groups.setdefault(key, {}).setdefault(bk["key"], {})[side] = o["price"]
    picks = []
    for (market, player, point), books in groups.items():
        names = sorted({n for p in books.values() for n in p})
        if len(names) != 2:
            continue
        full = {b: p for b, p in books.items()
                if b in PRICING and all(n in p for n in names)}
        if "pinnacle" not in full:
            continue        # no sharp price: skip rather than trust the softer books
        pa, src = devig(full["pinnacle"][names[0]], full["pinnacle"][names[1]]), "Pinnacle"
        for name, prob in ((names[0], pa), (names[1], 1 - pa)):
            for b in ("prizepicks",):
                price = books.get(b, {}).get(name)
                if price is None:
                    continue
                bet = bet_label(market, player, name, point)
                PARLAY_LEGS.append(dict(book=b, game=f"{ev['away_team']} vs {ev['home_team']}",
                                        sport=sport_title, who=player or bet, prob=prob,
                                        price=price, bet=bet, side=name, event_id=ev["id"],
                                        market=market, player=player, point=point,
                                        start=ev["commence_time"]))
        for name, prob in ((names[0], pa), (names[1], 1 - pa)):
            for b, p in books.items():
                if b not in BET_BOOKS or name not in p:
                    continue
                edge = prob / PICKEM_BREAKEVEN - 1 if b in PICKEM else prob * p[name] - 1
                if edge <= MIN_EV or (b in EXCHANGES and edge > MAX_EXCHANGE_EDGE):
                    continue
                bet = bet_label(market, player, name, point)
                picks.append(dict(game=f"{ev['away_team']} vs {ev['home_team']}",
                                  event_id=ev["id"], market=market, player=player,
                                  side=name, point=point, price=p[name], book_key=b,
                                  sport=sport_title, start=ev["commence_time"], bet=bet,
                                  book=BOOK_NAMES.get(b, b),
                                  odds=f"({prob:.0%} to hit)" if b in PICKEM else american(p[name]),
                                  ev=edge, fair=prob, src=src))
    return picks


def build_pair(legs):
    """Best 2-pick PrizePicks entry: both legs at PP_MIN_LEG or better. Two legs
    from the same game on the same side (both OVER or both UNDER) move together,
    so that pair gets first choice."""
    legs = [l for l in legs if l["prob"] >= PP_MIN_LEG]
    best = None
    for i, a in enumerate(legs):
        for b in legs[i + 1:]:
            if a["who"] == b["who"]:
                continue
            corr = a["game"] == b["game"] and a["side"] == b["side"]
            score = (corr, a["prob"] * b["prob"])
            if best is None or score > best[0]:
                best = (score, [a, b], corr)
    return best


def pair_lines():
    best = build_pair(PARLAY_LEGS)
    if not best:
        return [f"PRIZEPICKS 2-PICK: no two legs at {PP_MIN_LEG:.0%}+ today. Skip it.", ""]
    _, legs, corr = best
    PAIR[:] = legs
    hit = legs[0]["prob"] * legs[1]["prob"]
    out = ["PRIZEPICKS 2-PICK POWER PLAY"]
    for i, l in enumerate(legs, 1):
        out.append(f"  {i}. {l['bet']} ({l['prob']:.0%} to hit) | {l['sport']}: {l['game']}")
    note = " The legs are linked (same game, same side), so the real chance is a bit higher." if corr else ""
    out.append(f"  Chance both hit: {hit:.0%}.{note}")
    out.append(f"  At {PP_POWER2_PAYOUT:g}x: EV {hit * PP_POWER2_PAYOUT - 1:+.1%} "
               f"(break-even is 57.7% per leg).")
    out.append("")
    return out


def main():
    now = datetime.now(timezone.utc)
    start = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff = (now + timedelta(hours=HOURS_AHEAD)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window = f"commenceTimeFrom={start}&commenceTimeTo={cutoff}"
    books = ",".join(BOOKS)
    budget = Budget(DAILY_BUDGET)
    picks, skipped = [], []

    sports, _ = get(f"{ODDS}/sports")                           # free
    active = {s["key"]: s["title"] for s in sports if s.get("active")}

    def events_for(sport):                                      # free
        evs, _ = get(f"{ODDS}/sports/{sport}/events?{window}")
        return [e for e in evs if e["commence_time"] > start]

    def pull_sport(sport, markets):
        cost = len(markets)
        if not budget.can(cost):
            skipped.append(f"{active[sport]} ({', '.join(markets)})")
            return []
        evs, rem = get(f"{ODDS}/sports/{sport}/odds?markets={','.join(markets)}"
                       f"&oddsFormat=decimal&bookmakers={books}&{window}")
        budget.spend(cost, rem)
        evs = [e for e in evs if e["commence_time"] > start]
        for e in evs:
            picks.extend(scan_event(e, active[sport]))
        return evs

    def pull_event(sport, ev, markets):
        cost = len(markets)
        if not budget.can(cost):
            skipped.append(f"{ev['away_team']} vs {ev['home_team']} ({', '.join(markets)})")
            return
        e, rem = get(f"{ODDS}/sports/{sport}/events/{ev['id']}/odds?markets={','.join(markets)}"
                     f"&oddsFormat=decimal&bookmakers={books}")
        budget.spend(cost, rem)
        picks.extend(scan_event(e, active[sport]))

    # 1. Tennis: the tournaments with the most matches in the window, all main markets.
    tennis = [(k, events_for(k)) for k in active if k.startswith("tennis_")]
    tennis = sorted([t for t in tennis if t[1]], key=lambda t: -len(t[1]))
    priced = []
    for sport, evs in tennis[:MAX_TENNIS_EVENTS]:
        if pull_sport(sport, TENNIS_MAIN):
            priced += [(sport, e) for e in evs]
    for sport, _ in tennis[MAX_TENNIS_EVENTS:]:
        skipped.append(active[sport])

    # 2. Tennis set markets on a random match.
    for sport, ev in random.sample(priced, min(SET_MATCHES, len(priced))):
        pull_event(sport, ev, TENNIS_SETS)

    # 3. NFL and NBA game totals (1 credit each covers every game).
    for sport in TOTALS_FIRST:
        if sport in active and events_for(sport):
            pull_sport(sport, ["totals"])

    # 4. Player props on random games, rotating NBA, NFL, NHL, until the budget runs low.
    queues = {}
    for sport in PROPS:
        if sport in active:
            evs = events_for(sport)
            random.shuffle(evs)
            if evs:
                queues[sport] = evs
    prop_games = 0
    while queues:
        progressed = False
        for sport in list(queues):
            cost = len(PROPS[sport])
            if not queues[sport] or budget.left - cost < SAVE_FOR_TOTALS:
                queues.pop(sport)
                continue
            pull_event(sport, queues[sport].pop(), PROPS[sport])
            prop_games += 1
            progressed = True
        if not progressed:
            break

    # 5. Remaining game totals with what is left.
    for sport in TOTALS_SPORTS:
        if sport not in TOTALS_FIRST and sport in active and events_for(sport):
            pull_sport(sport, ["totals"])

    # One line per bet: the app with the best EV, plus any other app where it is also +EV.
    by_bet = {}
    for p in picks:
        by_bet.setdefault((p["game"], p["bet"]), []).append(p)
    top = []
    for same in by_bet.values():
        same.sort(key=lambda p: -p["ev"])
        if all(p["book_key"] in EXCHANGES for p in same) and len({p["book_key"] for p in same}) < 2:
            continue    # one exchange alone is often a stale or thin quote
        best = dict(same[0])
        others = [p["book"] for p in same[1:] if p["book"] != best["book"]]
        if others:
            best["book"] += f" (also {', '.join(others)})"
        top.append(best)
    top.sort(key=lambda p: -p["ev"])

    et = ZoneInfo("America/New_York")
    lines = pair_lines()
    lines += [f"+EV bets for {now.astimezone(et):%a %b %d}, highest EV first ({len(top)} found)", ""]
    if not top:
        lines.append("No positive-EV bets right now.")
    for i, p in enumerate(top, 1):
        t = datetime.fromisoformat(p["start"].replace("Z", "+00:00")).astimezone(et)
        lines += [f"{i}. +{p['ev']:.1%} EV | {p['bet']} {p['odds']} on {p['book']}",
                  f"   {p['sport']}: {p['game']}, {t:%a %-I:%M %p} ET (fair {p['fair']:.1%} via {p['src']})",
                  ""]
    used = DAILY_BUDGET - budget.left
    lines.append(f"Player props checked on {prop_games} games. Credits used today: {used} of "
                 f"{DAILY_BUDGET}. Left this month: {budget.monthly}")
    if skipped:
        lines.append("Skipped to stay in budget: " + "; ".join(skipped))
    lines += ["EV is an estimate vs. the sharp market, not a guarantee.",
              "Pick'em apps (PrizePicks, Pick6, Underdog): EV is per leg vs. a 6-pick Flex "
              "(54.3% break-even); a 2-pick Power Play needs 57.7%. Pick6 payouts vary by contest.",
              "Exchanges (Novig, ProphetX, Kalshi): check the price is still there before you bet.",
              "Only bets at +2% EV or more, priced against Pinnacle. Exchange-only bets must show on 2+ exchanges."]
    body = "\n".join(lines)
    print(body)
    os.makedirs("picks", exist_ok=True)                                 # for grading later
    with open(f"picks/{now.astimezone(et):%Y-%m-%d}.json", "w") as f:
        json.dump({"made_at": now.isoformat(), "picks": top, "pair": PAIR}, f, indent=1)

    if not TO_EMAIL:
        raise SystemExit("EV_TO_EMAIL is not set; no email sent.")
    payload = json.dumps({"from": "EV Scanner <onboarding@resend.dev>", "to": [TO_EMAIL],
                          "subject": f"+EV bets {now.astimezone(et):%b %d} ({len(top)})",
                          "text": body}).encode()
    req = urllib.request.Request("https://api.resend.com/emails", data=payload, method="POST",
                                 headers={**UA, "Authorization": "Bearer proxy-injects",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("email sent:", r.status)


if __name__ == "__main__":
    main()
