from datetime import date
from decimal import Decimal

import pytest

from finlib.sources.xbrl import NotYearEndError, UnsupportedTaxonomyError, XbrlError, parse
from finlib.taxonomy import Basis
from tests.xbrl_builder import AR, RES, Instance


def ar(namespace=AR, **kw):
    x = Instance(namespace, **kw)
    x.context("D", "2025-04-01", "2026-03-31").context("I", None, "2026-03-31")
    x.text("NatureOfReportStandaloneConsolidated", "D", "Consolidated")
    x.text("DateOfStartOfReportingPeriod", "D", "2025-04-01").text("DateOfEndOfReportingPeriod", "D", "2026-03-31")
    return x


def test_contexts_units_and_metadata():
    x = ar().text("NameOfCompany", "D", "Acme Limited").text("CorporateIdentityNumber", "D", "L123")
    x.context("T", None, "2026-03-31", explicit={"ClassAxis": "ind-as:LandMember"}, typed={"ItemAxis": "Item 1"})
    x.fact("Income", "D", 10_000_000).fact("Assets", "I", "25000000").fact("Assets", "T", 5)
    x.fact("BasicEarningsLossPerShare", "D", "12.34", unit="EPS", decimals="2")
    doc = parse(x.xml())
    by = {(f.concept, f.context.id): f for f in doc.facts}
    assert doc.kind == "annual_report" and doc.basis is Basis.CONSOLIDATED
    assert (doc.company_name, doc.cin) == ("Acme Limited", "L123")
    assert doc.period_end == date(2026, 3, 31) and doc.period_start == date(2025, 4, 1)
    income = by["Income", "D"]
    assert income.value == Decimal(10_000_000) and income.unit == "INR" and income.decimals == -5
    assert not income.context.is_instant and by["Assets", "I"].context.is_instant
    assert by["BasicEarningsLossPerShare", "D"].unit == "INR/shares"
    assert by["Assets", "T"].context.dims == (("ClassAxis", "LandMember"), ("ItemAxis", "<typed:Item 1>"))


def test_nil_repeats_and_conflicts():
    x = ar().fact("Income", "D", 1).fact("Income", "D", 1).fact("Expenses", "D", 2).fact("Expenses", "D", 3)
    x.fact("OtherIncome", "D", "", nil=True).fact("Goodwill", "I", "abc")
    doc = parse(x.xml())
    assert [f.value for f in doc.facts if f.concept == "Income"] == [1]       # exact repeat removed
    assert [f.value for f in doc.facts if f.concept == "Expenses"] == [2, 3]  # left to the mapping
    assert next(f for f in doc.facts if f.concept == "OtherIncome").is_nil
    assert any("Goodwill" in w for w in doc.warnings)


def test_refused_files():
    with pytest.raises(XbrlError, match="not an XBRL instance"):
        parse(b"<html/>")
    with pytest.raises(XbrlError, match="readable XML"):
        parse(b"%PDF-1.7")
    with pytest.raises(XbrlError, match="DOCTYPE"):
        parse(b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    with pytest.raises(UnsupportedTaxonomyError, match="in-gaap.*not supported yet"):
        parse(ar(namespace="http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap").xml())
    with pytest.raises(UnsupportedTaxonomyError, match="not supported yet"):
        parse(ar(namespace=RES, schema="Banking_entry_point_2020-03-31.xsd").xml())
    with pytest.raises(UnsupportedTaxonomyError, match="bank"):
        parse(ar().fact("InterestEarned", "D", 5).xml())


def test_financial_templates_are_known_by_their_concepts_zero_included():
    nbfc = dict(FeesAndCommissionIncome=0, ImpairmentOnFinancialInstruments=0)
    assert parse(ar().crore("D", **nbfc).xml()).company_type == "nbfc"
    assert parse(ar().crore("D", FeesAndCommissionIncome=7).xml()).company_type is None       # one concept is no template
    for concepts, kind in ((nbfc | {"InterestEarned": 5}, "nbfc"),
                           (dict(InterestEarned=5, InterestExpended=0, OperatingProfitBeforeProvisionAndContingencies=0), "bank"),
                           (dict(PremiumEarnedNet=5), "insurer")):
        with pytest.raises(UnsupportedTaxonomyError) as refused:
            parse(ar().text("ScripCode", "D", "500900").crore("D", **concepts).xml())
        doc = refused.value.document
        assert (doc.company_type, doc.bse_code, doc.period_end) == (kind, "500900", date(2026, 3, 31))
    with pytest.raises(UnsupportedTaxonomyError) as refused:
        parse(ar(namespace=RES, schema="other_than_banks_entry_point_2016-03-31.xsd").crore("D", ShareholdersFunds=1).xml())
    assert refused.value.document is None


def test_basis_and_currency():
    x = Instance(AR).context("D", "2025-04-01", "2026-03-31").fact("Income", "D", 1)
    with pytest.raises(XbrlError, match="basis"):
        parse(x.xml())
    assert parse(x.xml(), basis=Basis.STANDALONE).basis is Basis.STANDALONE
    with pytest.raises(XbrlError, match="USD"):
        parse(ar().text("DescriptionOfPresentationCurrency", "D", "USD").xml())


def test_undefined_context_is_an_error_only_in_annual_reports():
    with pytest.raises(XbrlError, match="does not define: Z"):
        parse(ar().fact("Income", "Z", 1).xml())


def results(end="2026-03-31"):
    x = Instance(RES).text("NatureOfReportStandaloneConsolidated", "Q", "Consolidated")
    x.text("DateOfStartOfFinancialYear", "Q", "2025-04-01").text("DateOfEndOfFinancialYear", "Q", "2026-03-31")
    x.text("DateOfStartOfReportingPeriod", "Q", "2026-01-01").text("DateOfEndOfReportingPeriod", "Q", end)
    return x.text("Symbol", "Q", "acme").text("ScripCode", "Q", "NOTLISTED")


def test_results_files():
    doc = parse(results().fact("Income", "Q", 1).xml())
    assert doc.kind == "results" and doc.identifiers == {"symbol": "ACME"}
    assert doc.stated_periods == {"Q": (date(2026, 1, 1), date(2026, 3, 31))}
    assert any("not defined" in w for w in doc.warnings)
    with pytest.raises(NotYearEndError):
        parse(results("2025-09-30").xml())


@pytest.mark.parametrize("end", ["2026-03-30", "2026-04-30", "2026-03-01"])
def test_figures_up_to_31_days_from_the_year_end_are_read_as_of_their_date_with_a_warning(end):
    doc = parse(results(end).fact("Income", "Q", 1).xml())
    assert doc.period_end == date.fromisoformat(end) and any("from the stated fiscal year end" in w for w in doc.warnings)


def test_figures_32_days_from_the_year_end_are_still_refused():
    with pytest.raises(NotYearEndError):
        parse(results("2026-05-02").xml())
