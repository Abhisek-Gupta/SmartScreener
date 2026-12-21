"""Load ``input/industries.csv`` into the database: the tree of :class:`Industry` and each company's place in it.

The file is the master (as ``companies.csv`` is). A row is matched to a company by BSE code, else by ISIN. Rules:

- a company set by hand (``industry_source`` *owner*) is not changed by a row of another source;
- a row without levels leaves the company's industry as it is (it is listed as without one if it has none);
- a change of industry is kept in ``company_change`` (kind *industry*, the old and new path, the row's date), so its history stays.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import date
from pathlib import Path

from django.db import transaction

from finlib.sources import industries as file
from webapp.companies.models import Company, CompanyChange, Industry, InputFile


def _node(cache: dict, level: int, name: str, parent: Industry | None) -> Industry:
    k = (level, name, parent.pk if parent else None)
    if k not in cache:
        cache[k], _ = Industry.objects.get_or_create(level=level, name=name, parent=parent)
    return cache[k]


def _place(cache: dict, row: dict[str, str]) -> Industry | None:
    node = None
    for i, level in enumerate(file.LEVELS, 1):
        if not row[level]:
            break
        node = _node(cache, i, row[level], node)
    return node


def _asof(row: dict[str, str]) -> date | None:
    try:
        return date.fromisoformat(row["as_of"])
    except ValueError:
        return None


@transaction.atomic
def load(path: Path = file.INDUSTRIES) -> Counter:
    """Apply the file. Returns counts: ``read``, ``set`` (a company's industry set or changed), ``same``, ``kept`` (set by hand),
    ``without`` (a row without levels), ``unmatched`` (no company), ``companies_without`` (active companies with no industry after it)."""
    count: Counter = Counter()
    if not path.exists():
        return count
    text = path.read_text(encoding="utf-8")
    rows = file.parse(text)
    sha = hashlib.sha256(text.encode()).hexdigest()
    by_code = {c.bse_code: c for c in Company.objects.exclude(bse_code=None).select_related("industry")}
    by_isin = {c.isin: c for c in Company.objects.exclude(isin=None).select_related("industry")}
    record, new_record = InputFile.objects.filter(kind="industry", exchange="manual", sha256=sha).first(), False
    if record is None:
        as_of = max((d for r in rows.values() if (d := _asof(r))), default=date.today())
        record, new_record = InputFile.objects.create(kind="industry", exchange="manual", name=path.name, sha256=sha, as_of=as_of), True
    cache: dict = {}
    changes, changed = [], []
    for row in rows.values():
        count["read"] += 1
        company = by_code.get(row["bse_code"]) or by_isin.get(row["isin"])
        if company is None:
            count["unmatched"] += 1
            continue
        if not file.has_levels(row):
            count["without"] += 1
            continue
        if company.industry_source == "owner" and row["source"] != "owner":
            count["kept"] += 1
            continue
        node = _place(cache, row)
        if company.industry_id == node.pk and company.industry_source == row["source"]:
            count["same"] += 1
            continue
        if company.industry_id != node.pk:
            old = " > ".join(n.name for n in company.industry.path()) if company.industry else ""
            if old:                                         # a first industry is not a change
                changes.append(CompanyChange(company=company, kind="industry", old_value=old, new_value=file.path_of(row),
                                             effective_on=_asof(row), source="file", input_file=record))
        company.industry, company.industry_source, company.industry_as_of = node, row["source"], _asof(row)
        changed.append(company)
        count["set"] += 1
    Company.objects.bulk_update(changed, ["industry", "industry_source", "industry_as_of"], batch_size=1000)
    CompanyChange.objects.bulk_create(changes, ignore_conflicts=True)
    count["companies_without"] = Company.objects.filter(status="active", industry=None).count()
    if new_record:
        InputFile.objects.filter(pk=record.pk).update(rows_read=count["read"], rows_added=count["set"],
                                                      rows_changed=len(changes), rows_ignored=count["unmatched"] + count["without"])
    return count


def summary(count: Counter) -> str:
    return (f"industries: {count['read']} rows, {count['set']} companies set, {count['same']} unchanged, {count['kept']} set by hand kept, "
            f"{count['without']} rows without levels, {count['unmatched']} without a company; "
            f"{count['companies_without']} listed companies have no industry")
