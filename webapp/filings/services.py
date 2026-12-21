"""Shared filings into the database, and the way back: the merged series of a company.

``finlib`` reads and checks the files. Which filing wins for a year is decided when a series is loaded, so the tables keep
what each filing says.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import logging
import pickle
import zlib
from dataclasses import replace
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import Q
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from finlib.sources import companies as lib
from finlib.sources.batch import BatchReport, checks_of, filing_bytes, filing_name, import_version, is_filing, resolve_all
from finlib.sources.xbrl import XbrlDocument, XbrlError, parse
from finlib.sources.xbrl_map import MappedFiling, map_document
from finlib.statements import StatementData
from finlib.taxonomy import Basis
from finlib.taxonomy import Statement as St
from finlib.timeseries import CompanySeries, merge
from webapp.analysis.jobs import check, job, lock
from webapp.analysis.models import BatchItem, BatchRun
from webapp.companies.models import Company, CompanyChange
from webapp.filings.models import BASES, Correction, Filing, LineItem, Statement, ValidationCheck, filing_path

log = logging.getLogger(__name__)
TYPE_RANK = ("nbfc", "insurer", "bank")     # a company that filed as several is the last of them
CODES = {"symbol": "nse_symbol", "bse_code": "bse_code", "isin": "isin", "cin": "cin"}     # finlib → column


# --------------------------------------------------------------------------- which company

def company_table() -> tuple[lib.CompanyTable, dict[int, Company]]:
    """The matching rules of finlib on the companies of the database, and the way from its companies to ours.

    A present code beats an old one, and a listed company one that is gone. Codes learned from filings come last.
    """
    companies = list(Company.objects.order_by("-status", "pk"))                 # not_listed first, so listed ones win
    owner: dict[tuple[str, str], int] = {(kind, v): c.pk for c in companies for kind, column in CODES.items() if (v := getattr(c, column))}
    kinds = {column: kind for kind, column in CODES.items()}
    names: dict[int, dict[str, str]] = {c.pk: {lib.normal_name(c.name): c.name} for c in companies}
    learned = []
    for pk, kind, old, new, source in CompanyChange.objects.order_by("effective_on", "pk").values_list(
            "company_id", "kind", "old_value", "new_value", "source"):
        if kind == "industry":                                          # a history of the industry, no code of the company
            continue
        if kind == "name":
            for name in filter(None, (old, new)):
                names[pk].setdefault(lib.normal_name(name), name)
        elif source == "filing":
            learned.append((pk, kinds[kind], old))
        else:
            owner.setdefault((kinds[kind], old), pk)
    ids: dict[int, dict[str, set[str]]] = {}
    for (kind, value), pk in owner.items():
        ids.setdefault(pk, {}).setdefault(kind, set()).add(value)
    table, back, ours = lib.CompanyTable(), {}, {}
    for c in companies:
        one = lib.Company(str(c), c.name, c.face_value, ids.get(c.pk, {}))          # the label, for messages
        table.add(one, [n for n in names[c.pk].values() if n != c.name])
        back[id(one)], ours[c.pk] = c, one
    for pk, kind, value in learned:
        table.learn(ours[pk], {kind: value})
    return table, back


def remember(company: Company) -> None:
    """Keep the codes that the company's filings state and no list has, above all the CIN. The newest filing gives the present CIN."""
    stated = list(company.filings.filter(status="imported").order_by("-period_end", "-pk").values_list("identifiers", flat=True))
    cin = next((i["cin"] for i in stated if i.get("cin")), None)
    if cin and cin != company.cin and not Company.objects.filter(cin=cin).exclude(pk=company.pk).exists():
        if company.cin:
            stated.append({"cin": company.cin})
        company.cin = cin
        company.save(update_fields=["cin"])
    for kind, column in CODES.items():
        for value in {i[kind] for i in stated if i.get(kind)} - {getattr(company, column)}:
            if not CompanyChange.objects.filter(kind=column, old_value=value).exists() and not Company.objects.filter(**{column: value}).exists():
                CompanyChange.objects.create(company=company, kind=column, old_value=value, new_value=getattr(company, column) or "", source="filing")


def classify(company: Company) -> None:
    """The company type is that of the template of its latest year's filings (D7, 2026-12-17; before, #43 flagged a company that
    ever filed as a financial one). Of several financial templates in that year the last of TYPE_RANK wins; with only the ordinary
    one the type goes back to "unknown". "Non-financial", which only the admin sets, is left alone; earlier financial years are
    named on the company's pages (:func:`financial_years`)."""
    if Company.objects.filter(pk=company.pk, company_type="non_financial").exists():
        return
    rows = list(company.filings.filter(Q(status="imported") | Q(status="refused", company_type__gt=""), period_end__isnull=False)
                .values_list("period_end", "company_type"))
    if not rows:
        return
    latest = max(p for p, _ in rows)
    types = {t for p, t in rows if p == latest and t in TYPE_RANK}
    Company.objects.filter(pk=company.pk).update(company_type=max(types, key=TYPE_RANK.index) if types else "unknown")


def financial_years(company: Company) -> dict[str, list[int]]:
    """Fiscal years filed in a financial template, by type, when the company is not (or no longer) taken as financial."""
    if company.company_type in TYPE_RANK:
        return {}
    out: dict[str, set[int]] = {}
    for end, kind in company.filings.filter(company_type__in=TYPE_RANK, period_end__isnull=False).values_list("period_end", "company_type"):
        out.setdefault(kind, set()).add(end.year)            # fiscal year: the calendar year of the period end
    return {k: sorted(v) for k, v in out.items()}


# --------------------------------------------------------------------------- into the database

def in_archive(path: Path) -> str:
    """The path of a file in the archive, relative to it; empty for a file elsewhere."""
    try:
        return str(path.resolve().relative_to(Path(settings.ARCHIVE_DIR).resolve()))
    except ValueError:
        return ""


def _refer_to_archive(filing: Filing, name: str) -> None:
    """Let ``filing`` refer to its file in the archive, and remove its copy in the media folder (#57: no second copy)."""
    media = filing.file.name
    filing.archive_name, filing.file.name = name, ""
    filing.save(update_fields=["archive_name", "file"])
    if media:
        default_storage.delete(media)


def add_file(path: Path) -> tuple[Filing, bool]:
    """Keep a file as a filing. The same content is kept once; the second value says whether it is new.

    A file in the archive is referred to where it is; any other file is copied, compressed, into the media folder.
    """
    content = filing_bytes(path)                            # the filing as filed: a .gz download is the same filing
    sha = hashlib.sha256(content).hexdigest()
    archived = in_archive(path)
    if old := Filing.objects.filter(sha256=sha).first():
        if archived and old.archive_name != archived and not ((p := old.archived()) and p.exists()):
            _refer_to_archive(old, archived)                # stored before, or its folder was renamed: the same content
        return old, False
    name = filing_name(path)
    filing = Filing(name=name, sha256=sha)
    if archived:
        filing.archive_name = archived
        filing.save()
        return filing, True
    filing.file.name = filing_path(filing, name)
    if default_storage.exists(filing.file.name):            # kept before; its row was deleted since
        filing.original()
    else:
        filing.file.name = default_storage.save(filing.file.name, ContentFile(gzip.compress(content, mtime=0)))
    filing.save()
    return filing, True


def _read(filing: Filing) -> MappedFiling:
    mapped = map_document(parse(filing.original()))
    mapped.doc.facts, mapped.unmapped = [], []              # not stored; keeps large runs small
    return mapped


@transaction.atomic
def _store(filing: Filing, mapped: MappedFiling, company: Company) -> None:
    doc = mapped.doc
    assert doc.basis is not None and doc.period_end is not None
    filing.statements.all().delete()
    filing.checks.all().delete()
    for st, data in mapped.statements.items():
        row = Statement.objects.create(filing=filing, statement=st.value, years=[int(y) for y in data.years], step=float(data.step))
        LineItem.objects.bulk_create(
            LineItem(statement=row, field=name, fiscal_year=int(fy), value=float(value), source_ref=data.refs.get(name, {}).get(fy, ""),
                     flags=list(data.flags.get(name, {}).get(fy, ())))
            for name, by_year in data.values.items() for fy, value in by_year.items())
    ValidationCheck.objects.bulk_create(
        ValidationCheck(filing=filing, name=c.name, fiscal_year=int(c.year), expected=c.expected, actual=c.actual, tolerance=float(c.tolerance),
                        severity=c.severity, passed=None if c.passed is None else bool(c.passed), detail=c.detail)
        for c in checks_of(mapped))
    filing.company, filing.basis, filing.kind, filing.period_end = company, doc.basis.value, doc.kind, doc.period_end
    filing.taxonomy, filing.warnings, filing.identifiers = doc.taxonomy, mapped.warnings, doc.identifiers
    filing.status, filing.message, filing.import_version, filing.imported_at = "imported", "", import_version(), timezone.now()
    filing.save()


def import_folder(folder: Path | list[Path], force: bool = False, started_from: str = "command", parent: BatchRun | None = None
                  ) -> tuple[BatchRun | None, dict[str, int]]:
    """Add every filing (.xml, inline .html, also .gz) below the folder (or folders) and read all that are new, were not matched, or were read by older rules.

    Returns the job (None if there was nothing to do) and how many files were new, known or the same twice. Holds the job lock throughout.
    """
    from webapp.analysis.rules import apply as apply_rules      # the checks' tolerance is a rule; analysis imports this module
    apply_rules()
    with lock():
        return _import_folder(folder, force, started_from, parent)


def _import_folder(folder: Path | list[Path], force: bool, started_from: str, parent: BatchRun | None) -> tuple[BatchRun | None, dict[str, int]]:
    """:func:`import_folder`, with the lock held."""
    count = {"new": 0, "known": 0, "twice": 0}
    seen = set()
    folders = folder if isinstance(folder, list) else [folder]
    for path in sorted(p for f in folders if f.is_dir() for p in f.rglob("*") if is_filing(p)):
        try:
            filing, new = add_file(path)
        except (OSError, EOFError, zlib.error) as exc:      # a damaged .gz: the others are imported
            log.warning("%s is not taken in: %s", path, exc)
            count["damaged"] = count.get("damaged", 0) + 1
            continue
        count["twice" if filing.pk in seen else "new" if new else "known"] += 1
        seen.add(filing.pk)
    version = import_version()
    filings = Filing.objects.order_by("pk")
    todo = [f for f in filings if force or f.status in ("pending", "unmatched") or f.import_version != version]
    if not todo:
        return None, count

    with job("import", scope={"folder": ", ".join(str(f) for f in folders)}, force=force, total=len(todo), skipped=filings.count() - len(todo),
             started_from=started_from, parent=parent) as run:
        items = {f.pk: BatchItem(batch_run=run, filing=f) for f in todo}

        def finish(filing: Filing, status: str, message: str = "") -> None:
            if status != "imported":
                Filing.objects.filter(pk=filing.pk).update(status=status, message=message, import_version=version)
            item = items[filing.pk]
            item.company, item.status, item.message, item.finished_at = filing.company, "done" if status == "imported" else "failed", message, timezone.now()
            item.save()

        by_key, pending = {str(f.pk): f for f in todo}, {}
        packed: dict[str, bytes] = {}                               # the figures, 48 KB a filing unless packed, while all wait to be matched
        financial: dict[str, tuple[Path, MappedFiling]] = {}        # refused, but their company gets the warning
        why: dict[str, str] = {}
        for key, filing in by_key.items():
            check(run)
            try:
                mapped = _read(filing)
                packed[key], mapped.statements = zlib.compress(pickle.dumps(mapped.statements), 1), {}
                pending[key] = (Path(key), mapped)
            except XbrlError as exc:
                if exc.document:
                    financial[key], why[key] = (Path(key), MappedFiling(exc.document, {})), str(exc)
                else:
                    finish(filing, "refused", str(exc))
            except Exception as exc:  # noqa: BLE001 — one odd file must not stop an overnight run
                log.exception("filing %s could not be read", filing)
                finish(filing, "failed", f"unexpected {type(exc).__name__}: {exc}")
        table, back = company_table()
        report = BatchReport()
        touched = {}
        for key, found in resolve_all(pending, table, report).items():
            check(run)
            filing, company = by_key[key], back[id(found)]
            try:
                _store(filing, replace(pending[key][1], statements=pickle.loads(zlib.decompress(packed.pop(key)))), company)
            except Exception as exc:  # noqa: BLE001
                log.exception("filing %s could not be stored", filing)
                finish(filing, "failed", f"unexpected {type(exc).__name__}: {exc}")
                continue
            touched[company.pk] = company
            Filing.objects.filter(pk=filing.pk).update(company_type=pending[key][1].doc.company_type or "")
            finish(filing, "imported")
        for key, reason in report.refused.items():
            finish(by_key[key], "unmatched", reason)
        unknown = BatchReport()
        for key, found in resolve_all(financial, table, unknown).items():
            check(run)
            filing, company, doc = by_key[key], back[id(found)], financial[key][1].doc
            filing.company, filing.basis, filing.period_end = company, doc.basis.value if doc.basis else "", doc.period_end
            filing.identifiers, filing.company_type = doc.identifiers, doc.company_type or ""
            filing.save(update_fields=["company", "basis", "period_end", "identifiers", "company_type"])
            touched[company.pk] = company
            finish(filing, "refused", why[key])
        for key, reason in unknown.refused.items():                 # tried again on every import, until a list has the company
            finish(by_key[key], "unmatched", f"{reason}; {why[key]}")
        for company in touched.values():
            remember(company)
            classify(company)
        run.done, run.failed = (run.items.filter(status=s).count() for s in ("done", "failed"))
        run.save()
    return run, count


# --------------------------------------------------------------------------- into the download folders

def filings_to_archive(root: Path | None = None) -> dict[str, int]:
    """The stored originals of downloaded filings (in the media folder) moved into the archive, ``<Security Id>_<code>/``, where
    the archive lacks them; the filing then refers to the archive (#57). A media copy is removed only once the archive's file
    reads back the same filing. A downloader then does not fetch them again."""
    from finlib.sources import archive as bse
    root = Path(root or settings.ARCHIVE_DIR)
    count = {"moved": 0, "had": 0}
    folders: dict[str, tuple[Path, dict]] = {}
    rows = (Filing.objects.filter(archive_name="", company__bse_code__isnull=False).exclude(company__bse_code="").exclude(file="")
            .select_related("company").order_by("pk"))
    for f in rows.iterator():
        m = bse.STORED_RE.match(f.name)
        if not m or not f.company.bse_id:
            continue
        code = f.company.bse_code
        if code not in folders:
            folder = bse.company_folder(root, bse.ArchiveCompany(code, f.company.bse_id))
            folders[code] = folder, bse.held(folder)
        folder, have = folders[code]
        key = (m.group(1), bse.filing_id(m.group(3)))
        dest = have.get(key)
        if dest is None:                                    # the stored copy is the compressed file the download keeps
            dest = folder / f"{f.name}.gz"
            folder.mkdir(parents=True, exist_ok=True)
            with f.file.open("rb") as src:
                tmp = dest.with_name(dest.name + ".part")
                tmp.write_bytes(src.read())
                os.replace(tmp, dest)
            have[key] = dest
            count["moved"] += 1
        else:
            count["had"] += 1
        if hashlib.sha256(filing_bytes(dest)).hexdigest() == f.sha256:
            _refer_to_archive(f, in_archive(dest))
    return count


# --------------------------------------------------------------------------- and back

def _mapped(filing: Filing) -> MappedFiling:
    """What the importer produced, without the facts."""
    doc = XbrlDocument("", filing.taxonomy, filing.kind, [], basis=Basis(filing.basis), period_end=filing.period_end)
    statements = {}
    for row in sorted(filing.statements.all(), key=lambda s: s.pk):
        data = StatementData(St(row.statement), row.years, None, row.step, {})
        for item in sorted(row.items.all(), key=lambda i: i.pk):
            data.values.setdefault(item.field, {})[item.fiscal_year] = item.value
            data.refs.setdefault(item.field, {})[item.fiscal_year] = item.source_ref
            if item.flags:
                data.flags.setdefault(item.field, {})[item.fiscal_year] = tuple(item.flags)
        statements[data.statement] = data
    return MappedFiling(doc, statements)


def load_series(company: Company, basis: str) -> tuple[CompanySeries, dict[str, Filing]]:
    """The merged series of the filings, and the filings by the name used in it."""
    filings: dict[str, Filing] = {}
    for f in company.filings.filter(basis=basis, status="imported").order_by("pk").prefetch_related("statements__items"):
        filings[f.name if f.name not in filings else f"{f.name} (#{f.pk})"] = f
    years = {y for f in filings.values() for st in f.statements.all() for y in st.years}
    corrections = corrections_of(company, basis)
    overrides = {(c.field, c.fiscal_year): c.value for c in corrections if c.fiscal_year in years}
    series = merge(str(company), Basis(basis), [(name, _mapped(f)) for name, f in filings.items()], overrides=overrides)
    series.files = {name: f.sha256 for name, f in filings.items()}
    series.warnings += [f"the correction of {c.field} for FY{c.fiscal_year} is not used: no filing has that year"
                        for c in corrections if c.fiscal_year not in years]
    return series, filings


def corrections_of(company: Company, basis: str) -> list[Correction]:
    """The admin's values in force for one basis. They win over the filings' (flag ``user``); the filed values stay
    in their line items. A year that no filing has is not made up by a correction."""
    return list(Correction.objects.filter(company=company, basis=basis, removed_at__isnull=True).order_by("fiscal_year", "field"))


class CorrectionError(ValueError):
    """A correction that cannot be made: unknown field, no note, no such correction."""


def revalue(company: Company) -> str:
    """D8: after a correction the company's default value is made again at once, at the stored price. Says what happened."""
    from webapp.analysis.models import ValuationRun
    from webapp.analysis.valuation import NotValued, value

    try:
        value(company, fetch=False)
    except NotValued as exc:
        ValuationRun.objects.filter(company=company, kind="default", is_current=True).delete()
        return f"no default value: {exc}"
    except Exception as exc:  # noqa: BLE001 — the correction stands; the next valuation job tries again
        log.exception("%s could not be valued after a correction", company)
        return f"not valued again ({type(exc).__name__}: {exc}); the next valuation job tries again"
    return "valued again"


def correct(company: Company, basis: str, field: str, fiscal_year: int, value: float, note: str) -> tuple[Correction, str, str]:
    """Set the admin's value of one figure, in place of any earlier correction of it, calculate the company again and make its
    default value again (D8). Returns the correction, the outcome of the calculation and what became of the value. The old
    correction is kept, marked removed."""
    from finlib.taxonomy import FIELDS_BY_NAME
    from webapp.analysis.services import calculate

    note = note.strip()
    if field not in FIELDS_BY_NAME:
        raise CorrectionError(f"unknown field {field!r}")
    if basis not in dict(BASES):
        raise CorrectionError(f"unknown basis {basis!r}")
    if not note:
        raise CorrectionError("say where the value is from")
    with transaction.atomic():
        Correction.objects.filter(company=company, basis=basis, field=field, fiscal_year=fiscal_year,
                                  removed_at__isnull=True).update(removed_at=timezone.now())
        made = Correction.objects.create(company=company, basis=basis, field=field, fiscal_year=fiscal_year, value=value, note=note[:300])
    outcome = calculate(company)
    return made, outcome, revalue(company)


def remove_correction(correction: Correction) -> tuple[str, str]:
    """Go back to the filed value; the row stays, marked removed. Returns the outcome of the calculation and of the value."""
    from webapp.analysis.services import calculate

    if correction.removed_at is not None:
        raise CorrectionError("already removed")
    correction.removed_at = timezone.now()
    correction.save(update_fields=["removed_at"])
    outcome = calculate(correction.company)
    return outcome, revalue(correction.company)
