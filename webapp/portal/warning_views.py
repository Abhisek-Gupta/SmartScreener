"""The owner's list of what is wrong or missing in the filed data, all companies (webapp/analysis/data_warnings.py)."""

from collections import Counter

from django.core.paginator import Paginator
from django.shortcuts import render

from webapp.analysis.data_warnings import KINDS, all_warnings
from webapp.companies.search import _keys


def data_warnings(request):
    found = all_warnings()
    counts = Counter(w.kind for w in found)
    kind = request.GET.get("kind") if request.GET.get("kind") in KINDS else ""
    page = Paginator([w for w in found if w.kind == kind] if kind else found, 100).get_page(request.GET.get("page"))
    key_of = _keys([w.company for w in page if w.company])
    rows = [(w, key_of.get(w.company.pk) if w.company else None) for w in page]
    tabs = [(k, label, counts[k]) for k, label in KINDS.items()]
    return render(request, "portal/warnings.html", {"rows": rows, "page": page, "tabs": tabs, "kind": kind, "total": len(found)})
