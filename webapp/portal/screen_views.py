"""The Screen tab of the companies page: a query, the basis, extra columns and the sort; the result, whose companies can be added to
a watchlist; saved screens. The work is in webapp/analysis/screen.py. Finding companies by name is on the Watchlists tab.
"""

import csv
from itertools import groupby

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_POST

from webapp.analysis import screen
from webapp.analysis.columns import fmt
from webapp.analysis.models import SavedScreen
from webapp.analysis.screen import BASES, COLUMNS, ScreenError
from webapp.companies.models import Watchlist
from webapp.portal.views import companies_head


def _columns(text: str) -> list[str]:
    """Extra columns as typed: names separated by commas or spaces. Unknown names raise, with a suggestion."""
    names = [n.strip().lower() for n in text.replace(",", " ").split() if n.strip()]
    for n in names:
        if n not in COLUMNS:
            raise ScreenError(screen.unknown(n))
    return list(dict.fromkeys(names))


def _params(request, saved: SavedScreen | None) -> dict:
    """What to screen: the address if the form was sent, else the saved screen, else nothing yet."""
    g = request.GET
    if "q" in g or saved is None:
        return {"q": g.get("q", ""), "basis": g.get("basis", "main"), "cols": g.get("cols", ""), "sort": g.get("sort", ""),
                "page": g.get("page", "1"), "ran": "q" in g}
    return {"q": saved.query, "basis": saved.basis, "cols": " ".join(saved.columns), "sort": saved.sort,
            "page": g.get("page", "1"), "ran": True}


def table_context(result, current: str, link) -> dict:
    """Sortable headers and formatted cells of a screen or watchlist table; ``link(sort=…)`` makes an address."""
    heads = []
    for c in result.columns:
        desc = current == f"-{c.name}"
        heads.append({"col": c, "numeric": c.unit != "text", "link": link(sort=c.name if desc else f"-{c.name}"),
                      "mark": " ↓" if desc else " ↑" if current == c.name else ""})
    for r in result.rows:
        r["cells"] = [v if c.unit in ("text", "year") else fmt(v, c.unit) for c, v in zip(result.columns, r["values"])]
    name_desc = current == "-name"
    return {"result": result, "heads": heads, "name_link": link(sort="name" if current == "-name" else "-name") if current in ("name", "-name") else link(sort="name"),
            "name_mark": " ↓" if name_desc else " ↑" if current == "name" else ""}


def _link(p: dict, **change) -> str:
    keep = {k: p[k] for k in ("q", "basis", "cols", "sort")} | change
    return "?" + urlencode({k: v for k, v in keep.items() if v not in ("", None)} | {"q": keep["q"]})


def screen_page(request, pk=None):
    saved = get_object_or_404(SavedScreen, pk=pk) if pk else None
    p = _params(request, saved)
    context = {"p": p, "saved": saved, "screens": SavedScreen.objects.all(), "bases": BASES, "tab": "screen",
               "watchlists": Watchlist.objects.all(), "here": request.get_full_path(),
               "suggest": sorted([[c.name, c.label] for c in COLUMNS.values()]
                                 + [[f, "function: " + {"abs": "absolute value, abs(upside) > 20%"}.get(f, f)] for f in screen.FUNCTIONS]),
               "groups": [(g, list(cols)) for g, cols in groupby(COLUMNS.values(), key=lambda c: c.group)]}
    page = int(p["page"]) if str(p["page"]).isdigit() else 1
    if p["ran"]:
        try:
            result = screen.run(p["q"], p["basis"], _columns(p["cols"]), p["sort"], page)
        except ScreenError as exc:
            context["error"] = str(exc)
        else:
            context |= table_context(result, p["sort"] or screen.DEFAULT_SORT, lambda **kw: _link(p, **kw))
            context |= {"prev": _link(p, page=result.page - 1) if result.page > 1 else "",
                        "next": _link(p, page=result.page + 1) if result.page < result.pages else "",
                        "export": reverse("screen_export") + _link(p)}
    return render(request, "portal/screen.html", context | companies_head())


def export(request):
    g = request.GET
    try:
        result = screen.everything(g.get("q", ""), g.get("basis", "main"), _columns(g.get("cols", "")), g.get("sort", ""))
    except ScreenError as exc:
        return HttpResponse(str(exc), status=400, content_type="text/plain; charset=utf-8")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="screen.csv"'
    w = csv.writer(response)
    w.writerow(["company", "nse_symbol", "bse_code", "basis", *[c.name for c in result.columns]])
    for r in result.rows:
        w.writerow([r["name"], r["nse_symbol"] or "", r["bse_code"] or "", r["basis"],
                    *["" if v is None else v for v in r["values"]]])
    return response


@require_POST
def save(request):
    """Save the screen on the page: under a new name, or over the one open."""
    data, pk = request.POST, request.POST.get("pk")
    try:
        cols = _columns(data.get("cols", ""))
        screen.parse(data.get("q", ""))
        if data.get("basis", "main") not in BASES:
            raise ScreenError("unknown basis")
    except ScreenError as exc:
        messages.error(request, f"Not saved: {exc}")
        return redirect(reverse("screen") + _link({"q": data.get("q", ""), "basis": data.get("basis", "main"),
                                                   "cols": data.get("cols", ""), "sort": data.get("sort", "")}))
    fields = {"query": data.get("q", ""), "basis": data.get("basis", "main"), "columns": cols, "sort": data.get("sort", "")}
    if data.get("action") == "update" and pk:
        s = get_object_or_404(SavedScreen, pk=pk)
        SavedScreen.objects.filter(pk=s.pk).update(**fields)
        s.save(update_fields=["changed_at"])
        messages.success(request, f"Saved “{s.name}”.")
        return redirect("screen_saved", pk=s.pk)
    name = data.get("name", "").strip()
    if not name:
        messages.error(request, "Not saved: give the screen a name.")
        return redirect(reverse("screen") + _link({"q": fields["query"], "basis": fields["basis"], "cols": data.get("cols", ""),
                                                   "sort": fields["sort"]}))
    try:
        with transaction.atomic():                  # a savepoint: the request goes on after a clash of names
            s = SavedScreen.objects.create(name=name, **fields)
    except IntegrityError:
        messages.error(request, f"Not saved: a screen named “{name}” exists already.")
        return redirect(reverse("screen") + _link({"q": fields["query"], "basis": fields["basis"], "cols": data.get("cols", ""),
                                                   "sort": fields["sort"]}))
    messages.success(request, f"Saved as “{s.name}”.")
    return redirect("screen_saved", pk=s.pk)


@require_POST
def rename(request, pk):
    s = get_object_or_404(SavedScreen, pk=pk)
    name = request.POST.get("name", "").strip()
    if not name:
        messages.error(request, "Give a name.")
    elif SavedScreen.objects.filter(name=name).exclude(pk=pk).exists():
        messages.error(request, f"A screen named “{name}” exists already.")
    else:
        old, s.name = s.name, name
        s.save(update_fields=["name", "changed_at"])
        messages.success(request, f"“{old}” renamed to “{name}”.")
    return redirect("screen_saved", pk=pk)


@require_POST
def delete(request, pk):
    s = get_object_or_404(SavedScreen, pk=pk)
    s.delete()
    messages.success(request, f"“{s.name}” deleted.")
    return redirect("screen")
