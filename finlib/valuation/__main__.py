"""Library tool: ``python -m finlib.valuation ITC --set base_method=latest``, on a folder import, without the database.

The program's command line is ``python manage.py value`` (decision #56): it values with the portal's data, settings and
corrections. This tool is for trying the library on files: a test folder, a filing not yet in a copy.

For each company: get the market price, calculate and print the report. The run is kept only with ``--save``.
The valuation is :func:`finlib.valuation.report.value_report`, the one the portal uses: the same Yahoo ticker, the same limit
on old prices (D5), failed accounting checks making the value weak (D1), and the dividends of ``input/dividends.csv`` (D12).
Its inputs are files: settings from the assumptions file, figures from the folder import, no corrections and no stored price.

Uses the companies of the last folder import (``python -m finlib.sources --folder … --csv-dir output``).
Exit code: 0 a value is shown, 1 none is (not meaningful, or an input is missing), 2 an error.
A price that cannot be fetched is not an error; the report says so.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from finlib.market import MarketDataError, fetch_snapshot, yahoo_ticker
from finlib.sources.batch import failed_checks, load_company
from finlib.sources.companies import ACTIONS, DIVIDENDS, INPUT, CompanyTable, default_tables, read_actions, read_dividend_rows
from finlib.sources.listing import COMPANIES, read_companies
from finlib.sources.xbrl import XbrlError
from finlib.taxonomy import Basis
from finlib.valuation.dcf import DCFError
from finlib.valuation.inputs import Dividends
from finlib.valuation.report import market_settings, render, value_report
from finlib.rules import set_rules
from finlib.valuation.settings import RULE_SPECS, Settings, describe_settings, parse_pairs, parse_value, read_rows, read_settings
from finlib.valuation.store import save


def read_dividends(path: Path) -> tuple[dict[str, Dividends], date]:
    """``dividends.csv`` by symbol, and the newest day of its exchange files, as ``load_lists`` loads it."""
    rows = read_dividend_rows(path)
    until = max((d.known_until for d in rows if d.known_until), default=date.today())
    paid: dict[str, dict[date, float]] = {}
    for d in rows:
        paid.setdefault(d.symbol, {}).setdefault(d.ex_date, d.amount)
    return {s: Dividends(tuple(sorted(days.items())), until) for s, days in paid.items()}, until


def listed(path: Path) -> dict[str, tuple[str, str]]:
    """Symbol (NSE symbol, else BSE code) → Yahoo's ticker (or why there is none) and the name the portal gives the company
    (``Company.__str__``)."""
    out = {}
    for c in read_companies(path):
        try:
            ticker = yahoo_ticker(c["nse_symbol"], c["bse_id"], c["bse_code"])
        except MarketDataError as exc:
            ticker = f"!{exc}"
        name = c["nse_symbol"] or (f"{c['bse_id']} ({c['bse_code']})" if c["bse_id"] and c["bse_code"] else c["bse_code"] or c["isin"])
        for key in (c["nse_symbol"], c["bse_code"]):
            if key:
                out.setdefault(key.upper(), (ticker, name))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m finlib.valuation", description="DCF valuation of a folder import with the library (the program values with manage.py value).")
    p.add_argument("symbols", nargs="*", metavar="SYMBOL")
    p.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", dest="pairs", help="a setting for this run, may be repeated")
    p.add_argument("--settings", action="store_true", help="list all settings and stop")
    p.add_argument("--offline", action="store_true", help="do not get the market price from Yahoo Finance (only the ticker is sent there)")
    p.add_argument("--fetch", action="store_true", help=argparse.SUPPRESS)          # the default now
    p.add_argument("--assumptions", type=Path, default=INPUT / "valuation_assumptions.csv", help="default %(default)s")
    p.add_argument("--data", type=Path, default=Path("output"), help="folder of the import, default %(default)s")
    p.add_argument("--basis", type=Basis, choices=list(Basis), help="default: consolidated, or standalone if there is nothing else")
    p.add_argument("--actions", type=Path, default=ACTIONS, help="default %(default)s")
    p.add_argument("--dividends", type=Path, default=DIVIDENDS, help="default %(default)s")
    p.add_argument("--out", type=Path, help="where runs are saved, default: the import folder, in valuation_<SYMBOL> of each company")
    p.add_argument("--save", action="store_true", help="keep the run with its time, in valuation_<SYMBOL> of the company")
    p.add_argument("--no-save", action="store_true", help=argparse.SUPPRESS)       # the default now
    p.add_argument("--full-mc", action="store_true", help="also save every Monte Carlo run (several MB)")
    args = p.parse_args(argv)
    if args.settings:
        print(describe_settings())
        return 0
    if not args.symbols:
        p.error("give at least one symbol, or --settings")

    try:
        table = CompanyTable.from_csv(*default_tables())
        actions = read_actions(args.actions) if args.actions.exists() else {}
        dividends, known_until = read_dividends(args.dividends) if args.dividends.exists() else (None, None)
        known = listed(COMPANIES)
        pairs = parse_pairs(args.pairs)
        from_file = {r.setting: r.given.value for r in read_rows(args.assumptions) if r.setting in RULE_SPECS} if args.assumptions.exists() else {}
        set_rules(from_file | {n: parse_value(n, v) for n, v in pairs.items() if n in RULE_SPECS})
        pairs = {n: v for n, v in pairs.items() if n not in RULE_SPECS}
    except (XbrlError, DCFError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2
    faces = {c.key: c.face_value for c in table.companies}
    code, today = 0, date.today()
    for n, symbol in enumerate(s.strip().upper() for s in args.symbols):
        if n:
            print("\n")
        try:
            settings = read_settings(args.assumptions, symbol) if args.assumptions.exists() else Settings()
            settings = settings.with_values(as_of=today, **pairs)
            series = load_company(args.data, symbol, args.basis)
            ticker, series.company = known.get(symbol, (symbol, series.company))
            snapshot, problem = None, ""
            if not args.offline:
                try:
                    if ticker.startswith("!"):
                        raise MarketDataError(ticker[1:])
                    snapshot = fetch_snapshot(ticker)
                except MarketDataError as exc:
                    problem = f"no market data fetched: {exc}"
            settings, snapshot, stale = market_settings(settings, snapshot, today)
            paid = None if dividends is None else dividends.get(symbol, Dividends((), known_until))
            report = value_report(series, settings, actions.get(symbol, []), faces.get(symbol), today, snapshot,
                                  ["; ".join(filter(None, (problem, stale)))], failed_checks(args.data, series), dividends=paid)
        except (XbrlError, DCFError, OSError) as exc:
            print(f"{symbol}: {exc}", file=sys.stderr)
            code = 2
            continue
        print(render(report))
        code = max(code, 0 if report.shown else 1)
        if args.save and not args.no_save:
            try:
                folder = save(report, args.out or args.data, full=args.full_mc)
                print(f"\nSaved in {folder}")
            except OSError as exc:
                print(f"\n{symbol}: the run could not be saved: {exc}", file=sys.stderr)
                code = 2
    return code


if __name__ == "__main__":
    sys.exit(main())
