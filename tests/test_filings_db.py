"""Filings and stored ratios in the database. Needs PostgreSQL: scripts/dev_db.sh start."""

import gzip
from datetime import date
from pathlib import Path

import pytest

from finlib.sources.batch import load, ratio_table
from finlib.sources.xbrl_map import MappedFiling
from finlib.taxonomy import Basis
from finlib.timeseries import merge
from tests.database import needs_database
from tests.test_xbrl_map import annual, results
from webapp.analysis import services as analysis
from webapp.analysis.models import AnnualResult, BatchRun, Calculation, CompanySummary
from webapp.companies.models import Company, CompanyChange, CorporateAction
from webapp.filings import services
from webapp.filings.models import Filing, LineItem

pytestmark = needs_database
DAY = date(2026, 12, 1)


@pytest.fixture
def acme():
    return Company.objects.create(name="Acme Limited", nse_symbol="ACME", isin="INE001A01011", face_value=1, first_seen_on=DAY, last_seen_on=DAY)


@pytest.fixture
def folder(tmp_path, acme):
    (tmp_path / "a.xml").write_bytes(annual().text("NameOfCompany", "D", "ACME LTD").text("CorporateIdentityNumber", "D", "L1").xml())
    older = annual(start="2024-04-01", end="2025-03-31", before="2024-03-31", pnl=dict(OtherIncome=51))
    older.text("CorporateIdentityNumber", "D", "L1").text("NameOfCompany", "D", "Other Name Ltd")       # known only by the CIN of a.xml
    (tmp_path / "b.xml").write_bytes(older.xml())
    return tmp_path


def test_stored_figures_and_ratios_are_those_of_finlib(folder, acme):
    run, count = services.import_folder(folder)
    assert (run.done, run.failed, count) == (2, 0, {"new": 2, "known": 0, "twice": 0})
    acme.refresh_from_db()
    assert acme.cin == "L1"
    expected = merge("ACME", Basis.CONSOLIDATED, [(n, load(folder / n)) for n in ("a.xml", "b.xml")])
    assert analysis.calculate_all().done == 1
    calc = Calculation.objects.get()
    assert calc.is_main and (calc.first_year, calc.last_year, calc.status) == (int(expected.fin.index[0]), int(expected.fin.index[-1]), "ok")
    ratios = ratio_table(expected, 1)
    for row in calc.years.all():
        for name, value in ratios.loc[row.fiscal_year].items():
            stored = getattr(row, name)
            assert stored == value or stored is None and value != value, name
        filed = {k: v["value"] for k, v in row.figures.items()}
        assert filed == expected.fin.loc[row.fiscal_year].dropna().to_dict()
        assert {v["filing"] for v in row.figures.values()} <= set(Filing.objects.values_list("pk", flat=True))
    assert calc.years.get(is_latest=True).fiscal_year == calc.last_year
    assert CompanySummary.objects.get().roe_avg_5y is None                  # fewer than five years: no average


def test_the_import_does_not_hold_the_figures_of_all_filings(folder, monkeypatch):
    waiting, real = [], services.resolve_all

    def spy(pending, *args):
        waiting.extend(m.statements for _, m in pending.values())
        return real(pending, *args)
    monkeypatch.setattr(services, "resolve_all", spy)
    run, _ = services.import_folder(folder)
    assert waiting == [{}, {}]                                  # about 48 KB each: too much for 60,000 filings
    assert run.done == 2 and LineItem.objects.filter(statement__filing__in=Filing.objects.all()).count() > 20


def test_only_what_changed_is_calculated_again(folder, acme):
    services.import_folder(folder)
    analysis.calculate_all()
    first = Calculation.objects.get().calculated_at
    run, count = services.import_folder(folder)
    assert run is None and count == {"new": 0, "known": 2, "twice": 0}
    again = analysis.calculate_all()
    assert (again.done, again.skipped) == (0, 1) and Calculation.objects.get().calculated_at == first
    for change in (lambda: CorporateAction.objects.create(company=acme, exchange="manual", kind="split", ex_date=date(2025, 9, 1), purpose="x", factor=2),
                   lambda: Company.objects.update(face_value=2), lambda: Calculation.objects.update(is_outdated=True),
                   lambda: Calculation.objects.update(rules_version="older")):
        change()
        assert analysis.calculate_all().done == 1 and analysis.calculate_all().skipped == 1
    CorporateAction.objects.update(needs_review=True)                       # set aside: no longer used
    assert analysis.calculate_all().done == 1
    assert AnnualResult.objects.filter(is_latest=True).count() == 1


def test_bad_files_are_kept_with_the_reason(folder):
    (folder / "bad.xml").write_text("<html/>")
    (folder / "copy.xml").write_bytes((folder / "a.xml").read_bytes())
    (folder / "who.xml").write_bytes(results().text("Symbol", "Q", "NOBODY").xml())
    run, count = services.import_folder(folder)
    assert (run.done, run.failed, count["twice"]) == (2, 2, 1)
    assert dict(Filing.objects.exclude(status="imported").values_list("name", "status")) == {"bad.xml": "refused", "who.xml": "unmatched"}
    assert "NOBODY" in Filing.objects.get(name="who.xml").message and run.items.filter(status="failed").count() == 2
    Company.objects.create(name="Nobody", nse_symbol="NOBODY", first_seen_on=DAY, last_seen_on=DAY)
    run, _ = services.import_folder(folder)                                 # tried again, the refused one is not
    assert (run.done, run.total) == (1, 1)


def test_old_symbols_and_names_find_the_company(tmp_path, acme):
    other = Company.objects.create(name="Zed Limited", nse_symbol="ZED", first_seen_on=DAY, last_seen_on=DAY)
    for company, kind, old, new in ((acme, "nse_symbol", "OLD", "ACME"), (other, "nse_symbol", "ACME", "ZED"), (acme, "name", "Former Limited", "Acme Limited")):
        CompanyChange.objects.create(company=company, kind=kind, old_value=old, new_value=new, source="file")
    for n, key in enumerate(("OLD", "ACME")):                               # ACME was Zed's symbol once; the present owner wins
        (tmp_path / f"{n}.xml").write_bytes(results().text("Symbol", "Q", key).xml())
    (tmp_path / "2.xml").write_bytes(annual().text("NameOfCompany", "D", "FORMER LTD").text("CorporateIdentityNumber", "D", "L1").xml())
    services.import_folder(tmp_path)
    assert set(Filing.objects.values_list("company", "status")) == {(acme.pk, "imported")} and Filing.objects.count() == 3


def test_a_failure_leaves_no_old_result(folder, acme, monkeypatch):
    services.import_folder(folder)
    analysis.calculate_all()
    monkeypatch.setattr(analysis, "ratio_table", lambda *a: 1 / 0)
    run = analysis.calculate_all(force=True)
    calc = Calculation.objects.get()
    assert (run.failed, calc.status, calc.is_main, calc.years.count()) == (1, "failed", False, 0) and "ZeroDivision" in calc.message
    monkeypatch.undo()
    assert analysis.calculate_all(force=True).done == 1 and Calculation.objects.get().is_main
    assert BatchRun.objects.filter(status="finished").count() == 4


def test_rules_that_changed_read_the_filings_again(folder, monkeypatch):
    services.import_folder(folder)
    lines = LineItem.objects.count()
    Filing.objects.update(import_version="older")
    run, _ = services.import_folder(folder)
    assert run.done == 2 and LineItem.objects.count() == lines
    assert isinstance(services._mapped(Filing.objects.first()), MappedFiling)


def test_originals_are_kept_compressed_and_checked(folder):
    services.import_folder(folder)
    filing = Filing.objects.get(name="a.xml")
    content = (folder / "a.xml").read_bytes()
    assert filing.file.name.endswith(f"{filing.sha256}.xml.gz") and filing.original() == content and filing.file.size < len(content)
    path, packed = Path(filing.file.path), Path(filing.file.path).read_bytes()
    try:
        for damaged in (packed[:-20], content, gzip.compress(b"other")):
            path.write_bytes(damaged)
            with pytest.raises(OSError, match="damaged"):
                filing.original()
        run, _ = services.import_folder(folder, force=True)
        assert (run.done, run.failed) == (1, 1) and "damaged" in Filing.objects.get(name="a.xml").message
    finally:
        path.write_bytes(packed)                                            # the folder is shared by all tests
