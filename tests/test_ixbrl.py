"""Inline XBRL pages (results from FY2025) read like XBRL instances."""

from decimal import Decimal
from pathlib import Path

import pytest

from finlib.sources.ixbrl import is_inline, number, text_value
from finlib.sources.xbrl import XbrlError, parse
from finlib.sources.xbrl_map import map_document
from finlib.taxonomy import Basis, Statement
from tests.xbrl_builder import Instance

CAPMKT = "http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt"
ROOT = Path(__file__).resolve().parents[1]


def page(facts: str, hidden: str = "") -> bytes:
    """A small results page, with the faults real pages have: HTML entities, unclosed tags, upper-case names."""
    return f"""<html xmlns="http://www.w3.org/1999/xhtml" xmlns:in-capmkt="{CAPMKT}"
 xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:link="http://www.xbrl.org/2003/linkbase"
 xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:ixt2="http://www.xbrl.org/inlineXBRL/transformation/2011-07-31"
 xmlns:ixt3="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">
<head><title>Results</title><meta charset="utf-8"></head><body>
<div style="display:none"><ix:header><ix:hidden>{hidden}</ix:hidden>
<ix:references><link:schemaRef xlink:type='simple' xlink:href='https://listing.bseindia.com/xbrl/IF\\in-capmkt-ent-2026-01-31.xsd'/></ix:references>
<ix:resources>
<xbrli:context id='OneD'><xbrli:entity><xbrli:identifier scheme='http://www.bseindia.com'>500001</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate><xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id='FourD'><xbrli:entity><xbrli:identifier scheme='http://www.bseindia.com'>500001</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:startDate>2025-04-01</xbrli:startDate><xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id='FourI'><xbrli:entity><xbrli:identifier scheme='http://www.bseindia.com'>500001</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:instant>2026-03-31</xbrli:instant></xbrli:period></xbrli:context>
<xbrli:context id='FourExp1D'><xbrli:entity><xbrli:identifier scheme='http://www.bseindia.com'>500001</xbrli:identifier></xbrli:entity>
 <xbrli:period><xbrli:startDate>2025-04-01</xbrli:startDate><xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period>
 <xbrli:scenario><xbrldi:typedMember dimension='in-capmkt:OtherExpensesAxis'><in-capmkt:OtherExpensesDomain>1</in-capmkt:OtherExpensesDomain></xbrldi:typedMember></xbrli:scenario></xbrli:context>
<xbrli:unit id='INR'><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
<xbrli:unit id='INRPerShare'><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unitNumerator>
 <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
</ix:resources></ix:header></div>
<table><tr><td>Name&nbsp;of company<td><ix:nonNumeric name='in-capmkt:NameOfTheCompany' contextRef='OneD'>Acme&nbsp;<ix:exclude>(old)</ix:exclude>Limited</ix:nonNumeric>
<tr><td>ISIN<td><ix:nonNumeric name='in-capmkt:ISIN' contextRef='OneD'>ine001a01011</ix:nonNumeric>
<tr><td><ix:nonNumeric name='in-capmkt:NatureOfReportStandaloneConsolidated' contextRef='OneD'>Consolidated</ix:nonNumeric>
<tr><td><ix:nonNumeric name='in-capmkt:DateOfStartOfFinancialYear' contextRef='OneD' format='ixt2:datedaymonthyear'>01-04-2025</ix:nonNumeric>
<tr><td><ix:nonNumeric name='in-capmkt:DateOfEndOfFinancialYear' contextRef='OneD' format='ixt2:datedaymonthyear'>31-03-2026</ix:nonNumeric>
<tr><td><ix:nonNumeric name='in-capmkt:DateOfStartOfReportingPeriod' contextRef='FourD' format='ixt2:datedaymonthyear'>01-04-2025</ix:nonNumeric>
<tr><td><ix:nonNumeric name='in-capmkt:DateOfEndOfReportingPeriod' contextRef='FourD' format='ixt2:datedaymonthyear'>31-03-2026</ix:nonNumeric>
<tr><td><ix:nonNumeric name='in-capmkt:WhetherCashFlowStatementIsApplicableOnCompany' contextRef='OneD' format='ixt2:booleantrue'>Yes</ix:nonNumeric>
<p>An unclosed paragraph &amp; an <br> in the text
{facts}
</table></body></html>""".encode()


FACTS = """
<tr><td><ix:nonFraction name='in-capmkt:RevenueFromOperations' contextRef='FourD' unitRef='INR' scale='7' decimals='-5' format='ixt3:numdotdecimalin'>1,23,456.78</ix:nonFraction>
<tr><td><ix:nonFraction name='in-capmkt:OtherIncome' contextRef='FourD' unitRef='INR' scale='7' decimals='-5'>10.00</ix:nonFraction>
<tr><td><ix:nonFraction name='in-capmkt:ExceptionalItemsBeforeTax' contextRef='FourD' unitRef='INR' scale='7' decimals='-5' sign='-'>291.70</ix:nonFraction>
<tr><td><ix:nonFraction name='in-capmkt:OtherExpenses' contextRef='FourExp1D' unitRef='INR' scale='5' decimals='-5'>5,000.00</ix:nonFraction>
<tr><td><ix:nonFraction name='in-capmkt:BasicEarningsLossPerShareFromContinuingOperations' contextRef='FourD' unitRef='INRPerShare' decimals='2'>16.52</ix:nonFraction>
<tr><td><ix:nonFraction name='in-capmkt:ProfitLossFromDiscontinuedOperations' contextRef='FourD' unitRef='INR' decimals='-5' format='ixt3:fixed-zero'>-</ix:nonFraction>
<tr><td><ix:nonFraction name='in-capmkt:Equity' contextRef='FourI' unitRef='INR' scale='7' decimals='-5'>-</ix:nonFraction>
"""


def test_number_formats():
    assert number("1,23,456.78", "ixt3:numdotdecimalin", "7", "") == Decimal("1234567800000")
    assert number("1.234,5", "ixt:numcommadecimal", "", "-") == Decimal("-1234.5")
    assert number(" 12.5 ", "", "-2", "") == Decimal("0.125")
    assert number("-", "ixt:zerodash", "7", "") == 0
    assert number("anything", "ixt3:fixed-zero", "", "") == 0
    assert number("-", "", "7", "") is None          # a dash with no zero format is missing, never 0
    assert number("n/a", "", "", "") is None


def test_text_formats():
    assert text_value("31-03-2026", "ixt2:datedaymonthyear") == "2026-03-31"
    assert text_value("03/31/26", "ixt2:datemonthdayyear") == "2026-03-31"
    assert text_value("31 March 2026", "ixt3:date-day-monthname-year-en") == "2026-03-31"
    assert text_value("Yes", "ixt2:booleantrue") == "true" and text_value("No", "ixt2:booleanfalse") == "false"
    assert text_value("  two   words ", "") == "two words"


def test_inline_page_reads_like_an_instance():
    doc = parse(page(FACTS))
    assert doc.kind == "results" and doc.taxonomy == CAPMKT
    assert doc.company_name == "Acme Limited" and doc.isin == "INE001A01011" and doc.basis is Basis.CONSOLIDATED
    assert str(doc.period_end) == "2026-03-31" and str(doc.period_start) == "2025-04-01"
    by = {(f.concept, f.context.id): f for f in doc.facts if f.is_numeric}
    assert by["RevenueFromOperations", "FourD"].value == Decimal("1234567800000")
    assert by["ExceptionalItemsBeforeTax", "FourD"].value == Decimal("-2917000000")
    assert by["OtherExpenses", "FourExp1D"].context.dims == (("OtherExpensesAxis", "<typed:1>"),)
    assert by["BasicEarningsLossPerShareFromContinuingOperations", "FourD"].unit == "INR/shares"
    assert by["ProfitLossFromDiscontinuedOperations", "FourD"].value == 0
    assert ("Equity", "FourI") not in by                     # "-" without a zero format: missing
    assert any("Equity" in w and "not a number" in w for w in doc.warnings)
    assert by["OtherIncome", "FourD"].context.end.isoformat() == "2026-03-31"


def test_same_facts_as_the_xml_instance():
    xml = (Instance(CAPMKT, schema="in-capmkt-ent-2026-01-31.xsd")
           .context("OneD", "2026-01-01", "2026-03-31").context("FourD", "2025-04-01", "2026-03-31")
           .text("NameOfTheCompany", "OneD", "Acme Limited").text("ISIN", "OneD", "INE001A01011")
           .text("NatureOfReportStandaloneConsolidated", "OneD", "Consolidated")
           .text("DateOfStartOfFinancialYear", "OneD", "2025-04-01").text("DateOfEndOfFinancialYear", "OneD", "2026-03-31")
           .text("DateOfStartOfReportingPeriod", "FourD", "2025-04-01").text("DateOfEndOfReportingPeriod", "FourD", "2026-03-31")
           .fact("RevenueFromOperations", "FourD", 1234567800000).fact("OtherIncome", "FourD", 100000000))
    facts = """<ix:nonFraction name='in-capmkt:RevenueFromOperations' contextRef='FourD' unitRef='INR' scale='7' decimals='-5'>1,23,456.78</ix:nonFraction>
<ix:nonFraction name='in-capmkt:OtherIncome' contextRef='FourD' unitRef='INR' scale='7' decimals='-5'>10.00</ix:nonFraction>"""
    a, b = map_document(parse(xml.xml())), map_document(parse(page(facts)))
    assert a.statements[Statement.PL].values == b.statements[Statement.PL].values
    assert b.statements[Statement.PL].values["revenue"][2026] == pytest.approx(123456.78)


def test_detection_and_refusals():
    assert not is_inline(Instance().xml())
    with pytest.raises(XbrlError, match="no inline XBRL facts"):
        parse(page("").replace(b"<ix:nonNumeric", b"<span").replace(b"</ix:nonNumeric>", b"</span>"))


ITC26 = next(iter(sorted((ROOT / "Watchlist").glob("*/consolidated_MC2025-2026_*_500875_*_IFIndAs.html"))), None)


@pytest.mark.skipif(ITC26 is None, reason="ITC FY2026 inline filing not in Watchlist/")
def test_itc_fy2026_matches_its_annual_report():
    """The figures pinned from ITC's FY2026 annual-report XBRL (test_xbrl_itc.py) come out of the BSE results page."""
    m = map_document(parse(ITC26))
    pl, bs, cf = (m.statements[s].values for s in (Statement.PL, Statement.BS, Statement.CF))
    assert pl["revenue"][2026] == pytest.approx(89913.33)
    assert pl["profit_before_tax"][2026] == pytest.approx(27656.31)
    assert pl["total_tax"][2026] == pytest.approx(7015.24)
    assert pl["profit_after_tax"][2026] == pytest.approx(21018.15)
    assert bs["total_assets"][2026] == pytest.approx(93792.38)
    assert bs["total_equity"][2026] == pytest.approx(72873.02)
    assert cf["cfo"][2026] == pytest.approx(18464.31)
    assert cf["capex"][2026] == pytest.approx(-2182.89)


def per_share(shown, concept="BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", unit="INRPerShare", attrs=""):
    return f"<tr><td>{shown.split('|')[0]}<ix:nonFraction name='in-capmkt:{concept}' contextRef='FourD' unitRef='{unit}'{attrs}>" \
           f"{shown.split('|')[1]}</ix:nonFraction>{shown.split('|')[2]}</td>"


@pytest.mark.parametrize("concept", ["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                                     "DilutedEarningsLossPerShareFromContinuingOperations", "EarningPerShare"])
@pytest.mark.parametrize("shown,attrs,expected", [
    ("(|0.32|)", "", "-0.32"), ("&nbsp;( |0.32| ) ", "", "-0.32"), ("(|0.32|)", " sign='-'", "-0.32"),     # never twice
    ("|0.32|", "", "0.32"), ("|0.32|", " sign='-'", "-0.32"), ("(|0.32|", "", "0.32"), ("|0.32|)", "", "0.32")])
def test_loss_per_share_shown_only_in_brackets_is_negative(concept, shown, attrs, expected):
    facts = {f.concept: f.value for f in parse(page(per_share(shown, concept, attrs=attrs))).facts if f.is_numeric}
    assert facts[concept] == Decimal(expected)


@pytest.mark.parametrize("concept", ["FaceValueOfEquityShareCapital", "RevenueFromOperations"])
def test_brackets_mean_minus_only_for_earnings_per_share(concept):
    facts = {f.concept: f.value for f in parse(page(per_share("(|10|)", concept))).facts if f.is_numeric}
    assert facts[concept] == 10


def with_unit(facts, definition, uid="INRPerShare") -> bytes:
    data = page(facts).decode()
    start = data.index("<xbrli:unit id='INRPerShare'>")
    end = data.index("</xbrli:unit>", start) + len("</xbrli:unit>")
    return (data[:start] + f"<xbrli:unit id='{uid}'>{definition}</xbrli:unit>" + data[end:]).encode()


@pytest.mark.parametrize("measure", ["iso4217:INR", "xbrli:pure"])
def test_per_share_unit_that_bse_defined_wrongly_in_fy2025(measure):
    facts = FACTS + per_share("(|1.25|)") + per_share("|10|", "FaceValueOfEquityShareCapital")
    doc = parse(with_unit(facts, f"<xbrli:measure>{measure}</xbrli:measure>"))
    values = map_document(doc).statements[Statement.PL].values
    assert values["eps_basic"][2026] == -1.25 and values["face_value"][2026] == 10
    assert any("INRPerShare" in w for w in doc.warnings)
    assert values["revenue"][2026] == pytest.approx(123456.78)            # the unit of amounts is untouched


def test_other_units_are_not_taken_for_per_share():
    facts = FACTS.replace("unitRef='INRPerShare'", "unitRef='Other'")
    doc = parse(with_unit(facts, "<xbrli:measure>iso4217:INR</xbrli:measure>", uid="Other"))
    assert {f.unit for f in doc.facts if "PerShare" in f.concept} == {"INR"}
    doc = parse(with_unit(FACTS, "<xbrli:measure>iso4217:USD</xbrli:measure>"))
    assert {f.unit for f in doc.facts if "PerShare" in f.concept} == {"USD"}
