"""``python -m finlib.sources.listing``: the exchanges' company lists merged into the program's own two files.

``input/companies.csv`` has one row per listed company, with its NSE and BSE codes side by side (joined by ISIN), and
``input/company_changes.csv`` the old names and symbols with their dates. These two files, not the exchanges' downloads,
are what a copy loads and what the repository carries. Rules: docs/database_design.md §3.

A merge starts from the files as they are and takes in the newest ``equity_nse_<day>_<month>_<year>.csv`` and
``equity_bse_…`` (and the name and symbol change files) that are in the folder. A list of only one exchange replaces
that exchange's side and keeps the other. Old changes are kept; new ones are added.

Nothing is written if a list looks wrong: more than 2 % of its companies missing, a date older than the one merged before,
or entries dated after the list's own date.
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from finlib.sources.companies import INPUT, file_date, newest_file

COMPANIES, CHANGES = INPUT / "companies.csv", INPUT / "company_changes.csv"
COMPANY_COLUMNS = ("isin", "name", "face_value", "nse_symbol", "nse_series", "nse_listed_on", "nse_as_of",
                   "bse_code", "bse_id", "bse_group", "bse_as_of")
CHANGE_COLUMNS = ("kind", "exchange", "code", "old", "new", "effective_on")
EXCHANGES = ("nse", "bse")
OWN = {"nse": ("nse_symbol", "nse_series", "nse_listed_on"), "bse": ("bse_code", "bse_id", "bse_group")}
CODE = {"nse": "nse_symbol", "bse": "bse_code"}
CHANGE_FILES = {("nse_symbol", "nse"): "symbolchange_nse", ("name", "nse"): "namechange_nse", ("name", "bse"): "namechange_bse"}
MAX_MISSING = 0.02                          # more companies gone at once: the list is probably incomplete


class ListingError(Exception):
    """A list that must not be merged; nothing is written."""


# --------------------------------------------------------------------------- reading the exchanges' files

def read_rows(path: Path) -> list[dict[str, str]]:
    """Rows with lower-case headers. The exchanges add spaces, and BSE empty columns without a header."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        lines = csv.reader(fh)
        head = [h.strip().lower() for h in next(lines, [])]
        return [dict(zip(head, (v.strip() for v in line), strict=False)) for line in lines if any(v.strip() for v in line)]


def to_date(text: str) -> date:
    for form in ("%d-%b-%Y", "%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, form).date()
        except ValueError:
            pass
    raise ListingError(f"not a date: {text!r}")


def _need(path: Path, rows: list[dict], *columns: str) -> None:
    if missing := [c for c in columns if not rows or c not in rows[0]]:
        raise ListingError(f"{path.name}: no column {', '.join(missing)}")


def securities(exchange: str, path: Path, problems: list[str], count: Counter) -> list[dict]:
    """The ordinary shares of an exchange's company list, as fields of a company (dates as dates, face value as a number)."""
    rows, nse = read_rows(path), exchange == "nse"
    _need(path, rows, *(("symbol", "name of company", "series", "date of listing", "isin number", "face value") if nse else
                        ("security code", "issuer name", "security id", "group", "face value", "isin no")))
    count["read"] += len(rows)
    out, classes, issuers = [], [], {}
    for r in rows:
        isin = r["isin number" if nse else "isin no"].upper()
        code = r["symbol" if nse else "security code"]
        label = code if nse else f"{code} {r['security id']}"
        if len(isin) != 12 or not isin.startswith("IN"):
            problems.append(f"{label}: no ISIN ({isin or 'empty'}); kept without one")
            isin = None
        elif isin.startswith("INF") or isin[7:9] != "01" and not isin.startswith("IN9"):
            count["ignored"] += 1                                       # fund unit, rights, preference share
            continue
        elif isin.startswith("IN9"):
            count["ignored"] += 1
            classes.append((label, isin))                               # partly paid or DVR share
            continue
        elif (other := issuers.setdefault(isin[:7], label)) != label:
            problems.append(f"{label}: same issuer as {other}; perhaps a second class of shares")
        try:
            face = float(r["face value"]) or None
        except ValueError:
            face = None
        row = {"isin": isin, "face_value": face, "name": r["name of company" if nse else "issuer name"]}
        row |= ({"nse_symbol": code, "nse_series": r["series"], "nse_listed_on": to_date(r["date of listing"])} if nse else
                {"bse_code": code, "bse_id": r["security id"], "bse_group": r["group"]})
        out.append(row)
    for label, isin in classes:
        if f"INE{isin[3:7]}" not in issuers:
            problems.append(f"{label}: special class of shares ({isin}) left out, but no ordinary share in the list")
    for what in (CODE[exchange], "isin"):
        if twice := [v for v, n in Counter(r[what] for r in out if r[what]).items() if n > 1]:
            raise ListingError(f"{path.name}: {what} more than once: {', '.join(twice[:5])}")
    return out


def _changes_of(kind: str, exchange: str, path: Path, day: date) -> list[dict[str, str]]:
    rows = read_rows(path)
    if kind == "nse_symbol":
        _need(path, rows, "old symbol", "new symbol", "effective date")
        found = [(r["new symbol"], r["old symbol"], r["new symbol"], to_date(r["effective date"])) for r in rows]
    elif exchange == "nse":
        _need(path, rows, "symbol", "old name of the company", "new name of the company", "effective date")
        found = [(r["symbol"], r["old name of the company"], r["new name of the company"], to_date(r["effective date"])) for r in rows]
    else:
        _need(path, rows, "security code", "old name", "new name", "date")
        found = [(r["security code"], r["old name"], r["new name"], to_date(r["date"])) for r in rows]
    latest = max((d for *_, d in found), default=None)
    if latest and latest > day + timedelta(days=30):                    # changes are announced before they take effect
        raise ListingError(f"{path.name}: the date is {day}, but it has entries up to {latest}; correct the name or give --as-of")
    return [dict(zip(CHANGE_COLUMNS, (kind, exchange, code, old, new, d.isoformat()), strict=True))
            for code, old, new, d in found if old and new and old != new]


# --------------------------------------------------------------------------- the program's files

def read_companies(path: Path) -> list[dict]:
    """``companies.csv`` as fields of a company: dates as dates, the face value as a number, empty as None."""
    if not path.exists():
        return []
    out = []
    for r in read_rows(path):
        row = {c: r.get(c) or None for c in COMPANY_COLUMNS}
        for c in ("nse_listed_on", "nse_as_of", "bse_as_of"):
            row[c] = date.fromisoformat(row[c]) if row[c] else None
        row["face_value"] = float(row["face_value"]) if row["face_value"] else None
        out.append(row)
    return out


def read_changes(path: Path) -> list[dict[str, str]]:
    return [{c: r.get(c, "") for c in CHANGE_COLUMNS} for r in read_rows(path)] if path.exists() else []


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:g}"
    return value.isoformat() if isinstance(value, date) else str(value)


def _csv(columns: tuple[str, ...], rows: list[dict]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(columns)
    w.writerows([_text(r.get(c)) for c in columns] for r in rows)
    return out.getvalue()


@dataclass
class Listing:
    """The merged lists, not yet written."""
    folder: Path
    companies: list[dict]
    changes: list[dict[str, str]]
    as_of: dict[str, date | None]
    merged: dict[str, Path] = field(default_factory=dict)              # the exchanges' files taken in this time
    problems: dict[str, list[str]] = field(default_factory=lambda: {x: [] for x in EXCHANGES})
    count: dict[str, Counter] = field(default_factory=lambda: {x: Counter() for x in EXCHANGES})
    new_changes: int = 0

    def companies_csv(self) -> str:
        return _csv(COMPANY_COLUMNS, self.companies)

    def changes_csv(self) -> str:
        return _csv(CHANGE_COLUMNS, self.changes)

    def side(self, exchange: str) -> list[dict]:
        """The companies listed on one exchange, as that exchange's list would give them."""
        return [{"isin": r["isin"], "face_value": r["face_value"], "name": r["name"], **{c: r[c] for c in OWN[exchange]}}
                for r in self.companies if r[CODE[exchange]]]

    def summary(self) -> list[str]:
        both = sum(1 for r in self.companies if r["nse_symbol"] and r["bse_code"])
        nse = sum(1 for r in self.companies if r["nse_symbol"]) - both
        lines = [f"{COMPANIES.name}: {len(self.companies):,} companies, {both:,} on both exchanges, {nse:,} only NSE, "
                 f"{len(self.companies) - both - nse:,} only BSE; NSE list of {self.as_of['nse'] or '–'}, BSE list of {self.as_of['bse'] or '–'}",
                 f"{CHANGES.name}: {len(self.changes):,} old names and symbols ({self.new_changes:,} new)"]
        lines += [f"  from {p.name}" for p in self.merged.values()]
        return lines

    def write(self) -> list[str]:
        """Both files into the folder, each only if it changed and only once complete. Returns what was done."""
        lines = []
        for name, text in ((COMPANIES.name, self.companies_csv()), (CHANGES.name, self.changes_csv())):
            path = self.folder / name
            if path.exists() and path.read_text(encoding="utf-8") == text:
                lines.append(f"{name}: unchanged")
                continue
            part = path.with_name(f".{name}.part")
            part.write_text(text, encoding="utf-8")
            part.replace(path)
            lines.append(f"{name}: written")
        return lines


# --------------------------------------------------------------------------- merging

def merge(folder: Path = INPUT, as_of: date | None = None) -> Listing:
    """The program's lists of ``folder`` with the newest exchange files there taken in. Nothing is written: see :meth:`Listing.write`.

    ``as_of`` is the date of the exchange files merged now, if their names carry a wrong one.
    """
    current = read_companies(folder / COMPANIES.name)
    before = {x: max((r[f"{x}_as_of"] for r in current if r[f"{x}_as_of"]), default=None) for x in EXCHANGES}
    listing = Listing(folder, [], [], dict(before))
    sides: dict[str, list[dict]] = {}
    for x in EXCHANGES:
        path = newest_file(folder, f"equity_{x}")
        day = (as_of or file_date(path)) if path else None
        if path is None:
            sides[x] = [{"isin": r["isin"], "face_value": r["face_value"], "name": r["name"], **{c: r[c] for c in OWN[x]}}
                        for r in current if r[CODE[x]]]
            continue
        if before[x] and day < before[x]:
            raise ListingError(f"{path.name}: the date is {day}, but {COMPANIES.name} has the {x.upper()} list of {before[x]} already")
        rows = securities(x, path, listing.problems[x], listing.count[x])
        latest = max((r["nse_listed_on"] for r in rows if r.get("nse_listed_on")), default=None)
        if latest and latest > day:
            raise ListingError(f"{path.name}: the date is {day}, but it has entries up to {latest}; correct the name or give --as-of")
        if old := [r for r in current if r[CODE[x]]]:
            codes, isins = {r[CODE[x]] for r in rows}, {r["isin"] for r in rows if r["isin"]}
            gone = [r for r in old if r[CODE[x]] not in codes and r["isin"] not in isins]
            if len(gone) > MAX_MISSING * len(old):
                raise ListingError(f"{path.name}: {len(gone)} of {len(old)} companies are missing; the file is probably incomplete")
        sides[x], listing.as_of[x], listing.merged[x] = rows, day, path
    if not sides["nse"] and not sides["bse"]:
        raise ListingError(f"no company list in {folder}: neither {COMPANIES.name} nor equity_nse_<day>_<month>_<year>.csv")

    by_isin: dict[str, dict] = {}
    for r in sides["nse"]:
        row = dict.fromkeys(COMPANY_COLUMNS) | r | {"nse_as_of": listing.as_of["nse"]}
        listing.companies.append(row)
        if row["isin"]:
            by_isin[row["isin"]] = row
    for r in sides["bse"]:
        row = by_isin.get(r["isin"]) if r["isin"] else None
        if row is not None and not row["bse_code"]:
            if r["face_value"] and row["face_value"] and r["face_value"] != row["face_value"] and "bse" in listing.merged:
                listing.problems["bse"].append(f"{r['bse_code']} {r['bse_id']}: face value {r['face_value']:g}, on NSE {row['face_value']:g}")
            row |= {c: r[c] for c in OWN["bse"]} | {"bse_as_of": listing.as_of["bse"]}
        else:
            listing.companies.append(dict.fromkeys(COMPANY_COLUMNS) | r | {"bse_as_of": listing.as_of["bse"]})
    listing.companies.sort(key=lambda r: (r["nse_symbol"] or "~", int(r["bse_code"]) if (r["bse_code"] or "").isdigit() else 0, r["bse_code"] or ""))

    changes = read_changes(folder / CHANGES.name)
    seen = {tuple(c.values()) for c in changes}
    for (kind, x), start in CHANGE_FILES.items():
        if path := newest_file(folder, start):
            for c in _changes_of(kind, x, path, as_of or file_date(path)):
                if (key := tuple(c.values())) not in seen:
                    seen.add(key)
                    changes.append(c)
                    listing.new_changes += 1
    listing.changes = sorted(changes, key=lambda c: (c["effective_on"], c["kind"], c["exchange"], c["code"], c["old"]))
    return listing


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m finlib.sources.listing", description=__doc__.split("\n", 1)[1].strip(),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folder", type=Path, default=INPUT, help="default %(default)s")
    p.add_argument("--as-of", type=date.fromisoformat, help="date of the exchange files, if their names carry a wrong one")
    args = p.parse_args(argv)
    try:
        listing = merge(args.folder, args.as_of)
        lines = listing.write()
    except (ListingError, OSError) as exc:
        print(f"nothing was written: {exc}", file=sys.stderr)
        return 2
    print("\n".join(listing.summary() + lines))
    for x in EXCHANGES:
        for problem in listing.problems[x]:
            print(f"  CHECK {x.upper()} {problem}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
