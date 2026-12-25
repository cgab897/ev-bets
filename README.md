# ev-bets

Daily +EV sports betting scan with nightly grading.

- `ev_scan.py`: morning scan (7:46 AM ET). Prices bets against Pinnacle, emails the +EV list and a PrizePicks 2-pick, and saves the picks to `picks/DATE.json`.
- `clv.py`: closing line check (6:47 PM ET). Re-prices picks on games about to start and saves `clv/DATE.json`.
- `grade.py`: nightly grader (3:31 AM ET). Grades finished games from ESPN box scores, saves `results/DATE.json`, and emails the running record.

Odds come from The Odds API (free plan, about 15 credits a day). API keys and the recipient address are not in this repo: the keys are injected by the cloud environment's network proxy, and the address comes from an environment variable.
