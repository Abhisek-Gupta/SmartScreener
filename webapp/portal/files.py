"""Files the user uploads: lists into ``input/``, filings into ``Watchlist/uploaded/``.

The program's own lists (``companies.csv``, ``company_changes.csv``, ``corporate_actions.csv``) are made from the exchanges'
files and are what is loaded and kept in git; the exchanges' files are only merged into them and stay out of git.

An exchange's list is recognised by its columns, whatever name the download had, and kept as ``<kind>_<day>_<month>_<year>.csv``
(the date of the name, else the date given on the form). The three files of the program are recognised by their name only.
Any other CSV with a column of identifiers is a list of the user's own, for a download.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from pathlib import Path

from django.core.files.uploadedfile import UploadedFile

from finlib.sources import industries as industry_file
from finlib.sources.batch import FILING_SUFFIXES
from finlib.sources.companies import file_date, newest_file

MAX_BYTES = 50 * 1024 * 1024
# The columns that tell one exchange list from another (lower case); each list has more.
DATED = {"equity_nse": ("symbol", "isin number"), "equity_bse": ("security code", "isin no"),
         "corporateaction_nse": ("symbol", "purpose", "ex-date"), "corporateaction_bse": ("security code", "purpose", "ex date"),
         "namechange_nse": ("symbol", "old name of the company"), "namechange_bse": ("security code", "old name"),
         "symbolchange_nse": ("old symbol", "new symbol")}
FIXED = {"companies": ("isin", "nse_symbol", "bse_code", "nse_as_of", "bse_as_of"), "company_changes": ("kind", "exchange", "code", "old", "new"),
         "corporate_actions": ("symbol", "ex_date", "factor"), "company_aliases": ("symbol", "isin"), "valuation_assumptions": ("setting", "value"),
         "industries": ("bse_code", "isin", "macro_sector", "sector", "industry", "basic_industry")}
OWN = ("isin number", "isin no", "isin", "security code", "bse code", "bse_code", "scrip code", "symbol", "security id")
NAMES = re.compile(rf"^(?:{'|'.join(DATED)})_\d{{2}}_\d{{2}}_\d{{4}}\.csv$|^(?:{'|'.join(FIXED)})\.csv$")
KINDS = {"companies": "Companies of both exchanges (merged from their lists)", "company_changes": "Old names and symbols (merged from the exchanges' lists)",
         "corporate_actions": "Corporate actions of both exchanges (made from their files)", "company_aliases": "Old symbols (by hand)",
         "valuation_assumptions": "Valuation settings", "industries": "Industries of the companies (BSE's four levels, or yours)",
         "equity_nse": "NSE company list", "equity_bse": "BSE company list", "corporateaction_nse": "NSE corporate actions",
         "corporateaction_bse": "BSE corporate actions", "namechange_nse": "NSE name changes", "namechange_bse": "BSE name changes",
         "symbolchange_nse": "NSE symbol changes"}


class InputFileError(Exception):
    pass


def kind_of(name: str) -> str:
    return re.sub(r"_\d{2}_\d{2}_\d{4}\.csv$|\.csv$", "", name)


def _columns(head: bytes) -> set[str]:
    line = head.decode("utf-8-sig", errors="replace").splitlines()[0] if head.strip() else ""
    return {c.strip().strip("﻿").strip().lower() for c in next(csv.reader(io.StringIO(line)), [])}


def _write(upload: UploadedFile, target: Path) -> Path:
    """Into ``target`` once complete; an older file of that name is replaced only then."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{target.name}.part")
    with part.open("wb") as fh:
        for chunk in upload.chunks():
            fh.write(chunk)
    part.replace(target)
    return target


def _merge_industries(upload: UploadedFile, folder: Path) -> Path:
    """An uploaded ``industries.csv`` is merged into the one in use, not put in its place: rows set by hand stay (docs/inputs.md §3.3)."""
    path = folder / industry_file.INDUSTRIES.name
    try:
        text = b"".join(upload.chunks()).decode("utf-8-sig")
        merged, _ = industry_file.merge(industry_file.read(path), industry_file.parse(text))
    except (industry_file.IndustryFileError, UnicodeDecodeError) as exc:
        raise InputFileError(f"{Path(upload.name).name}: not usable as industries: {exc}") from exc
    industry_file.write(path, merged)
    return path


def save(upload: UploadedFile, folder: Path, day: date | None = None) -> tuple[Path, str]:
    """Keep an uploaded list in ``folder``. Returns the file and its kind (``own`` for the user's own list)."""
    name = Path(upload.name).name
    if not name.lower().endswith(".csv"):
        raise InputFileError(f"{name}: not a CSV file")
    if upload.size > MAX_BYTES:
        raise InputFileError(f"{name}: larger than {MAX_BYTES // 2**20} MB")
    head = next(upload.chunks(8192), b"")
    columns = _columns(head)
    if b"\0" in head or not columns - {""}:
        raise InputFileError(f"{name}: not a CSV file")
    if NAMES.match(name):
        kind = kind_of(name)
        if kind == "valuation_assumptions":
            raise InputFileError(f"{name}: valuation settings are uploaded on the Settings page (they are kept in the database)")
        needed = DATED.get(kind) or FIXED[kind]
        if missing := [c for c in needed if c not in columns]:
            raise InputFileError(f"{name}: the name says {KINDS[kind]}, but the columns {', '.join(missing)} are missing")
        if kind == "industries":
            return _merge_industries(upload, folder), kind
        return _write(upload, folder / name), kind
    if set(FIXED["industries"]) <= columns:                 # the industries, whatever the file is called
        return _merge_industries(upload, folder), "industries"
    found = [k for k, needed in DATED.items() if set(needed) <= columns]
    if len(found) == 1:
        day = file_date(Path(name)) or day or date.today()
        return _write(upload, folder / f"{found[0]}_{day:%d_%m_%Y}.csv"), found[0]
    if not found and columns & set(OWN):
        own = re.sub(r"[^\w.-]+", "_", name).lstrip(".")
        if own.lower() in {f"{k}.csv" for k in FIXED} or NAMES.match(own):
            raise InputFileError(f"{name}: has the name of one of the program's files but not its columns")
        return _write(upload, folder / own), "own"
    raise InputFileError(f"{name}: not a list the program reads (columns: {', '.join(sorted(columns))[:200]})")


def in_use(folder: Path) -> list[dict]:
    """Each kind of list with the file in use (the newest), and how many older ones are kept."""
    out = []
    for kind, label in KINDS.items():
        if kind in DATED:
            path = newest_file(folder, kind) if folder.is_dir() else None
            older = sum(1 for p in folder.glob(f"{kind}_*.csv") if p != path and file_date(p)) if path else 0
        else:
            path, older = (folder / f"{kind}.csv"), 0
            path = path if path.exists() else None
        out.append({"kind": kind, "label": label, "path": path, "as_of": file_date(path) if path else None, "older": older})
    return out


def own_lists(folder: Path) -> list[str]:
    """CSV files in ``folder`` that are none of the program's: the user's own lists of companies."""
    return sorted(p.name for p in folder.glob("*.csv") if not NAMES.match(p.name)) if folder.is_dir() else []


def save_filing(upload: UploadedFile, folder: Path) -> Path:
    """An XBRL or inline XBRL file into ``folder``. The import reads it from there; its original is then kept in the database's files."""
    name = re.sub(r"[^\w.-]+", "_", Path(upload.name).name).lstrip(".")
    if Path(name).suffix.lower() not in FILING_SUFFIXES:
        raise InputFileError(f"{upload.name}: not a filing ({', '.join(FILING_SUFFIXES)})")
    if upload.size > MAX_BYTES:
        raise InputFileError(f"{upload.name}: larger than {MAX_BYTES // 2**20} MB")
    head = next(upload.chunks(4096), b"").lstrip()
    if not head.startswith((b"<", b"\xef\xbb\xbf<")):
        raise InputFileError(f"{upload.name}: not an XML or HTML file")
    return _write(upload, folder / name)
