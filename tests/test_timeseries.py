"""Merging filings, and the ratios that depend on it (rules D6, D9, D10)."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finlib.ratios import compute_ratios, derive, growth_summary, reported_figures
from finlib.sources.companies import Company, CompanyTable, UnknownCompanyError
from finlib.sources.xbrl import XbrlDocument, XbrlError, parse
from finlib.sources.xbrl_map import MappedFiling, map_document
from finlib.statements import StatementData
from finlib.taxonomy import Basis, Statement
from finlib.timeseries import FILINGS_DIFFER, YEAR_END_CHANGED, main_series, merge, upload_date
from tests.test_xbrl_itc import EXPECTED, FOLDER

PL, BS, CF = Statement.PL, Statement.BS, Statement.CF
CON = Basis.CONSOLIDATED


def filing(kind, year, basis=CON, pl=None, cf=None, bs=None):
    """``pl={2026: {...}, 2025: {...}}``"""
    doc = XbrlDocument("", "", kind, [], basis=basis, period_end=pd.Timestamp(year, 3, 31).date())
    statements = {}
    for st, by_year in ((PL, pl), (CF, cf), (BS, bs)):
        if by_year:
            names = {n for row in by_year.values() for n in row}
            statements[st] = StatementData(st, list(by_year), None, 0.01, {
                n: {y: row[n] for y, row in by_year.items() if n in row} for n in names})
    return f"{kind}{year}", MappedFiling(doc, statements)


def profit(revenue, pat, **kw):
    return {"revenue": revenue, "profit_after_tax": pat, "profit_discontinued": 0.0} | kw


@pytest.mark.parametrize("assets,capital,warned", [
    ([1000, 10, 11], [50, 0.5, 0.5], [(2023, 2024)]),
    ([10, 1000, 1100], [0.5, 50, 50], [(2023, 2024)]),
    ([1000, 10, 1100], [50, 0.5, 50], [(2023, 2024), (2024, 2025)]),    # one wrong year: both sides
    ([10, 1000, 1100], [50, 50, 50], []),                                # the business grew, not the unit
    ([10, 11, 12], [0.5, 50, 50], []),                                   # shares issued
    ([10, 1000, 1100], [50, 0.5, 0.5], []),                              # in opposite directions
    ([0, 1000, 1100], [0, 50, 50], []),
    ([1000, None, 10], [50, None, 0.5], [(2023, 2025)]),                 # a year without them between
])
def test_filing_probably_in_the_wrong_unit_gets_a_warning(assets, capital, warned):
    files = [filing("annual_report", y, bs={y: {"total_assets": a, "equity_share_capital": c}} if a is not None else None,
                    pl={y: profit(100, 10)})
             for y, a, c in zip((2023, 2024, 2025), assets, capital)]
    s = merge("X", CON, files)
    found = [w for w in s.warnings if "wrong unit" in w]
    assert len(found) == len(warned)
    for text, (a, b) in zip(found, warned):
        assert f"FY{a} → FY{b}" in text
    assert s.fin["revenue"].tolist() == [100] * 3                        # nothing is changed


def test_corrected_unit_clears_the_warning():
    files = [filing("annual_report", y, bs={y: {"total_assets": a, "equity_share_capital": c}})
             for y, a, c in ((2023, 1000, 50), (2024, 10, 0.5))]
    assert any("wrong unit" in w for w in merge("X", CON, files).warnings)
    fixed = merge("X", CON, files, {("total_assets", 2024): 1000, ("equity_share_capital", 2024): 50})
    assert not any("wrong unit" in w for w in fixed.warnings)


def test_annual_report_beats_results_without_mixing_fields():
    s = merge("X", CON, [
        filing("annual_report", 2026, pl={2026: profit(120, 12), 2025: profit(100, 10)}),
        filing("results", 2026, pl={2026: profit(121, 12, finance_costs=5)}),
        filing("results", 2024, pl={2024: profit(90, 9)}),
    ])
    assert s.fin["revenue"].to_dict() == {2024: 90, 2025: 100, 2026: 120}
    assert "finance_costs" not in s.fin                          # only the losing file had it
    assert s.sources[PL, 2024].kind == "results" and s.sources[PL, 2025].is_comparative(2025)
    assert [(r.field, r.value, r.is_restated) for r in s.replaced] == [("revenue", 121, False)]


def test_newer_annual_report_wins_and_the_old_value_is_kept():
    s = merge("X", CON, [
        filing("annual_report", 2026, pl={2026: profit(120, 12), 2025: profit(80, 8)}),
        filing("annual_report", 2025, pl={2025: profit(100, 10), 2024: profit(95, 9.5)}),
    ])
    assert s.fin.loc[2025, "revenue"] == 80 and s.originals.loc[2025, "revenue"] == 100
    assert {(r.field, r.value, r.used) for r in s.replaced if r.is_restated} == \
        {("revenue", 100, 80), ("profit_after_tax", 10, 8)}
    r = compute_ratios(s.fin, originals=s.originals, breaks=s.breaks)
    assert r.loc[2025, "revenue_growth"] == pytest.approx(100 / 95 - 1)      # like for like
    assert r.loc[2026, "revenue_growth"] == pytest.approx(120 / 80 - 1)
    assert not r["growth_break"].any()
    g = growth_summary(s.fin, (2,), s.originals, s.breaks)
    assert g.loc["revenue", "2y_cagr"] == pytest.approx((100 / 95 * 120 / 80) ** 0.5 - 1)
    assert "FY2025 restated" in g.loc["revenue", "2y_note"]


def test_break_when_the_first_filed_figures_are_unknown():
    s = merge("X", CON, [
        filing("annual_report", 2026, pl={2026: profit(120, 12), 2025: profit(80, 8)}),
        filing("results", 2024, pl={2024: profit(95, 9.5)}),
    ])
    assert s.breaks == {(PL, 2025)}
    r = compute_ratios(s.fin, originals=s.originals, breaks=s.breaks)
    assert r["growth_break"].to_dict() == {2024: False, 2025: True, 2026: False}
    assert "break at FY2025" in growth_summary(s.fin, (2,), s.originals, s.breaks).loc["revenue", "2y_note"]


def test_changed_split_of_expenses_is_marked():
    def costs(material, other, total=100.0):
        return profit(120, 12, cost_of_materials=material, other_expenses=other, total_expenses=total)
    s = merge("X", CON, [filing("annual_report", 2026, pl={2026: costs(20, 80), 2025: costs(20, 80)}),
                         filing("annual_report", 2025, pl={2025: costs(50, 50), 2024: costs(50, 50)})])
    assert s.reclassified == {2025: ("cost_of_materials", "other_expenses")}
    assert any("split its expenses differently" in w for w in s.warnings)
    s = merge("X", CON, [filing("annual_report", 2026, pl={2026: costs(20, 80), 2025: costs(20, 60, 80)}),
                         filing("annual_report", 2025, pl={2025: costs(50, 50)})])
    assert s.reclassified == {}                                              # a restatement, not a new split


def test_one_statement_restated_leaves_the_others_alone():
    s = merge("X", CON, [
        filing("annual_report", 2026, pl={2026: profit(120, 12), 2025: profit(80, 8)}),
        filing("annual_report", 2025, pl={2025: profit(100, 10)}, cf={2025: {"cfo": 11.0, "capex": -1.0}}),
        filing("results", 2024, pl={2024: profit(95, 9)}, cf={2024: {"cfo": 10.0, "capex": -1.0}}),
    ])
    g = growth_summary(s.fin.loc[:2025], (1,), s.originals, s.breaks)
    assert g.loc["cfo", "1y_cagr"] == pytest.approx(0.1)


def test_user_values_and_bases():
    files = [filing("results", 2025, pl={2025: profit(100, 10)})]
    s = merge("X", CON, files, overrides={("revenue", 2025): 101.0})
    assert s.fin.loc[2025, "revenue"] == 101 and s.flags["revenue", 2025] == ("user",)
    assert s.replaced[0].value == 100
    with pytest.raises(KeyError):
        merge("X", CON, files, overrides={("nonsense", 2025): 1.0})
    alone = merge("X", Basis.STANDALONE, files)
    assert alone.is_empty and main_series({Basis.STANDALONE: alone, CON: s}) is s
    only = merge("Y", Basis.STANDALONE, [filing("results", 2025, Basis.STANDALONE, pl={2025: profit(1, 1)})])
    assert main_series({CON: merge("Y", CON, []), Basis.STANDALONE: only}).basis is Basis.STANDALONE


# ------------------------------------------------------------------ ratios

def test_growth_uses_fiscal_years_not_rows():
    fin = pd.DataFrame({"revenue": [100 * 1.1 ** i for i in range(6)]}, index=range(2021, 2027))
    gap = fin.drop(index=2024)
    assert growth_summary(gap, (3, 5)).loc["revenue", "5y_cagr"] == pytest.approx(0.10)
    assert growth_summary(gap, (2,))["2y_cagr"].isna().all()                 # FY2024 is the base
    r = compute_ratios(gap)
    assert np.isnan(r.loc[2025, "revenue_growth"]) and r.loc[2026, "revenue_growth"] == pytest.approx(0.10)


def test_d6_one_revenue_basis():
    fin = pd.DataFrame({"revenue": [100.0, 110, 121], "excise_duty": [np.nan, 10, 11]}, index=[2024, 2025, 2026])
    assert derive(fin)["net_revenue"].tolist() == [100, 110, 121] and derive(fin).attrs["revenue_basis"] == "gross"
    assert derive(fin.loc[2025:])["net_revenue"].tolist() == [100, 110]
    g = growth_summary(fin, (1, 2))
    assert g.loc["revenue", "1y_note"] == "" and g.loc["revenue", "2y_note"] == "gross of excise"


def one_year(**kw):
    base = dict(profit_before_tax=100.0, total_tax=25.0, profit_after_tax=75.0, pat_owners=70.0)
    return pd.DataFrame(base | kw, index=[2026])


def test_d9_profit_from_continuing_operations():
    d = derive(one_year(profit_after_tax=175.0, pat_owners=160.0, profit_discontinued=100.0,
                        eps_basic=16.0, eps_basic_continuing=6.0)).loc[2026]
    assert (d["pat"], d["pat_owners"], d["eps"]) == (75, 60, 6) and d["has_discontinued"] and not d["owners_from_eps"]
    # Outside shareholders own part of the discontinued business: 160 − 100 ≠ 160 × 8 / 16
    d = derive(one_year(profit_after_tax=175.0, pat_owners=160.0, profit_discontinued=100.0,
                        eps_basic=16.0, eps_basic_continuing=8.0)).loc[2026]
    assert d["pat_owners"] == 80 and d["owners_from_eps"]


def test_d9_discontinued_not_stated():
    assert derive(one_year()).loc[2026, "pat"] == 75                         # PBT − tax explains the profit
    assert derive(one_year(profit_after_tax=95.0, share_of_associates=20.0)).loc[2026, "pat"] == 95
    d = derive(one_year(profit_after_tax=175.0, eps_basic=16.0)).loc[2026]
    assert np.isnan(d["pat"]) and np.isnan(d["pat_owners"]) and np.isnan(d["eps"])


def test_zero_filled_eps_is_not_an_eps():
    assert derive(one_year(profit_discontinued=0.0, eps_basic=7.0, eps_basic_continuing=0.0)).loc[2026, "eps"] == 7


def test_half_a_lease_figure_is_missing():
    assert np.isnan(derive(one_year(lease_liabilities_current=5.0)).loc[2026, "lease_liabilities"])
    assert derive(one_year(lease_liabilities_current=5.0, lease_liabilities_noncurrent=20.0)).loc[2026, "lease_liabilities"] == 25


def test_owners_assumed_is_marked():
    d = derive(one_year(pat_owners=np.nan, non_controlling_interest=9.0)).loc[2026]
    assert d["pat_owners"] == 75 and d["owners_assumed"]
    assert not derive(one_year(pat_owners=np.nan)).loc[2026, "owners_assumed"]


def test_no_balance_sheet_means_no_debt_figure():
    assert np.isnan(derive(one_year()).loc[2026, "net_debt"])


# ------------------------------------------------------------------ companies

def doc(**kw):
    return XbrlDocument("", "", "results", [], **kw)


def test_company_table(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("SYMBOL,NAME OF COMPANY, ISIN NUMBER, FACE VALUE\nAAA,Alpha & Co Limited,INE1,2\nBBB,Beta Limited,INE2,10\n")
    t = CompanyTable.from_csv(path)
    a = t.resolve(doc(symbol="AAA", bse_code="500001"))
    assert (a.key, a.face_value) == ("AAA", 2.0)
    assert t.resolve(doc(bse_code="500001")) is a                            # learned from the first filing
    assert t.resolve(doc(cin="L1", company_name="ALPHA AND CO. LTD")) is a
    assert t.resolve(doc(cin="L1", company_name="New Name Ltd")) is a
    with pytest.raises(XbrlError, match="different companies: AAA and BBB"):
        t.resolve(doc(symbol="AAA", isin="INE2"))
    with pytest.raises(UnknownCompanyError, match="ZZZ"):
        t.resolve(doc(symbol="ZZZ", company_name="Beta Limited"))            # name fits, symbol says no
    t.add(Company("B2", "Beta Ltd"))
    with pytest.raises(UnknownCompanyError):
        t.resolve(doc(cin="L2", company_name="Beta Limited"))                # two companies of one name


def test_table_beats_a_typing_error_and_aliases_add_symbols(tmp_path):
    main, alias = tmp_path / "c.csv", tmp_path / "a.csv"
    main.write_text("symbol,name,isin,bse_code\nAAA,Alpha Company Limited,INE1,500001\nBBB,Beta Limited,INE2,\n")
    alias.write_text("symbol,isin\nOLDBETA,INE2\n")
    t = CompanyTable.from_csv(main, alias)
    assert t.resolve(doc(symbol="OLDBETA")).key == "BBB"                     # renamed company
    assert t.resolve(doc(cin="L1", company_name="ALPHA CO LTD")).key == "AAA"
    t = CompanyTable.from_csv(main)
    t.resolve(doc(symbol="BBB", bse_code="500009"))                          # a typing error in a filing …
    t.add(Company("CCC", "Gamma", ids={"symbol": {"CCC"}}))
    assert t.resolve(doc(symbol="CCC", bse_code="500009")).key == "CCC"      # … does not block the real owner


# ------------------------------------------------------------------ ITC, FY20–FY26

@pytest.fixture(scope="module")
def itc():
    if not list(FOLDER.glob("*.xml")):
        pytest.skip("ITC XBRL files not available")
    files = [(n, map_document(parse(FOLDER / n))) for n in sorted({f for f, _ in EXPECTED})]
    return merge("ITC", CON, files), merge("ITC", Basis.STANDALONE, files)


def test_itc_series(itc):
    s, standalone = itc
    assert list(s.fin.index) == list(range(2020, 2027)) and standalone.is_empty
    assert {fy: src.kind for (st, fy), src in s.sources.items() if st is PL} == \
        {y: "results" if y < 2024 else "annual_report" for y in range(2020, 2027)}
    assert s.fin["total_assets"].isna().to_dict() == {y: y < 2023 for y in range(2020, 2027)}
    assert s.breaks == frozenset()
    restated = {(r.field, r.fiscal_year): (r.value, r.used) for r in s.replaced if r.is_restated}
    assert restated["revenue", 2024] == (76840.49, 73891.43)
    assert restated["closing_cash", 2025] == (790.40, 622.38)
    assert any("leased assets" in w for w in s.warnings)


def test_itc_ratios(itc):
    s, _ = itc
    d = derive(s.fin)
    assert d.attrs["revenue_basis"] == "net"
    assert d["pat"].round(2).to_dict() == {2020: 15592.78, 2021: 13382.88, 2022: 15503.13, 2023: 19476.72,
                                           2024: 20190.82, 2025: 20036.47, 2026: 21018.15}
    assert d.loc[2025, "eps"] == 15.78 and not d["owners_from_eps"].any()
    r = compute_ratios(s.fin, face_value=1, originals=s.originals, breaks=s.breaks)
    assert r.loc[2024, "revenue_growth"] == pytest.approx((76840.49 - 5959.49) / (76518.21 - 5581.36) - 1)
    assert r.loc[2025, "revenue_growth"] == pytest.approx((81612.78 - 6289.44) / (73891.43 - 5959.49) - 1)
    assert r.loc[2025, "pat_growth"] == pytest.approx(20036.47 / 20190.82 - 1)
    assert r["cash_includes_discontinued"].to_dict() == {y: y in (2024, 2025) for y in range(2020, 2027)}
    assert r.loc[2026, "lease_liabilities"] == pytest.approx(212.84) and np.isnan(r.loc[2023, "lease_liabilities"])
    assert reported_figures(s.fin).loc[2025, "reported_profit_after_tax"] == 35052.48
    assert growth_summary(s.fin, (5,), s.originals, s.breaks)["5y_cagr"].notna().all()


# ---- which of two filings of one year wins, and changed year ends

BSE = "standalone_MC2025-2026_Integrated_Finance_Ind_As_504903_{}.xml"


@pytest.mark.parametrize("name,end,day", [
    ("x_500875_126202518537.xml", (2025, 3, 31), (2025, 6, 12)),
    ("x_504903_16112026122417.xml", (2026, 3, 31), (2026, 11, 16)),
    ("x_504903_305202619553.xml.gz", (2026, 3, 31), (2026, 5, 30)),
    ("x_500002_04032026102723.xml", (2025, 12, 31), (2026, 3, 4)),
    ("x_500875_126202518537_IFIndAs.html", (2025, 3, 31), (2025, 6, 12)),
    ("x_500180_28042026113318_IFBanking.html", (2026, 3, 31), (2026, 4, 28)),
    ("x_500875_126202518537.xml (#41)", (2025, 3, 31), (2025, 6, 12)),      # a name stored twice
    ("x_500002_1112026101010.xml", (2025, 12, 31), (2026, 1, 11)),          # 11 January, not 1 November
    ("x_500002_1112026101010.xml", (2026, 3, 31), (2026, 11, 1)),           # after a March year end, only that
    ("INDAS_83625_648228_26042022054246_WEB.xml", (2022, 3, 31), (2022, 4, 26)),
    ("itc_2026.xml", (2026, 3, 31), None),
    ("x_500875_126202518537.xml", (2026, 3, 31), None),                     # before the period's end: not a date
])
def test_upload_day_from_the_file_name(name, end, day):
    assert upload_date(name, date(*end)) == (day and date(*day))


def results(name, revenue, end=date(2026, 3, 31)):
    f = filing("results", end.year, pl={end.year: profit(revenue, 10)})[1]
    f.doc.period_end = end
    return name, f


@pytest.mark.parametrize("backwards", [False, True])
def test_a_revision_wins_whatever_the_order_of_the_files(backwards):
    original, revised = BSE.format("305202619553"), BSE.format("16112026122417")     # by name the original is last
    files = [results(original, 100), results(revised, 200)]
    s = merge("X", CON, files[::-1] if backwards else files)
    assert s.fin["revenue"].tolist() == [200]
    assert s.sources[PL, 2026].file == revised
    assert [(r.value, r.used) for r in s.replaced if r.field == "revenue"] == [(100, 200)]
    assert any(revised in w and FILINGS_DIFFER in w for w in s.warnings)


def test_the_file_given_last_wins_on_the_same_day_or_without_a_date():
    html, xml = BSE.format("305202619553_IFIndAs").replace(".xml", ".html"), BSE.format("305202619553")
    assert merge("X", CON, [results(html, 100), results(xml, 90)]).fin["revenue"].tolist() == [90]
    assert merge("X", CON, [results("a.xml", 100), results("b.xml", 90)]).fin["revenue"].tolist() == [90]
    assert merge("X", CON, [results(xml, 100), results("by_hand.xml", 90)]).fin["revenue"].tolist() == [90]
    assert merge("X", CON, [results("by_hand.xml", 90), results(xml, 100)]).fin["revenue"].tolist() == [100]


def test_an_annual_report_still_beats_a_later_upload_of_results():
    report = filing("annual_report", 2026, pl={2026: profit(120, 12)})
    s = merge("X", CON, [results(BSE.format("16112026122417"), 121), report])
    assert s.fin["revenue"].tolist() == [120]


def test_a_changed_year_end_gets_a_warning_and_changes_no_figure():
    ends = (date(2021, 12, 31), date(2022, 12, 31), date(2024, 3, 31), date(2025, 3, 30))
    s = merge("X", CON, [results(f"{d}.xml", 100, d) for d in ends])
    found = [w for w in s.warnings if YEAR_END_CHANGED in w]
    assert len(found) == 1 and found[0].startswith("FY2024") and "from December to March" in found[0]
    assert s.fin["revenue"].tolist() == [100] * 4
    steady = merge("X", CON, [results(f"{y}.xml", 100, date(y, 3, 31)) for y in (2022, 2023, 2024)])
    assert not any(YEAR_END_CHANGED in w for w in steady.warnings)
