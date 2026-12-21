"""Keeps every valuation run: the complete record as JSON, tables for charts as CSV, one line in an index.

``<out>/runs.csv`` has one line per run. Each run has a folder of its own,
``<out>/<SYMBOL>/valuation_<SYMBOL>/<time>/``, which is never changed afterwards. ``valuation.json`` is
the master: the tables and the index can be made from it, and :func:`repeat` calculates the run again
from its settings. A value that the report must not show (rule V10) is in none of the files.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from finlib.market import MarketSnapshot
from finlib.sources.batch import code_version, company_folder, import_version, rules_version
from finlib.timeseries import CompanySeries
from finlib.valuation.report import Report, build_report
from finlib.valuation.settings import Settings

FORMAT = 2                                  # raised when the meaning of the record changes
RECORD, INDEX = "valuation.json", "runs.csv"
SAMPLE = 2_000                              # Monte Carlo runs kept for scatter charts
INDEX_COLUMNS = (
    "run_at", "company", "basis", "fiscal_year", "year_end", "status", "price", "price_date",
    "value_low", "value_base", "value_high", "upside", "mc_p5", "mc_p50", "mc_p95", "mc_above_price", "implied_growth",
    "base_fcf", "base_method", "growth", "growth_method", "wacc", "terminal_growth", "risk_free", "equity_premium", "beta",
    "changed", "reasons", "folder")


def _git(*args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _valuation_code() -> str:
    return hashlib.sha256(b"".join(f.read_bytes() for f in sorted(Path(__file__).parent.glob("*.py")))).hexdigest()


def valuation_version() -> str:
    """Hash of all code between a filing and a value per share."""
    return hashlib.sha256("".join((import_version(), rules_version(), _valuation_code())).encode()).hexdigest()


def code_info() -> dict[str, Any]:
    """Which code and libraries calculated a run."""
    commit, changes = _git("rev-parse", "HEAD"), _git("status", "--porcelain", "--", "..")
    changed = None if changes is None else bool(changes)
    if commit is None and (commit := os.environ.get("SOURCE_COMMIT") or None):     # a container has no git; the build says it
        changed = os.environ.get("SOURCE_CHANGED") != "0"
    return {"git_commit": commit, "uncommitted_changes": changed,
            "import_code": code_version(), "valuation_code": _valuation_code(),
            "python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__}


def _index_row(record: dict[str, Any], folder: str) -> dict[str, Any]:
    value, mc, s = record["value"] or {}, record["monte_carlo"] or {}, record["settings"]
    lines = {line["name"]: line for line in record["inputs"]}
    amount = lambda name: lines.get(name, {}).get("value")  # noqa: E731
    percentiles, summary = mc.get("percentiles", {}), mc.get("summary", {})
    return {
        "run_at": record["run_at"], "company": record["company"], "basis": record["basis"], "fiscal_year": record["fiscal_year"],
        "year_end": record["year_end"], "status": record["status"], "price": record["price"], "price_date": record["price_date"],
        "value_low": value.get("low"), "value_base": value.get("base"), "value_high": value.get("high"), "upside": value.get("upside"),
        "mc_p5": percentiles.get("5"), "mc_p50": percentiles.get("50"), "mc_p95": percentiles.get("95"),
        "mc_above_price": summary.get("prob_above_price"), "implied_growth": record["implied_growth"],
        "base_fcf": amount("base_fcf"), "base_method": record["used"]["base_method"],
        "growth": amount("growth"), "growth_method": record["used"]["growth_method"],
        "wacc": amount("wacc"), "terminal_growth": amount("terminal_growth"),
        "risk_free": s["risk_free"]["value"], "equity_premium": s["equity_premium"]["value"], "beta": s["beta"]["value"],
        "changed": "; ".join(record["changed"]), "reasons": "; ".join(record["reasons"]), "folder": folder}


def _tables(report: Report, full: bool) -> dict[str, pd.DataFrame]:
    used = report.used()
    methods = pd.DataFrame(
        [{"setting": name, "method": a.method, "input": a.input, "value_per_share": a.value, "used": a.method == used[name], "reason": a.reason}
         for name, rows in (("base_method", report.base_methods), ("growth_method", report.growth_methods)) for a in rows])
    out = {"history.csv": report.case.history.rename_axis("fiscal_year").reset_index(), "methods.csv": methods,
           "inputs.csv": pd.DataFrame([vars(line) for line in report.case.lines])}
    if report.shown:
        out["projection.csv"] = report.projection()
    if report.sensitivity is not None:
        out["sensitivity.csv"] = report.sensitivity.rename_axis("wacc").reset_index().melt(
            "wacc", var_name="terminal_growth", value_name="value_per_share")
    if report.monte_carlo is not None:
        out["monte_carlo.csv"] = report.monte_carlo.histogram()[0]
        out["monte_carlo_sample.csv"] = report.monte_carlo.runs(SAMPLE).reset_index()
        if full:
            out["monte_carlo_full.csv.gz"] = report.monte_carlo.runs().reset_index()
    return out


def _line(row: dict[str, Any]) -> list[Any]:
    return ["" if row[c] is None else row[c] for c in INDEX_COLUMNS]


def rebuild_index(out: Path) -> int:
    """Write ``runs.csv`` anew from the records. Returns the number of runs."""
    rows = [_index_row(json.loads(p.read_text(encoding="utf-8")), str(p.parent.relative_to(out))) for p in out.glob(f"*/valuation_*/*/{RECORD}")]
    rows.sort(key=lambda r: (r["run_at"], r["folder"]))
    tmp = out / f".{INDEX}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(INDEX_COLUMNS)
        w.writerows(map(_line, rows))
    tmp.replace(out / INDEX)
    return len(rows)


def _add_to_index(out: Path, row: dict[str, Any]) -> None:
    path = out / INDEX
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            current = next(csv.reader(fh), None) == list(INDEX_COLUMNS)
    except OSError:
        current = False
    if not current:                         # new, deleted, or of an older version
        rebuild_index(out)
        return
    with open(path, "a", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow(_line(row))


def make_record(report: Report, now: datetime, code: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything about a run as plain data, enough to calculate it again."""
    return {"format": FORMAT, "run_at": now.isoformat(timespec="seconds"), "code": code or code_info()} | report.to_dict()


def save(report: Report, out: Path, now: datetime | None = None, full: bool = False) -> Path:
    """Save one run and return its folder. A run that was saved before is never overwritten."""
    now = now or datetime.now().astimezone()
    text = json.dumps(make_record(report, now), ensure_ascii=False, indent=1, allow_nan=False)
    home = company_folder(out, report.case.company)
    runs = home / f"valuation_{home.name}"
    runs.mkdir(parents=True, exist_ok=True)
    # All files first, then the name: an interrupted run leaves no half record.
    tmp = Path(tempfile.mkdtemp(prefix=".", dir=runs))
    try:
        tmp.chmod(0o755)
        (tmp / RECORD).write_text(text, encoding="utf-8")
        for name, table in _tables(report, full).items():
            table.to_csv(tmp / name, index=False, float_format="%.10g")
        stem, n = now.strftime("%Y-%m-%d_%H%M%S"), 1
        folder = runs / stem
        while folder.exists():
            n += 1
            folder = runs / f"{stem}_{n}"
        tmp.rename(folder)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    _add_to_index(out, _index_row(json.loads(text), str(folder.relative_to(out))))
    return folder


def read_record(folder: Path) -> dict[str, Any]:
    return json.loads((folder / RECORD).read_text(encoding="utf-8"))


def repeat(record: dict[str, Any], series: CompanySeries) -> Report:
    """Calculate a saved run again: same settings, price, day and seed. The same filings must be given."""
    if record["format"] != FORMAT:
        raise ValueError(f"record format {record['format']} is not supported: the rules have changed since, so the result would differ")
    market = record["market"]
    snapshot = MarketSnapshot(**market | {"as_of": date.fromisoformat(market["as_of"])}) if market else None
    actions: Iterable[tuple[date, float]] = [(date.fromisoformat(day), factor) for day, factor in record["corporate_actions"]]
    return build_report(series, Settings.from_dict(record["settings"]), actions, record["face_value_fallback"],
                        date.fromisoformat(record["date"]), snapshot, method=record.get("method", "dcf"))     # records before 2026-12-19 are the DCF's
