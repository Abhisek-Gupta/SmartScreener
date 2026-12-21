"""Which company does a filing belong to?

Annual-report files carry a CIN, results files an NSE symbol and sometimes a BSE code or ISIN, so
no single identifier is in every file. The table starts from CSV files (NSE's list of equities
works as it is) and learns identifiers from filings that state several of them. If no identifier
is known, an exact match of the normalised company name is accepted, but only if it is unique.

A row that repeats a known ISIN adds identifiers to that company, for example an old symbol after
a change of name. Filings contain typing errors, so an identifier learned from a filing never
outweighs one from the tables.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from finlib.sources.xbrl import XbrlDocument, XbrlError

HEADERS = {
    "symbol": ("symbol", "nse_symbol"), "name": ("name of company", "company name", "name"),
    "isin": ("isin number", "isin code", "isin"), "cin": ("cin",),
    "bse_code": ("bse_code", "bse code", "security code", "scrip code"), "face_value": ("face value", "face_value"),
}


INPUT = Path("input")
ALIASES, ACTIONS = INPUT / "company_aliases.csv", INPUT / "corporate_actions.csv"
DIVIDENDS = INPUT / "dividends.csv"

SHORT = {"company": "co", "corporation": "corp", "private": "pvt", "industries": "inds"}


def file_date(path: Path) -> date | None:
    """The date at the end of a name like ``equity_nse_13_12_2026.csv``."""
    m = re.search(r"_(\d{1,2})_(\d{1,2})_(\d{4})$", path.stem)
    try:
        return date(int(m[3]), int(m[2]), int(m[1])) if m else None
    except ValueError:
        return None


def newest_file(folder: Path, start: str) -> Path | None:
    """The file ``<start>_<day>_<month>_<year>.csv`` with the latest date in its name."""
    dated = [(day, p) for p in folder.glob(f"{start}_*.csv") if (day := file_date(p))]
    return max(dated)[1] if dated else None


def default_tables(folder: Path = INPUT) -> list[Path]:
    """The program's ``companies.csv`` (else the newest NSE list) and the old symbols. Empty without a company list."""
    main = folder / "companies.csv"
    main = main if main.exists() else newest_file(folder, "equity_nse")
    return [main, *(p for p in [folder / ALIASES.name] if p.exists())] if main else []


class UnknownCompanyError(XbrlError):
    """The filing's identifiers are not in the company table."""


@dataclass
class Company:
    key: str                                    # NSE symbol, else BSE code, ISIN or CIN
    name: str = ""
    face_value: float | None = None
    ids: dict[str, set[str]] = field(default_factory=dict)      # "cin" → values


def normal_name(name: str) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", name.lower().replace("&", " and ")).split()
    return " ".join(SHORT.get(w, w) for w in words if w not in {"limited", "ltd", "the"})


class CompanyTable:
    def __init__(self, companies: Iterable[Company] = ()):
        self.companies: list[Company] = []
        self._by_id: dict[tuple[str, str], Company] = {}
        self._by_name: dict[str, list[Company]] = {}
        self._from_table: set[tuple[str, str]] = set()
        for c in companies:
            self.add(c)

    @classmethod
    def from_csv(cls, *paths: str | Path) -> CompanyTable:
        table = cls()
        for path in paths:
            with open(path, newline="", encoding="utf-8-sig") as fh:
                for raw in csv.DictReader(fh):
                    row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()
                           if not isinstance(v, list)}
                    got = {f: next((row[h] for h in names if row.get(h)), "") for f, names in HEADERS.items()}
                    ids = {k: {got[k].upper()} for k in ("symbol", "bse_code", "isin", "cin") if got[k]}
                    if not ids:
                        continue
                    known = {id(c): c for k, v in ids.items() for x in v if (c := table._by_id.get((k, x)))}
                    if len(known) > 1:
                        raise XbrlError(f"{path}: one row joins different companies: {got}")
                    if known:
                        table._learn(next(iter(known.values())), ids, from_table=True)
                        continue
                    try:
                        face = float(got["face_value"]) if got["face_value"] else None
                    except ValueError:
                        face = None
                    table.add(Company(next(iter(next(iter(ids.values())))), got["name"], face, ids))
        return table

    def add(self, company: Company, old_names: Iterable[str] = ()) -> None:
        self.companies.append(company)
        self._learn(company, company.ids, from_table=True)
        for name in {normal_name(n) for n in (company.name, *old_names) if n}:
            self._by_name.setdefault(name, []).append(company)

    def _learn(self, company: Company, ids: dict[str, set[str]], from_table: bool = False) -> None:
        for kind, values in ids.items():
            for v in values:
                if not from_table and self._by_id.get((kind, v), company) is not company:
                    continue                    # already another company's; the tables or the first filing win
                company.ids.setdefault(kind, set()).add(v)
                self._by_id[kind, v] = company
                if from_table:
                    self._from_table.add((kind, v))

    def learn(self, company: Company, identifiers: dict[str, str]) -> None:
        self._learn(company, {k: {v} for k, v in identifiers.items()})

    def resolve(self, doc: XbrlDocument, by_name: bool = True) -> Company:
        ids = doc.identifiers
        found = {id(c): c for k, v in ids.items() if (c := self._by_id.get((k, v)))}
        if len(found) > 1:
            sure = {id(c): c for k, v in ids.items() if (k, v) in self._from_table and (c := self._by_id[k, v])}
            found = sure if len(sure) == 1 else found
        if len(found) > 1:
            names = " and ".join(sorted(c.key for c in found.values()))
            raise XbrlError(f"the identifiers {ids} belong to different companies: {names}")
        company = next(iter(found.values()), None)
        if company is None and by_name and doc.company_name:
            same = self._by_name.get(normal_name(doc.company_name), [])
            company = same[0] if len(same) == 1 else None
            # A name must not override an identifier of the same kind that says otherwise.
            if company and any(company.ids.get(k) and v not in company.ids[k] for k, v in ids.items()):
                company = None
        if company is None:
            raise UnknownCompanyError(
                f"company not in the company table: {ids or 'no identifier'}, name {doc.company_name!r}")
        self.learn(company, ids)
        return company


ACTION_COLUMNS = ("symbol", "ex_date", "factor", "kind", "source", "status", "company", "text", "note")


@dataclass(frozen=True)
class Action:
    """One line of ``corporate_actions.csv``. Without a factor it waits for a decision and is not used."""
    symbol: str                     # NSE symbol, or BSE code of a company that is only there
    ex_date: date
    factor: float | None            # shares after ÷ before
    kind: str = ""                  # bonus, split, consolidation, capital_reduction
    source: str = ""                # nse, bse, nse+bse; hand or empty: typed by the user
    status: str = ""                # used, review
    company: str = ""
    text: str = ""                  # as the exchanges write it
    note: str = ""


def read_action_rows(path: str | Path) -> list[Action]:
    """All lines. Needed are ``symbol``, ``ex_date`` and ``factor``; only a line with the status ``review`` may have no factor."""
    out = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for n, raw in enumerate(csv.DictReader(fh), start=2):
            row = {k: (v or "").strip() for k, v in raw.items() if k and not isinstance(v, list)}
            try:
                factor = None if row.get("status") == "review" and not row["factor"] else float(row["factor"])
                if factor is not None and not 0 < factor < 1000:
                    raise ValueError("factor out of range")
                out.append(Action(row["symbol"].upper(), date.fromisoformat(row["ex_date"]), factor, *(row.get(c, "") for c in ACTION_COLUMNS[3:])))
            except (KeyError, ValueError) as exc:
                raise XbrlError(f"{path}, line {n}: need symbol, ex_date (YYYY-MM-DD) and factor ({exc})") from exc
    return out


DIVIDEND_COLUMNS = ("symbol", "ex_date", "amount", "source", "known_until", "text")


@dataclass(frozen=True)
class Dividend:
    """One line of ``dividends.csv``: ₹ per share by ex-date, from the exchanges' corporate-action files (D12)."""
    symbol: str
    ex_date: date
    amount: float
    source: str = ""                # nse, bse, nse+bse
    known_until: date | None = None # the newest exchange file it was read from
    text: str = ""


def read_dividend_rows(path: str | Path) -> list[Dividend]:
    out = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for n, raw in enumerate(csv.DictReader(fh), start=2):
            row = {k: (v or "").strip() for k, v in raw.items() if k and not isinstance(v, list)}
            try:
                amount = float(row["amount"])
                if not 0 < amount < 1e6:
                    raise ValueError("amount out of range")
                until = date.fromisoformat(row["known_until"]) if row.get("known_until") else None
                out.append(Dividend(row["symbol"].upper(), date.fromisoformat(row["ex_date"]), amount, row.get("source", ""), until, row.get("text", "")))
            except (KeyError, ValueError) as exc:
                raise XbrlError(f"{path}, line {n}: need symbol, ex_date (YYYY-MM-DD) and amount ({exc})") from exc
    return out


def read_actions(path: str | Path) -> dict[str, list[tuple[date, float]]]:
    """Splits and bonus issues to calculate with: symbol → (ex-date, shares after ÷ before).

    A 1:10 split is 10, a 1:1 bonus 2. A factor of 1 says that a rise of capital was not a bonus issue.
    """
    out: dict[str, list[tuple[date, float]]] = {}
    for a in read_action_rows(path):
        if a.factor is not None:
            out.setdefault(a.symbol, []).append((a.ex_date, a.factor))
    return out
