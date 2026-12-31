# OptionsInco.me — options income screener

Screens the option chains of a handpicked list of stocks for five income strategies (covered call, cash-secured put, bull put spread,
bear call spread, iron condor). Each stock × strategy gets a green / yellow / red light; clicking a light shows
scored trade cards (0–100) grouped by expiration.

Rules and scoring: [docs/strategy-rules.md](docs/strategy-rules.md). Every threshold is in
[backend/app/config.py](backend/app/config.py).

## How it runs

The site is static (GitHub Pages). A scheduled GitHub Actions job ([update-data.yml](.github/workflows/update-data.yml))
pulls option chains from Yahoo Finance, scores them, commits the results to `frontend/data/` and redeploys.

- **When:** NYSE trading days only, at 9:35 ET (open + 5 min) and then every 2 hours while the market is open:
  9:35, 11:35, 13:35, 15:35 ET. On 1 pm early-close days: 9:35 and 11:35. Holidays are skipped.
- **How:** [ticker.yml](.github/workflows/ticker.yml) starts each update on time. GitHub's cron is too unreliable for
  this, so the ticker queues its own next run, held by the wait timer of a `wait-N` environment (no runner used while
  waiting). An hourly cron restarts it if it ever stops. [backend/build_site.py](backend/build_site.py) checks the
  NYSE calendar (holidays, early closes, daylight saving) and only works when an update is due and not yet done.
  A failed or partial run (< 80% of tickers) is retried 15 minutes later. Tickers that fail keep their previous data.
- **IV history:** each update records ATM IV in `state/iv_history.csv` (committed), so the IV Score becomes a
  true percentile after 60 days of history. `state/metadata.json` caches earnings/dividend dates (~daily).
- **Manual update:** Actions → "Update data and deploy" → Run workflow (tick "force" to update outside the schedule).

## Add or remove a stock

Edit the list in [backend/app/universe.py](backend/app/universe.py). The next update picks it up.

## Run locally

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
./.venv/bin/python backend/build_site.py --check                    # what would the scheduler do now?
./.venv/bin/python backend/build_site.py --force --symbols KO,AAPL  # update a few tickers now
./.venv/bin/python backend/build_site.py --rescore                  # re-score the local raw cache, no network
python3 -m http.server 8430 --directory frontend                    # open http://localhost:8430
```

## Layout

| Path | What |
|---|---|
| `backend/build_site.py` | Schedule check, update run, JSON output, state persistence |
| `backend/app/fetcher.py` | Yahoo Finance access (the only provider-specific file) |
| `backend/app/pricing.py` | Black-Scholes: IV solver, delta, probabilities |
| `backend/app/technicals.py` | SMA/RSI/range/realized vol, IV Score, chart fit per strategy |
| `backend/app/strategies.py` | Candidate trades + 0–100 scoring, caps, flags |
| `backend/app/engine.py` | Fetch → cache → score pipeline |
| `backend/app/store.py` | SQLite working store (rebuilt from `state/` on each run) |
| `frontend/` | Vanilla HTML/CSS/JS (no build step); `frontend/data/` is generated |
| `state/` | IV history and metadata cache carried between runs |

*Educational screening tool. Not investment advice.*
