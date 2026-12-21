"""Which valuation method gives a company's default value: the choices of the owner (type or industry) over the program's defaults.

Shared by the Settings page, ``manage.py methods`` and the valuation job, so all say the same."""

from __future__ import annotations

from django.db import transaction

from finlib.valuation.methods import DEFAULT_BY_TYPE, default_method, get_method, methods
from finlib.valuation.settings import SettingError
from webapp.analysis.models import MethodChoice
from webapp.companies.models import Company, Industry


def label(key: str) -> str:
    try:
        return get_method(key).label
    except KeyError:
        return key


def _chain(industry: Industry | None) -> list[Industry]:
    """An industry and its parents, the deepest first."""
    out = []
    while industry is not None and industry not in out:
        out.append(industry)
        industry = industry.parent
    return out


def method_for(company: Company) -> tuple[str, str]:
    """The key of the company's method and why: ``("dcf", "the program's default for banks")``."""
    choices = list(MethodChoice.objects.select_related("industry"))
    by_industry = {c.industry_id: c for c in choices if c.industry_id}
    for ind in _chain(company.industry):
        if (c := by_industry.get(ind.pk)) and c.method in methods():
            return c.method, f"chosen for the industry {ind.name}"
    by_type = {c.company_type: c.method for c in choices if c.company_type}
    kind = company.company_type
    key = default_method(kind, by_type)
    if by_type.get(kind) == key:
        return key, f"chosen for {dict(Company.TYPES).get(kind, kind).lower()} companies"
    return key, f"the program's default for {dict(Company.TYPES).get(kind, kind).lower()} companies"


def _check(method: str) -> None:
    if method not in methods():
        raise SettingError(f"no valuation method {method!r}; the methods are {', '.join(methods())}")


def find_industry(name: str) -> Industry:
    found = list(Industry.objects.filter(name__iexact=name.strip()))
    if not found:
        raise SettingError(f"no industry named {name!r}")
    if len(found) > 1:
        raise SettingError(f"{len(found)} industries are named {name!r} (levels {', '.join(str(i.level) for i in found)}); give the full name of one")
    return found[0]


@transaction.atomic
def choose(scope: str, method: str, note: str = "") -> str:
    """Choose ``method`` for a company type (``scope`` is the type, e.g. ``bank``) or an industry (``industry:Name``). An empty method,
    or the program's default for a type, removes the choice."""
    industry = None
    if scope.startswith("industry:"):
        industry, kind = find_industry(scope[9:]), ""
    elif scope in dict(Company.TYPES):
        kind = scope
    else:
        raise SettingError(f"{scope!r} is neither a company type ({', '.join(dict(Company.TYPES))}) nor industry:NAME")
    where = {"company_type": kind, "industry": industry}
    name = industry.name if industry else kind
    if not method or (industry is None and method == DEFAULT_BY_TYPE.get(kind)):
        gone, _ = MethodChoice.objects.filter(**where).delete()
        return f"{name}: back to the default method." if gone else f"{name}: no choice was entered; it has the default method."
    _check(method)
    MethodChoice.objects.update_or_create(**where, defaults={"method": method, "note": note})
    return f"{name}: {label(method)} gives the default value; value the companies again to apply it."


def table() -> list[dict]:
    """For the Settings page and the command: one row per company type, then the industries with a choice."""
    choices = {c.company_type: c for c in MethodChoice.objects.filter(industry=None)}
    rows = []
    for kind, name in Company.TYPES:
        c = choices.get(kind)
        rows.append({"scope": kind, "name": name, "method": c.method if c else DEFAULT_BY_TYPE.get(kind, "dcf"), "chosen": c is not None,
                     "default": DEFAULT_BY_TYPE.get(kind, "dcf"), "note": c.note if c else ""})
    for c in MethodChoice.objects.exclude(industry=None).select_related("industry").order_by("industry__name"):
        rows.append({"scope": f"industry:{c.industry.name}", "name": f"{c.industry.name} (industry, level {c.industry.level})", "method": c.method,
                     "chosen": True, "default": "", "note": c.note})
    return rows
