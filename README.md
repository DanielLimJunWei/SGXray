# SGXray

**See inside your portfolio.** A portfolio tracker and learning site for anyone investing in Singapore: SGX stocks,
REITs and ETFs, measured against the STI, with every number explained in plain English. Use it alongside your
broker's app: add your trades, and SGXray shows what you've put in, what you've made, and whether you're beating
the market.

![The home page](docs/images/home.jpg)

## What it does

- **The X-ray:** your portfolio's value split into the money you put in, price gains and dividends, with the same
  money in the STI ETF as a dashed line. Press Scan to watch it split, point at any month for its numbers, or
  compare up to three months.
- **Returns done properly:** money-weighted (XIRR) and time-weighted, shown yearly only once there's a year of
  history, and always next to the STI.
- **Explained everywhere:** every figure has "What does this mean?", "Watch out" and "Going well" notes, and
  terms you can tap for a plain-English meaning.
- **Add trades your way:** type them in, upload a broker's trade confirmation email (SGXray fills in the form for
  you to check), add "a stock I already own", or set up a monthly savings plan. Splits, bonus issues and
  dividends are handled.
- **REIT health:** each REIT's gearing and interest cover from its latest results, against MAS's limits, with the
  date and source.
- **Goals and a monthly check-in:** how far along you are, and what changed this month.
- **Learn first:** 9 short lessons taught with the demo portfolio's real numbers, an "Am I ready to start?"
  check, a "what if you'd invested every month?" calculator, and a practice portfolio with pretend money at real
  prices and real broker fees.
- **Market today:** Singapore business headlines from publishers who have agreed, matched to SGX companies.
- **Yours to keep or delete:** download your data or delete your account at any time.

![The demo portfolio](docs/images/portfolio.jpg)

![The X-ray chart, scanned](docs/images/xray.jpg)

## Run it on your computer

```
python -m pip install -r requirements.txt
python src/importer.py data/demo_trades.csv    # the demo portfolio
python src/market.py                           # prices and dividends
python -m flask --app app run --debug
```

Then open http://127.0.0.1:5000. New closing prices arrive by themselves after about 5:45pm Singapore time.

Tests: `python -m pip install -r requirements-dev.txt`, then `python -m pytest`.

**PostgreSQL** (the live site): set `DATABASE_URL=postgresql://...` and SGXray uses it instead of the SQLite file.
Copy an existing database across once with `python src/move_to_postgres.py data/sgxray.db` (the demo and shared
data; add `--accounts` for every account). To run the tests on PostgreSQL too, set
`SGXRAY_TEST_PG=postgresql://...` (each test gets its own schema there).

**Docker** (how the live site runs): `docker compose up --build` starts SGXray behind gunicorn with its own
PostgreSQL, at http://127.0.0.1:8000. Put `SGXRAY_SECRET_KEY=...` in `.env` first (see `docker-compose.yml`).

**Prices** come from Yahoo Finance on your own computer. The live site uses a licensed provider, chosen with
`SGXRAY_PRICE_SOURCE` (`twelvedata` or `marketstack`) and its key in `SGXRAY_PRICE_API_KEY`;
`python src/check_prices.py twelvedata` compares a provider with SGXray's saved prices before you pay for it.

**Hosting:** Render, from `render.yaml`. Settings and the launch steps are in [docs/launch.md](docs/launch.md).

## How it's built

Python, Flask, SQLite (PostgreSQL when hosted) and pandas, with plain HTML, CSS and JavaScript (no build step).

| Folder | What's in it |
|---|---|
| `app.py` | The web app: pages, log-in and security headers |
| `src/` | The calculations (portfolio, performance, history, income, risk), data downloads, the trade email reader and the database |
| `templates/`, `static/` | The pages, styles and scripts |
| `tests/` | Over 750 tests, run on both SQLite and PostgreSQL, including attack tests and calculations checked against outside references |
| `docs/` | [Design and calculation notes](docs/notes.md), the [security audit record](docs/security-audits.md) and the [launch checklist](docs/launch.md) |

Security: see [SECURITY.md](SECURITY.md).

## Disclaimer

SGXray is educational, not financial advice. Past returns don't predict future ones. Prices are end-of-day
closes (from Yahoo Finance while SGXray is in development). Not affiliated with or endorsed by Singapore Exchange Limited.
