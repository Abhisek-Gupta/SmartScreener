# SmartScreener

A private, self-hosted portal for fundamental research on companies listed on the NSE and BSE. It reads the companies' own annual
XBRL filings, works out ratios (for ordinary companies, banks, NBFCs and insurers), screens the market, and values each company
with a discounted cash flow whose every assumption you can see and change.

- **Your copy, your data.** Runs on your computer or server with Docker. No account anywhere, nothing sent out.
- **Transparent.** Every figure traces to a filing line or a setting; prices from Yahoo are labelled as such.
- **Customizable.** The calculation rules and the valuation settings are data you edit (Settings page, settings file, or command line);
  each company type or industry has a default valuation method, and new methods plug in (`finlib/valuation/methods/`).
- **Command line and portal are equals.** Both call the same functions on the same database.

It is a research tool, not investment advice: a valuation gives the consequences of assumptions, not a recommendation.

## What you get

Company pages (overview, financials, ratios, valuation, export), a screen with its own query language, watchlists, peer comparison,
a DCF per company with a sensitivity table, a reverse DCF and a Monte Carlo range, data warnings, corrections of filings,
jobs with progress, backups and restore.

## Install and first run

Needs Docker (with compose) and git. Full guide: [deploy/README.md](deploy/README.md).

```bash
git clone <repository> smartscreener
cd smartscreener/deploy
./ss start
```

Open http://127.0.0.1:8000/ and make the account. The basic lists (companies, corporate actions, dividends, industries) come with
the program and are loaded on the first start.

## What you must bring: the filings

The program imports filings and **downloads nothing from an exchange**.

1. Put the BSE filings archive in `archives/` (layout: [docs/archive_format.md](docs/archive_format.md); to make your own, read
   [docs/building_a_downloader.md](docs/building_a_downloader.md) and BSE's terms of use first).
2. Put filings you downloaded by hand (NSE-only companies) in `Watchlist/`, or upload them on the Data page.
3. Read everything and calculate, in the background:

```bash
./ss run-update --force
./ss progress
```

The same is the *Update* job on the Jobs page. After that, enter a risk-free rate and an equity premium **with a source and a date**
on the Settings page; until you do, values are marked as tests.

## Everyday use

| | |
|---|---|
| `./ss start` / `./ss stop` / `./ss upgrade` | start, stop, update the code (`git pull`) |
| `./ss run-update` | new filings, ratios, values, backup |
| `./ss prices` | latest prices from Yahoo |
| `./ss value ITC --report` | a valuation on the command line |
| `./ss rules`, `./ss methods` | calculation rules; default valuation method per company type and industry |
| `./ss companies <text>` | search companies |
| `./ss backup` | backup (also on the Backups page) |

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r deploy/requirements.txt pytest pytest-django
scripts/dev_db.sh start          # a PostgreSQL for the tests and the dev server
.venv/bin/python -m pytest
.venv/bin/python manage.py runserver
```

`finlib/` is the library (filings → figures → ratios → valuations; no Django); `webapp/` is the portal. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
maps the code, [docs/PROJECT.md](docs/PROJECT.md) holds the principles, decisions and roadmap, [docs/valuation_design.md](docs/valuation_design.md)
the valuation model (and how to add a method).

## Licence

Not chosen yet (see [docs/PROJECT.md](docs/PROJECT.md)); until a `LICENSE` file is added, all rights are reserved.
