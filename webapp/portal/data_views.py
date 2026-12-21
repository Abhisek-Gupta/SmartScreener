"""The Data page: the lists of the copy, corporate actions to review, and the filings (docs/portal_design.md §4)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db.models import Count, Max
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from finlib.sources import listing
from finlib.sources.companies import ACTIONS, read_action_rows
from finlib.sources.xbrl import XbrlError
from webapp.analysis import tasks
from webapp.analysis.models import BatchRun
from webapp.analysis.worker import queue
from webapp.companies.models import Company, InputFile
from webapp.filings.models import Filing
from webapp.portal import files
from webapp.portal.forms import FilingFilesForm, ListFilesForm

LOADED_BY_LISTS = set(files.DATED) - {"corporateaction_nse", "corporateaction_bse"} | {"companies", "company_changes", "corporate_actions", "company_aliases", "industries"}
LOADED = {"companies", "company_changes", "corporate_actions", "company_aliases", "industries"}          # the files the database is loaded from


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _lists(folder: Path) -> tuple[list[dict], list[dict]]:
    """The program's lists, with when they were loaded; and the exchanges' files, with whether the newest is merged."""
    rows = files.in_use(folder)
    merged = {}
    if (folder / listing.COMPANIES.name).exists():
        try:
            merged = {x: max((r[f"{x}_as_of"] for r in listing.read_companies(folder / listing.COMPANIES.name) if r[f"{x}_as_of"]),
                             default=None) for x in listing.EXCHANGES}
        except (ValueError, listing.ListingError):
            pass
    for row in rows:
        row["loaded"] = row["merged"] = None
        if row["path"] and row["kind"] in LOADED:
            record = InputFile.objects.filter(sha256=_sha256(row["path"])).order_by("-loaded_at").first()
            row["loaded"] = record.loaded_at if record else False
        elif row["path"] and row["kind"] in ("equity_nse", "equity_bse"):
            row["merged"] = merged.get(row["kind"][-3:]) == row["as_of"]
    own = [r for r in rows if r["kind"] in files.FIXED]
    return own, [r for r in rows if r["kind"] in files.DATED]


def to_review(folder: Path) -> tuple[list, str]:
    """The corporate actions waiting for a factor, and an error if the file cannot be read."""
    path = folder / ACTIONS.name
    if not path.exists():
        return [], ""
    try:
        return [a for a in read_action_rows(path) if a.status == "review" and a.factor is None], ""
    except XbrlError as exc:
        return [], str(exc)


def industry_coverage() -> dict:
    """How many listed companies have an industry, and the newest date of the file's rows."""
    listed = Company.objects.filter(status="active")
    return {"with": listed.exclude(industry=None).count(), "total": listed.count(),
            "as_of": listed.aggregate(d=Max("industry_as_of"))["d"]}


def data(request):
    folder = settings.INPUT_DIR
    lists, exchange_files = _lists(folder)
    review, review_error = to_review(folder)
    uploaded = settings.WATCHLIST_DIR / "uploaded"
    filings = dict(Filing.objects.values_list("status").annotate(n=Count("pk")))
    return render(request, "portal/data.html", {
        "folder": folder, "lists": lists, "exchange_files": exchange_files, "list_form": ListFilesForm(),
        "review": review, "review_error": review_error,
        "filings": filings, "with_filings": Filing.objects.filter(status="imported").values("company").distinct().count(),
        "archive": settings.ARCHIVE_DIR, "uploaded": uploaded, "filing_form": FilingFilesForm(),
        "industries": industry_coverage()})


def _queued(request, kind: str, request_data: dict | None = None, what: str = ""):
    run = queue(kind, request_data)
    messages.success(request, f"{what}job {run.pk}: {run.get_kind_display().lower()}")
    return redirect("job", pk=run.pk)


@require_POST
def upload_lists(request):
    """Keep the files, then load what they change: corporate actions are first combined from the exchanges' files."""
    form = ListFilesForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "; ".join(" ".join(e) for e in form.errors.values()))
        return redirect("data")
    folder, kinds = settings.INPUT_DIR, set()
    for upload in form.cleaned_data["files"]:
        try:
            path, kind = files.save(upload, folder, form.cleaned_data["day"])
        except files.InputFileError as exc:
            messages.error(request, str(exc))
            continue
        kinds.add(kind)
        what = "your own list of companies" if kind == "own" else files.KINDS[kind]
        messages.success(request, f"{upload.name}: kept as {path.name} ({what})")
    if kinds & {"corporateaction_nse", "corporateaction_bse"}:
        return _queued(request, "load_actions", what="Loading in ")
    if kinds & LOADED_BY_LISTS:
        return _queued(request, "load_lists", what="Loading in ")
    return redirect("data")


@require_POST
def decide_actions(request):
    """Factors typed for corporate actions under review: written into corporate_actions.csv, then the lists loaded again."""
    factors, bad = {}, []
    for name, value in request.POST.items():
        if not name.startswith("factor|") or not value.strip():
            continue
        try:
            _, symbol, day, kind = name.split("|", 3)
            factors[(symbol, day, kind)] = float(value.replace(",", "."))
        except ValueError:
            bad.append(value)
    if bad:
        messages.error(request, f"not a number: {', '.join(bad)}; nothing was saved")
        return redirect("data")
    if not factors:
        messages.info(request, "no factor was filled in")
        return redirect("data")
    try:
        changed = tasks.decide_actions(factors, settings.INPUT_DIR)
    except (tasks.TaskError, XbrlError) as exc:
        messages.error(request, str(exc))
        return redirect("data")
    return _queued(request, "load_lists", what=f"{changed} corporate actions decided; loading in ")


@require_POST
def upload_filings(request):
    """Filings by hand (NSE's, for companies BSE does not have): into Watchlist/uploaded/, then imported."""
    form = FilingFilesForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "; ".join(" ".join(e) for e in form.errors.values()))
        return redirect("data")
    folder, kept = settings.WATCHLIST_DIR / "uploaded", 0
    for upload in form.cleaned_data["files"]:
        try:
            files.save_filing(upload, folder)
            kept += 1
        except files.InputFileError as exc:
            messages.error(request, str(exc))
    if not kept:
        return redirect("data")
    return _queued(request, "import", {"folder": str(folder)}, what=f"{kept} {'filing' if kept == 1 else 'filings'} kept; ")

