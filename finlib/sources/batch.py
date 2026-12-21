"""Import every XBRL file of a folder, one merged table per company and basis.

A bad file is reported and the run goes on. A company is processed again only if its set of files
(by sha256) or the importer's own code has changed, so an interrupted or repeated run is cheap.
Local files only; nothing is downloaded.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from finlib.ratios import compute_ratios, reported_figures
from finlib.sources.companies import Company, CompanyTable, UnknownCompanyError
from finlib.sources.xbrl import XbrlError, parse
from finlib.sources.xbrl_map import MappedFiling, map_document
from finlib.taxonomy import Basis, Statement
from finlib.timeseries import CompanySeries, main_series, merge
from finlib.validate import Check, validate

STATE_FILE = "import_state.json"


def load(path: Path, basis: Basis | None = None) -> MappedFiling:
    return map_document(parse(filing_bytes(path), basis))


def checks_of(filing: MappedFiling) -> list[Check]:
    return validate(*(filing.statements.get(s) for s in (Statement.PL, Statement.BS, Statement.CF)))


def company_folder(out_dir: Path, key: str) -> Path:
    """Everything about one company: its tables, and its saved valuations in ``valuation_<KEY>``."""
    return out_dir / re.sub(r"[^A-Za-z0-9&_-]+", "_", key)


Actions = dict[str, list[tuple[date, float]]]


def load_company(out_dir: Path, key: str, basis: Basis | None = None) -> CompanySeries:
    """The merged series of one company, from the files that the last folder import assigned to it.

    Without ``basis``: consolidated, or standalone for a company that files nothing else.
    """
    try:
        state = json.loads((out_dir / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise XbrlError(f"no import found in {out_dir}; run python -m finlib.sources --folder … --csv-dir {out_dir}") from exc
    series: dict[Basis, CompanySeries] = {}
    for b in [basis] if basis else list(Basis):
        members = state["groups"].get(f"{key}/{b.value}", {}).get("files", [])
        paths = sorted(Path(state["files"][sha]["file"]) for sha in members)
        missing = [str(p) for p in paths if not p.exists()]
        if missing:
            raise XbrlError(f"{key}: source files are gone ({', '.join(missing)}); run the import again")
        if paths:
            series[b] = merge(key, b, [(filing_name(p), load(p, b)) for p in paths])
            series[b].files = {filing_name(p): hashlib.sha256(filing_bytes(p)).hexdigest() for p in paths}
    found = main_series(series)
    if found is None:
        known = sorted({g.rsplit("/", 1)[0] for g in state["groups"]})
        raise XbrlError(f"{key} is not among the imported companies: {', '.join(known)}")
    return found


def failed_checks(out_dir: Path, series: CompanySeries) -> int:
    """Accounting checks of severity *error* not passed in the files the series uses, counted as the database counts them."""
    state = json.loads((out_dir / STATE_FILE).read_text(encoding="utf-8"))
    paths = {filing_name(Path(f["file"])): Path(f["file"]) for f in state["files"].values()}
    used = sorted({src.file for src in series.sources.values()})
    return sum(1 for name in used if name in paths for c in checks_of(load(paths[name], series.basis))
               if c.severity == "error" and c.passed is False)


def ratio_table(series: CompanySeries, face_value: float | None = None,
                actions: list[tuple[date, float]] | None = None) -> pd.DataFrame:
    """Ratios, then reported profit and EPS as a last section of their own (decision #22)."""
    ratios = compute_ratios(series.fin, face_value=face_value, originals=series.originals, breaks=series.breaks,
                            actions=series.actions_by_year(actions or []))
    ratios["growth_unchecked"] = [y in series.unchecked_growth for y in ratios.index]
    ratios["expense_split_changed"] = [y in series.reclassified for y in ratios.index]
    out = pd.concat([ratios, reported_figures(series.fin)], axis=1)
    out.attrs = ratios.attrs
    return out


@dataclass
class FileReport:
    file: str
    company: str = ""
    basis: str = ""
    year: int = 0
    kind: str = ""
    absent: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    identifiers: dict[str, str] = field(default_factory=dict)


@dataclass
class BatchReport:
    imported: list[FileReport] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    skipped: int = 0                                    # files of companies with nothing new
    duplicates: list[str] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    outdated: list[str] = field(default_factory=list)   # tables whose source files are gone
    notes: list[str] = field(default_factory=list)      # splits, bonus issues and other changes of share capital

    @property
    def exit_code(self) -> int:
        return 2 if self.refused else 1 if any(f.failed for f in self.imported) else 0


def _hash_code(*names: str) -> str:
    root = Path(__file__).parent.parent
    return hashlib.sha256(b"".join((root / f"{n}.py").read_bytes() for n in names)).hexdigest()


FILING_SUFFIXES = (".xml", ".html", ".htm", ".xhtml")          # XBRL instances and inline XBRL pages
NOT_IMPORT_CODE = {"fetch", "actions", "__main__"}                # changes there do not change what an import gives


def is_filing(path: Path) -> bool:
    """An XBRL instance or inline XBRL page, also compressed (``.xml.gz``, as the BSE download keeps them)."""
    name = path.name.lower()
    name = name[:-3] if name.endswith(".gz") else name
    return Path(name).suffix in FILING_SUFFIXES and path.is_file()


def filing_name(path: Path) -> str:
    """The name of a filing: that of the file, without ``.gz``."""
    return path.name[:-3] if path.name.lower().endswith(".gz") else path.name


def filing_bytes(path: Path) -> bytes:
    """The filing as it was filed, decompressed if the file is ``.gz``."""
    data = path.read_bytes()
    return gzip.decompress(data) if path.name.lower().endswith(".gz") else data


def code_version() -> str:
    """Hash of the importer's code, so that a changed rule is applied to files already imported."""
    sources = sorted(p.stem for p in Path(__file__).parent.glob("*.py") if p.stem not in NOT_IMPORT_CODE)
    return _hash_code(*(f"sources/{n}" for n in sources), "taxonomy", "statements", "validate", "timeseries", "ratios", "type_ratios", "shares")


def import_version() -> str:
    """Hash of the code that reads one filing."""
    return _hash_code("sources/xbrl", "sources/ixbrl", "sources/xbrl_map", "taxonomy", "statements", "validate")


def rules_version() -> str:
    """Hash of the code that makes ratios from filings already read."""
    return _hash_code("sources/batch", "taxonomy", "timeseries", "shares", "ratios", "type_ratios")


def _read_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return state if state.get("code") == code_version() else {"code": code_version(), "files": {}, "groups": {}}


def resolve_all(pending: dict[str, tuple[Path, MappedFiling]], table: CompanyTable,
                report: BatchReport) -> dict[str, Company]:
    """Identifiers first, then names: one filing may teach an identifier that others need."""
    found: dict[str, Company] = {}
    left = dict(pending)
    by_name = False
    while left:
        progress = False
        for sha, (path, filing) in list(left.items()):
            try:
                found[sha] = table.resolve(filing.doc, by_name)
                progress = True
            except UnknownCompanyError as exc:
                if by_name:
                    report.refused[str(path)] = str(exc)
                continue
            except XbrlError as exc:
                report.refused[str(path)] = str(exc)
            del left[sha]
        if not progress and by_name:
            break
        by_name = by_name or not progress
    for path, _ in (pending[s] for s in found):
        report.refused.pop(str(path), None)
    return found


def run_folder(folder: Path, out_dir: Path, table: CompanyTable, basis: Basis | None = None,
               actions: Actions | None = None) -> BatchReport:
    out_dir.mkdir(parents=True, exist_ok=True)
    state = _read_state(out_dir / STATE_FILE)
    report = BatchReport()

    paths: dict[str, Path] = {}
    for path in sorted(p for p in folder.rglob("*") if is_filing(p)):
        sha = hashlib.sha256(filing_bytes(path)).hexdigest()
        if sha in paths:
            report.duplicates.append(str(path))
        else:
            paths[sha] = path

    def read(sha: str) -> MappedFiling | None:
        try:
            filing = load(paths[sha], basis)
        except XbrlError as exc:
            report.refused[str(paths[sha])] = str(exc)
            return None
        except Exception as exc:  # noqa: BLE001 — one odd file must not stop an overnight run
            report.refused[str(paths[sha])] = f"unexpected {type(exc).__name__}: {exc}"
            return None
        filing.doc.facts, filing.unmapped = [], []          # not needed below; keeps large runs small
        return filing

    companies = {c.key: c for c in table.companies}
    # Files seen before: company known. New files: read and resolve.
    groups: dict[tuple[str, str], dict[str, MappedFiling | None]] = {}
    for sha in paths:
        old = state["files"].get(sha)
        if old:
            old["file"] = str(paths[sha])                   # the file or its folder may have been renamed
            groups.setdefault((old["company"], old["basis"]), {})[sha] = None
            if company := companies.get(old["company"]):
                table.learn(company, old["identifiers"])
    pending = {sha: (paths[sha], f) for sha in paths if sha not in state["files"] and (f := read(sha))}
    for sha, company in resolve_all(pending, table, report).items():
        filing = pending[sha][1]
        assert filing.doc.basis is not None
        groups.setdefault((company.key, filing.doc.basis.value), {})[sha] = filing

    # A replaced or deleted file can leave tables behind that nothing updates any more.
    for group in state["groups"]:
        if tuple(group.rsplit("/", 1)) not in groups and not any(
                Path(state["files"][s]["file"]).exists() for s in state["groups"][group]["files"] if s in state["files"]):
            report.outdated.append(group)

    for (key, basis_name), members in sorted(groups.items()):
        home = company_folder(out_dir, key)
        stem = f"{home.name}_{basis_name}"
        targets = [home / f"{stem}.csv", home / f"{stem}_ratios.csv"]
        group = f"{key}/{basis_name}"
        own_actions = sorted((actions or {}).get(key, []))
        stated = [[str(day), factor] for day, factor in own_actions]
        old_group = state["groups"].get(group, {})
        if old_group.get("files") == sorted(members) and old_group.get("actions") == stated and all(t.exists() for t in targets):
            report.skipped += len(members)
            continue
        filings = {sha: f or read(sha) for sha, f in members.items()}
        usable = {sha: f for sha, f in sorted(filings.items(), key=lambda kv: paths[kv[0]]) if f}
        if not usable:
            continue
        try:
            series = merge(key, Basis(basis_name), [(filing_name(paths[s]), f) for s, f in usable.items()])
            ratios = ratio_table(series, companies[key].face_value if key in companies else None, own_actions)
        except Exception as exc:  # noqa: BLE001
            for s in usable:
                report.refused[str(paths[s])] = f"{group} could not be merged: {type(exc).__name__}: {exc}"
            continue
        home.mkdir(exist_ok=True)
        series.fin.T.to_csv(targets[0], index_label="field")
        ratios.T.to_csv(targets[1], index_label="ratio")
        report.written += [str(t) for t in targets]
        report.notes += [f"{key} {basis_name} {note}" for note in ratios.attrs["share_notes"]]
        for sha, filing in usable.items():
            assert filing.doc.period_end is not None
            entry = FileReport(
                str(paths[sha]), key, basis_name, filing.doc.period_end.year, filing.doc.kind,
                [s.value for s in filing.absent],
                [f"FY{c.year} {c.name}: {c.expected} ≠ {c.actual}" for c in checks_of(filing)
                 if c.passed is False and c.severity == "error"],
                filing.warnings, filing.doc.identifiers)
            state["files"][sha] = asdict(entry)
            report.imported.append(entry)
        state["groups"][group] = {
            "files": sorted(usable), "actions": stated, "share_notes": ratios.attrs["share_notes"], "revenue_basis": ratios.attrs["revenue_basis"],
            "breaks": sorted(f"{st.value} FY{y}" for st, y in series.breaks), "warnings": series.warnings,
            "sources": {f"{st.value} FY{y}": src.file for (st, y), src in sorted(series.sources.items())},
            "replaced": [asdict(r) for r in series.replaced],
        }
        _write_state(out_dir / STATE_FILE, state)          # after each company: a stop loses nothing
    _write_state(out_dir / STATE_FILE, state)
    return report


def _write_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


__all__ = ["BatchReport", "FileReport", "checks_of", "company_folder", "import_version", "filing_bytes", "filing_name", "is_filing", "load", "load_company", "ratio_table", "resolve_all",
           "rules_version", "run_folder"]
