# Running SmartScreener

Each person runs their own copy, with Docker, and is its only user. A copy is three containers: the database, the website and a worker
for long jobs. It is the same on your laptop and on a server; only the address differs. The site is at **http://127.0.0.1:8000/** and
is reached only from the same computer unless you change that ([from other devices](#reaching-it-from-other-devices)).

What you need: Linux, macOS or Windows with WSL; Docker with the compose plugin; git. About 4 GB of memory and, for the whole
market, 10 GB of disk (the filings archive is about 1 GB compressed, the database a few more).

## 1. Install

```bash
git clone <repository> smartscreener
cd smartscreener/deploy
./ss start
```

`./ss start` writes `deploy/.env` with new random secrets (the first time), makes the folders below, builds the image and starts the
containers. The image carries the program's basic lists (`input/*.csv`: companies, name changes, corporate actions, dividends,
industries, aliases, settings); the first start loads them. Then open http://127.0.0.1:8000/ and make the account (the only one; it
can do everything). To make it without the page, put `ADMIN_PASSWORD=…` into `deploy/.env` before the first start.

If Docker needs `sudo` on your computer: `DOCKER="sudo docker" ./ss start`.

## 2. Put the filings in place

The program **imports** filings; it downloads nothing from the exchanges. They come as:

- **`archives/`**: BSE's annual XBRL filings, one folder a company, compressed. The exact layout is in
  [../docs/archive_format.md](../docs/archive_format.md); a package from someone who has made one, or your own downloader
  ([../docs/building_a_downloader.md](../docs/building_a_downloader.md)). Put the folder next to `deploy/`:
  `smartscreener/archives/ITC_500875/consolidated_MC2025-2026_….xml.gz`. Check it first, if you like: `./ss archive_check`.
- **`Watchlist/`**: filings you download by hand (NSE-only companies, for example), `.xml` or inline `.html`. Or upload them on
  the Data page.
- **`input/`**: the lists. The ones that came with the image are enough to start. Newer lists from the NSE and BSE websites go on the
  Data page as they are (any name; the kind is told by the columns).

The containers run as user id 1000. If yours is different: `sudo chown -R 1000:1000 ../input ../archives ../Watchlist ../output ../backups`.

## 3. Read everything and calculate

One command does all: the lists, the corporate actions, every filing, the ratios of every company, the default values and a backup.
It runs in the background, so you can log out; one job runs at a time.

```bash
./ss run-update --force
```

`--force` reads every filing again and calculates every company again: use it for the first time, and after a new version of the
program has changed how filings are read. Without it only what is new or changed is done. Follow it:

```bash
./ss progress
```

For the whole market this takes about an hour or two (reading the filings is most of it). The same job is on the **Jobs** page, with
progress, failures and a stop button; `./ss run-update` is the same as *Update* there. A failed step is reported and the next one
still runs. If it is interrupted, run it again without `--force`: what is done and unchanged is skipped.

The values are made at the last stored price, or without one: `run-update` asks no one for prices. For prices (Yahoo, in batches;
a few minutes), on the Jobs page or:

```bash
./ss prices
./ss value --offline
```

Before any value is more than a test, enter the risk-free rate and the equity premium **with a source and a date** on the Settings
page (the shipped `input/valuation_assumptions.csv` has two placeholders marked `<source>`).

## `./ss`

| Command | Does |
|---|---|
| `./ss start` | first start, and after any change: builds and (re)starts; data stay |
| `./ss stop` | stops the containers; nothing is deleted |
| `./ss upgrade` | `git pull`, then start; the tables are updated on the start |
| `./ss run-update [--force]` | the whole update in the background; `./ss progress` follows it |
| `./ss logs [web\|worker\|db]` | what the containers print |
| `./ss status` | which containers run |
| `./ss <command> …` | any command of `manage.py` in the site's container: `./ss value ITC --report`, `./ss companies …`, `./ss rules`, `./ss methods`, `./ss backup`, `./ss changepassword admin`, `./ss import_filings` |

The full command reference is in [../docs/portal_design.md](../docs/portal_design.md) §13.

## On a server

The same steps, on the server, over ssh:

1. Install Docker there. Get the code: `git clone` on the server, or from your computer
   (no git remote needed): 
   ```bash
   git archive --format=tar --prefix=smartscreener/ HEAD | ssh user@server tar -x
   ```
2. Copy the filings (the archive is about 1 GB; rsync can be repeated and only sends what is new):
   ```bash
   rsync -a archives/ user@server:smartscreener/archives/
   rsync -a Watchlist/ user@server:smartscreener/Watchlist/
   ```
3. On the server: `cd smartscreener/deploy && sudo ./ss start`, then `sudo ./ss run-update --force`, log out if you like, and
   later `sudo ./ss progress`.
4. Reach it ([below](#reaching-it-from-other-devices)), make the account, check the **Data** page (what was read, what is missing).

Newer code later: `git pull` (or the `git archive` line again) and `sudo ./ss start`. **Back up first** (Backups page, or
`./ss backup`): new code may change the tables on its first start. A new version that changes how filings are read makes the next
update read them all again; that is the `--force` run.

## Where the data are

| Folder (next to `deploy/`) | Holds |
|---|---|
| `input/` | lists and settings files; the Data page writes here; filled from the image on the first start |
| `archives/` | the filings archive, one folder a company; put there by you, read by the import |
| `Watchlist/` | filings you put there by hand, and uploads |
| `output/` | logs of `./ss run-update` |
| `backups/` | backups of the database and the filings |
| Docker volume `db` | the database |
| Docker volume `media` | the original filings that are not in `archives/` (uploads, `Watchlist/`), compressed |

**Never use `docker compose down -v`:** it deletes the database. `./ss stop` and `docker compose down` keep it.

## Reaching it from other devices

In `deploy/.env`: `BIND=0.0.0.0` and the name or address you use in `DJANGO_ALLOWED_HOSTS`, then `./ss start`. The password is then all
that protects the site; make the account before you open it. For https through a reverse proxy or `tailscale serve`:
`DJANGO_HTTPS=1` and `DJANGO_CSRF_TRUSTED_ORIGINS=https://<name>`. `DJANGO_DEMO=1` lets visitors read every page without a password
(they change nothing and do not see jobs, data, settings or backups).

## Backup

The Backups page (or `./ss backup`) writes the database and the filings into `backups/`; `./ss restore` restores from there.
The filings archive (`archives/`) is in the backup; `input/` is not. Everything is on the **same disk**: copy `backups/` and `input/`
to another place now and then.
