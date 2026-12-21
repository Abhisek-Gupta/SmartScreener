"""The Watchlists tab of the companies page (home): lists of companies kept by name, each with its own extra columns and sort.

The tab finds companies by name (results as one types, figures or not) to add to the open watchlist or a new one. Companies are
also added from a screen's result (ticked, or all of it) and from a company's page. A watchlist is a table in
the database, not the ``Watchlist/`` folder of downloaded filings. The page opens on the watchlist last opened.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_POST

from webapp.analysis import screen
from webapp.analysis.screen import COLUMNS, ScreenError
from webapp.companies.models import Company, Watchlist, WatchlistCompany
from webapp.companies.search import describe, search
from webapp.portal.screen_views import _columns, table_context
from webapp.portal.access import is_owner
from webapp.portal.views import companies_head

LAST = "watchlist"          # the session key of the watchlist last opened


def watchlists(request, pk=None):
    lists = list(Watchlist.objects.all())
    if pk is None:
        last = request.session.get(LAST)
        chosen = next((w for w in lists if w.pk == last), lists[0] if lists else None)
    else:
        chosen = get_object_or_404(Watchlist, pk=pk)
        request.session[LAST] = chosen.pk
    n = request.GET.get("n", "").strip()
    context = {"tab": "watchlists", "watchlists": lists, "w": chosen, "n": n, "here": request.get_full_path(),
               "column_names": sorted(COLUMNS)}
    if n:
        here = reverse("watchlist", args=[chosen.pk]) if chosen else reverse("home")
        found = Paginator(search(n), 20).get_page(request.GET.get("page"))
        link = lambda page: here + "?" + urlencode({"n": n, "page": page})       # noqa: E731
        context |= {"found": found, "rows": describe(list(found.object_list), n),
                    "in_w": set(chosen.companies.filter(pk__in=[c.pk for c in found.object_list]).values_list("pk", flat=True)) if chosen else set(),
                    "prev": link(found.number - 1) if found.has_previous() else "",
                    "next": link(found.number + 1) if found.has_next() else ""}
    if request.htmx:
        return render(request, "portal/_search_results.html", context)
    context |= companies_head()
    if chosen:
        sort = request.GET.get("sort", chosen.sort)
        try:
            result = screen.table(chosen.companies.all(), chosen.columns, sort)
        except ScreenError:                     # a sort by a column that is no longer there
            sort, result = "", screen.table(chosen.companies.all(), chosen.columns, "")
        if "sort" in request.GET and sort != chosen.sort and is_owner(request):     # a visitor's sort is not kept
            Watchlist.objects.filter(pk=chosen.pk).update(sort=sort)
        here = reverse("watchlist", args=[chosen.pk])
        context |= table_context(result, sort or screen.DEFAULT_SORT, lambda **kw: here + "?" + urlencode(kw | ({"n": n} if n else {})))
    return render(request, "portal/watchlists.html", context)


def _back(request, fallback: str):
    to = request.POST.get("next", "")
    if to and url_has_allowed_host_and_scheme(to, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(to)
    return redirect(fallback)


def _make(request, name: str) -> Watchlist | None:
    name = name.strip()
    if not name:
        messages.error(request, "Give the watchlist a name.")
        return None
    try:
        with transaction.atomic():
            return Watchlist.objects.create(name=name)
    except IntegrityError:
        messages.error(request, f"A watchlist named “{name}” exists already.")
        return None


@require_POST
def new(request):
    w = _make(request, request.POST.get("name", ""))
    if w is None:
        return redirect("home")
    messages.success(request, f"Watchlist “{w.name}” made. Find companies to add above it.")
    return redirect("watchlist", pk=w.pk)


@require_POST
def rename(request, pk):
    w = get_object_or_404(Watchlist, pk=pk)
    name = request.POST.get("name", "").strip()
    if not name:
        messages.error(request, "Give a name.")
    elif Watchlist.objects.filter(name=name).exclude(pk=pk).exists():
        messages.error(request, f"A watchlist named “{name}” exists already.")
    else:
        old, w.name = w.name, name
        w.save(update_fields=["name", "changed_at"])
        messages.success(request, f"“{old}” renamed to “{name}”.")
    return redirect("watchlist", pk=pk)


@require_POST
def delete(request, pk):
    w = get_object_or_404(Watchlist, pk=pk)
    w.delete()
    messages.success(request, f"Watchlist “{w.name}” deleted; the companies are not touched.")
    return redirect("home")


@require_POST
def columns(request, pk):
    w = get_object_or_404(Watchlist, pk=pk)
    try:
        w.columns = _columns(request.POST.get("cols", ""))
    except ScreenError as exc:
        messages.error(request, f"Columns not changed: {exc}")
    else:
        w.save(update_fields=["columns", "changed_at"])
    return redirect("watchlist", pk=pk)


@require_POST
def remove(request, pk):
    w = get_object_or_404(Watchlist, pk=pk)
    ids = [int(i) for i in request.POST.getlist("company") if i.isdigit()]
    n, _ = WatchlistCompany.objects.filter(watchlist=w, company__in=ids).delete()
    if n:
        messages.success(request, f"{n} {'company' if n == 1 else 'companies'} taken off “{w.name}”.")
    else:
        messages.error(request, "Tick the companies to take off.")
    return redirect("watchlist", pk=pk)


@require_POST
def add(request):
    """Companies into a watchlist: those ticked, or every one of a search or screen (``all``), into a chosen or a new one."""
    data = request.POST
    if data.get("all"):
        try:
            ids = _everything(data)
        except ScreenError as exc:
            messages.error(request, f"Nothing added: {exc}")
            return _back(request, "home")
    else:
        ids = [int(i) for i in data.getlist("company") if i.isdigit()]
    ids = list(Company.objects.filter(pk__in=ids).values_list("pk", flat=True))
    if not ids:
        messages.error(request, "Tick the companies to add.")
        return _back(request, "home")
    if data.get("watchlist") == "new":
        w = _make(request, data.get("new_name", ""))
    else:
        w = Watchlist.objects.filter(pk=data.get("watchlist") or 0).first()
        if w is None:
            messages.error(request, "Choose a watchlist, or make one.")
    if w is None:
        return _back(request, "home")
    have = set(WatchlistCompany.objects.filter(watchlist=w, company__in=ids).values_list("company", flat=True))
    WatchlistCompany.objects.bulk_create([WatchlistCompany(watchlist=w, company_id=i) for i in ids if i not in have])
    added = len(ids) - len(have)
    messages.success(request, f"{added} added to “{w.name}”" + (f"; {len(have)} were in it already" if have else "") + ".")
    return _back(request, reverse("watchlist", args=[w.pk]))


def _everything(data) -> list[int]:
    """The ids of a whole result: the companies found by name on the Watchlists tab, else those of a screen."""
    name = data.get("n", "").strip()
    if name:
        return list(search(name).values_list("pk", flat=True))
    return [r["company_id"] for r in screen.everything(data.get("q", ""), data.get("basis", "main")).rows]
