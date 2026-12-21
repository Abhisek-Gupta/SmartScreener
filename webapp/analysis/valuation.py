"""Shared valuations from the filings, settings and prices in the database. finlib calculates, as for the command line."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from finlib.market import QUOTE_BATCH, MarketDataError, MarketSnapshot, fetch_quotes, fetch_snapshot, yahoo_ticker
from finlib.valuation.inputs import Dividends
from finlib.valuation.report import Report, market_settings, value_report
from finlib.rules import RULES, current as current_rules, use as use_rules
from finlib.valuation.settings import RULE_SPECS, SPECS, Given, Level, SettingError, Settings, parse_value, read_rows
from finlib.valuation.store import code_info, make_record
from webapp.analysis.jobs import check, job, say
from webapp.analysis.methods import method_for
from webapp.analysis.rules import apply as apply_rules, value_version
from webapp.analysis.models import Assumption, BatchItem, BatchRun, Calculation, PriceQuote, ValuationRun
from webapp.analysis.services import actions_of, calculate
from webapp.companies.models import Company, InputFile
from webapp.filings.services import load_series

log = logging.getLogger(__name__)
WAITS = (60, 300, 900, 1800, 1800)           # seconds, for one whole batch, when the price source asks for a pause
MULTIPLES = ("pe", "pb", "ps", "ev_ebitda", "ev_ebitda_after_leases", "fcf_yield")


class NotValued(Exception):
    """The company gets no default value, for a reason the admin should read."""


def find_company(symbol: str) -> Company | None:
    """By NSE symbol, else BSE code, else BSE short name. A short name finds nothing if it is not one company's alone."""
    for query in (Q(nse_symbol=symbol, status="active"), Q(bse_code=symbol)):
        if company := Company.objects.filter(query).first():
            return company
    named = list(Company.objects.filter(bse_id__iexact=symbol, status="active")[:2])
    return named[0] if len(named) == 1 else None


# --------------------------------------------------------------------------- settings

@transaction.atomic
def load_assumptions(path: Path) -> dict[str, int]:
    """Add the settings of a file to those of the copy: new lines are added, changed ones updated. The database is the master
    (F3): a setting that is not in the file stays; it is removed only on the Settings page or the admin. Nothing is stored if
    any line is wrong."""
    count = {"new": 0, "changed": 0, "unchanged": 0}
    for row in read_rows(path):
        company = None
        if row.symbol != "*" and (company := find_company(row.symbol)) is None:
            raise SettingError(f"{path}: no listed company has the symbol, BSE code or short name {row.symbol}")
        values = {"value": row.text, "as_of": row.given.as_of, "source": row.given.source, "note": row.given.note}
        old = Assumption.objects.filter(company=company, setting=row.setting).first()
        if old and all(getattr(old, k) == v for k, v in values.items()):
            count["unchanged"] += 1
            continue
        count["changed" if old else "new"] += 1
        old = old or Assumption(company=company, setting=row.setting)
        for k, v in values.items():
            setattr(old, k, v)
        old.save()
    return count


def changed_rules() -> dict:
    """The calculation rules in force that differ from their defaults, kept in a value's record."""
    return {n: v for n, v in current_rules().items() if v != RULES[n].default}


def copy_settings(company: Company) -> Settings:
    """The settings of the copy: those of the company win over those for all."""
    given = {}
    for level, rows in ((Level.ALL, Assumption.objects.filter(company=None)), (Level.COMPANY, Assumption.objects.filter(company=company))):
        for a in rows.filter(setting__in=list(SPECS)):                    # the calculation rules are not valuation settings
            given[a.setting] = Given(parse_value(a.setting, a.value), level, a.as_of, a.source, a.note)
    return Settings(given)


# --------------------------------------------------------------------------- price

def _fetch(ask: Callable, waits: list[int]):
    while True:
        try:
            return ask()
        except MarketDataError as exc:
            if not ("RateLimit" in str(exc) or "Too Many Requests" in str(exc)) or not waits:
                raise
            log.warning("%s; waiting %d seconds", exc, waits[0])
            time.sleep(waits.pop(0))


def price_of(company: Company, fetch: bool, waits: list[int] | None = None) -> tuple[MarketSnapshot | None, str]:
    """The newest price, and what went wrong. If none can be fetched, the last one stored is used, with its date."""
    problem = ""
    if fetch:
        try:
            ticker = yahoo_ticker(company.nse_symbol, company.bse_id, company.bse_code)
            s = _fetch(lambda: fetch_snapshot(ticker), waits if waits is not None else [])
            # One price comes without change and volume; those of the last batch belong to an older price (F19).
            PriceQuote.objects.update_or_create(company=company, defaults={
                "exchange": "nse" if company.nse_symbol else "bse", "ticker": s.ticker, "price": s.price, "shares_cr": s.shares_cr,
                "market_cap_cr": s.market_cap_cr, "change_pct": None, "volume": None, "as_of": s.as_of, "source": s.source,
                "fetched_at": timezone.now()})
            return s, ""
        except MarketDataError as exc:
            problem = f"no market data fetched: {exc}"
    q = PriceQuote.objects.filter(company=company).first()
    if q is None:
        return None, problem
    if problem:
        problem += f"; the price of {q.as_of} is used"
    return MarketSnapshot(q.ticker, q.as_of, q.price, q.shares_cr, q.market_cap_cr, q.source), problem


def fetch_prices(tell: Callable[[str], None] | None = None, started_from: str = "command", parent: BatchRun | None = None) -> BatchRun:
    """The price, market value and shares of every listed company from Yahoo, 100 in a request; apart from the valuation.

    A company without a new price keeps the last one stored.
    """
    companies = list(Company.objects.filter(status="active").order_by("pk"))
    by_ticker: dict[str, Company] = {}
    for c in companies:
        try:
            by_ticker.setdefault(yahoo_ticker(c.nse_symbol, c.bse_id, c.bse_code), c)
        except MarketDataError:                 # Yahoo has no name for it
            pass
    tickers, waits = list(by_ticker), list(WAITS)
    with job("prices", total=len(companies), started_from=started_from, parent=parent) as run:
        for start in range(0, len(tickers), QUOTE_BATCH):
            check(run)
            if start:
                time.sleep(1)
            chunk = tickers[start:start + QUOTE_BATCH]
            try:
                quotes = _fetch(lambda: fetch_quotes(chunk), waits)
            except MarketDataError as exc:
                say(run, f"not fetched: {exc}", tell)
                quotes = {}
            for ticker in chunk:
                if not (q := quotes.get(ticker)):
                    continue
                company, s = by_ticker[ticker], q.snapshot
                PriceQuote.objects.update_or_create(company=company, defaults={
                    "exchange": "nse" if company.nse_symbol else "bse", "ticker": s.ticker, "price": s.price, "shares_cr": s.shares_cr,
                    "market_cap_cr": s.market_cap_cr, "change_pct": q.change_pct, "volume": q.volume, "as_of": s.as_of,
                    "source": s.source, "fetched_at": timezone.now()})
                run.done += 1
            say(run, f"prices: {start + len(chunk)}/{len(tickers)} asked, {run.done} received", tell)
            run.save()
        run.failed = run.total - run.done
        run.message = f"{run.done} prices, {run.failed} companies without a new one (the last stored price stays)"
        say(run, run.message, tell)
        run.save()
    return run


# --------------------------------------------------------------------------- valuation

def _fingerprint(settings: Settings, snapshot: MarketSnapshot | None, today: date, dividends: Dividends | None = None, method: str = "dcf") -> str:
    # Without a day for the price, the value is that of today.
    day = settings.price_day(today) or today
    paid = [dividends.known_until, [(d, a) for d, a in dividends.paid if d <= day][-8:]] if dividends else None
    return hashlib.sha256(json.dumps([settings.to_dict(), vars(snapshot) if snapshot else None, day, *([paid] if paid else []), *([method] if method != "dcf" else [])],
                                     default=str, sort_keys=True).encode()).hexdigest()


def dividends_of(company: Company) -> Dividends | None:
    """The exchanges' dividends of a company (D12), and the last day their files cover; None before any dividends file was loaded."""
    loaded = InputFile.objects.filter(kind="dividend").order_by("-as_of", "-pk").first()
    if loaded is None:
        return None
    paid = tuple(company.actions.filter(kind="dividend", amount__isnull=False).order_by("ex_date").values_list("ex_date", "amount"))
    return Dividends(paid, loaded.as_of)


def _columns(report: Report, record: dict) -> dict:
    """What is searched, taken from the record, so that a value that must not be shown is in no column either."""
    value = record["value"] or {}
    cap = record["price"] * report.case.shares_basic if record["price"] and report.case.shares_basic else None
    return {"basis": record["basis"], "fiscal_year": record["fiscal_year"], "status": record["status"], "price": record["price"],
            "price_date": record["price_date"], "value_low": value.get("low"), "value_base": value.get("base"), "value_high": value.get("high"),
            "upside": value.get("upside"), "implied_growth": record["implied_growth"],
            "wacc": next((line["value"] for line in record["inputs"] if line["name"] == "wacc"), None),
            "market_cap_cr": cap, "enterprise_value_cr": None if cap is None else report.case.enterprise_value_at(cap),
            **{name: record["multiples"].get(name) for name in MULTIPLES}}


def _main_calculation(company: Company, run: BatchRun | None, allow_failed_checks: bool) -> Calculation:
    calculate(company, run)
    calc = Calculation.objects.filter(company=company, is_main=True).first()
    if calc is None:
        failed = Calculation.objects.filter(company=company, status="failed").order_by("basis").first()
        raise NotValued(f"its ratios could not be calculated: {failed.message}" if failed else "no ratios: the company has no imported filing")
    return calc            # D1 (2026-12-17): failed checks no longer hold a value back; they make it weak at best (_report)


def _report(company: Company, calc: Calculation, settings: Settings, snapshot: MarketSnapshot | None, problems: list[str], today: date,
            compare: bool = True, dividends: Dividends | None = None, method: str | None = None) -> Report:
    """:func:`finlib.valuation.report.value_report`, which the command line uses too, with the company's data from the database."""
    series, _ = load_series(company, calc.basis)
    return value_report(series, settings, actions_of(company), company.face_value, today, snapshot, problems, calc.failed_checks,
                        compare, dividends, method=method or method_for(company)[0])


def _summary(record: dict) -> dict:
    """What a default value keeps of its record: enough to read why it is what it is, not to show the whole run."""
    return {k: record[k] for k in ("format", "run_at", "status", "notes", "settings", "rules") if k in record}


def value(company: Company, run: BatchRun | None = None, fetch: bool = True, force: bool = False, allow_failed_checks: bool = False,
          code: dict | None = None, today: date | None = None, waits: list[int] | None = None) -> ValuationRun | None:
    """The default value of one company, with the settings of the copy, for pages and screens. None if nothing has changed.

    One row per company, replaced in place: only its columns, notes and settings are stored, not the whole run.
    """
    apply_rules()                                   # shares and ratios are derived again with the copy's rules
    calc = _main_calculation(company, run, allow_failed_checks)
    today = today or timezone.localdate()
    snapshot, problem = price_of(company, fetch, waits)
    settings = copy_settings(company)
    settings, snapshot, stale = market_settings(settings, snapshot, today)
    problems = ["; ".join(filter(None, (problem, stale)))]
    dividends = dividends_of(company)
    method = method_for(company)[0]
    key = {"input_hash": calc.input_hash, "settings_hash": _fingerprint(settings, snapshot, today, dividends, method),
           "code_version": value_version()}
    old = ValuationRun.objects.filter(company=company, kind="default", is_current=True).first()
    if not force and old and all(getattr(old, k) == v for k, v in key.items()):
        return None

    report = _report(company, calc, settings, snapshot, problems, today, compare=False, dividends=dividends, method=method)   # a default keeps no comparisons
    now = timezone.localtime()
    record = make_record(report, now, code)
    record["rules"] = changed_rules()
    fields = {"calculation": calc, "batch_run": run, "run_at": now, "record": _summary(record), **key, **_columns(report, record)}
    if old is None:
        return ValuationRun.objects.create(company=company, kind="default", is_current=True, **fields)
    for k, v in fields.items():
        setattr(old, k, v)
    old.save()
    return old


def value_on_request(company: Company, values: dict[str, str] | None = None, save: bool = False, name: str = "",
                     fetch: bool = True, allow_failed_checks: bool = False, today: date | None = None) -> tuple[Report, ValuationRun | None]:
    """A full valuation with the settings of the copy and the ``values`` given for this run (``{"wacc": "11%"}``).

    Nothing is stored unless ``save``: then the whole run is kept with its time and never changed. A calculation rule among the
    ``values`` (``lease_rate``) applies to this run only.
    """
    values = dict(values or {})
    for_run = {n: parse_value(n, values.pop(n)) for n in list(values) if n in RULE_SPECS}
    with use_rules(apply_rules() | for_run):        # shares and ratios are derived again with the copy's rules
        return _value_on_request(company, values, save, name, fetch, allow_failed_checks, today)


def _value_on_request(company, values, save, name, fetch, allow_failed_checks, today):
    calc = _main_calculation(company, None, allow_failed_checks)
    today = today or timezone.localdate()
    snapshot, problem = price_of(company, fetch)
    settings = copy_settings(company).with_values(as_of=today, **(values or {}))
    settings, snapshot, stale = market_settings(settings, snapshot, today)
    problems = ["; ".join(filter(None, (problem, stale)))]
    dividends = dividends_of(company)
    report = _report(company, calc, settings, snapshot, problems, today, dividends=dividends, method="dcf")   # this tab is the DCF
    if not save:
        return report, None
    now = timezone.localtime()
    record = make_record(report, now)
    record["rules"] = changed_rules()
    key = {"input_hash": calc.input_hash, "settings_hash": _fingerprint(settings, snapshot, today, dividends), "code_version": value_version()}
    saved = ValuationRun.objects.create(company=company, kind="saved", name=name, calculation=calc, run_at=now, record=record,
                                        **key, **_columns(report, record))
    return report, saved


def value_all(companies: Iterable[Company] | None = None, tell: Callable[[str], None] | None = None, started_from: str = "command",
              parent: BatchRun | None = None, **options) -> BatchRun:
    """Default values of the companies given, or of all with ratios. A company that cannot be valued has none afterwards."""
    todo = list(companies) if companies is not None else list(Company.objects.filter(pk__in=Calculation.objects.values("company")).order_by("pk"))
    with job("value", scope={"companies": "all" if companies is None else [c.pk for c in todo]}, force=options.get("force", False),
             total=len(todo), started_from=started_from, parent=parent) as run:
        code, waits = code_info(), list(WAITS)
        for n, company in enumerate(todo, start=1):
            check(run)
            message = ""
            try:
                outcome = "done" if value(company, run, code=code, waits=waits, **options) else "skipped"
            except Exception as exc:  # noqa: BLE001 — one company must not stop the others
                if not isinstance(exc, NotValued):
                    log.exception("%s could not be valued", company)
                outcome, message = "failed", str(exc) if isinstance(exc, NotValued) else f"{type(exc).__name__}: {exc}"
                ValuationRun.objects.filter(company=company, kind="default", is_current=True).delete()   # a cache of the default value
            say(run, f"{n}/{len(todo)} {company}: {'unchanged' if outcome == 'skipped' else message or 'valued'}", tell)
            setattr(run, outcome, getattr(run, outcome) + 1)
            if outcome != "skipped":
                BatchItem.objects.create(batch_run=run, company=company, status=outcome, message=message, finished_at=timezone.now())
            run.save()
    return run
