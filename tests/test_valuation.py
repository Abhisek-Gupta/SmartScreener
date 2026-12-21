"""Settings, inputs and report of the valuation. One company with round figures: revenue grows 10 % a
year to 1,000; free cash flow before leases is 12 % of revenue, after leases 10 %. All of its finance
costs are lease interest, so that no tax is saved on borrowings unless a test says so."""

import json
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from finlib.market import MarketDataError, MarketSnapshot, nse_ticker, yahoo_ticker
from finlib.taxonomy import Basis, Statement
from finlib.timeseries import CompanySeries, SourceRef
from finlib.valuation.__main__ import main
from finlib.valuation import inputs
from finlib.valuation.dcf import run_dcf
from finlib.valuation.inputs import Dividends, build_case
from finlib.valuation.methods.dcf import DCFBuilder
from finlib.valuation.report import build_report, render, with_market
from finlib.valuation.settings import BASE_METHODS, GROWTH_METHODS, SPECS, Level, SettingError, Settings, parse_value, read_settings
from finlib.valuation.store import read_record, rebuild_index, repeat, save

YEARS = list(range(2021, 2027))
TODAY = date(2026, 6, 30)


def company(**changes) -> CompanySeries:
    revenue = np.array([1000 / 1.1 ** (2026 - y) for y in YEARS])
    data = dict(
        revenue=revenue, other_income=0.0, finance_costs=8.0, depreciation=0.05 * revenue, profit_before_exceptional=0.2 * revenue,
        profit_before_tax=0.2 * revenue, total_tax=0.05 * revenue, profit_after_tax=0.15 * revenue, profit_discontinued=0.0,
        pat_owners=0.135 * revenue, pat_nci=0.015 * revenue, eps_basic=0.135 * revenue / 10, eps_diluted=0.135 * revenue / 10.2,
        paid_up_capital=100.0, face_value=10.0, total_assets=1000.0, total_equity=600.0, equity_owners=580.0, non_controlling_interest=20.0,
        borrowings_noncurrent=100.0, borrowings_current=0.0, lease_liabilities_noncurrent=40.0, lease_liabilities_current=10.0,
        lease_interest=8.0, cash_and_equivalents=50.0, other_bank_balances=0.0, investments_current=0.0, investments_noncurrent=60.0,
        inventories=0.1 * revenue, trade_receivables=0.1 * revenue, trade_payables=0.05 * revenue,
        cfo=0.17 * revenue, capex=-0.05 * revenue, lease_payments=-0.02 * revenue, interest_paid=-8.0, dividends_paid=-0.0675 * revenue)
    fin = pd.DataFrame(data | changes, index=pd.Index(YEARS, name="fiscal_year"), dtype=float)
    return CompanySeries("ACME", Basis.CONSOLIDATED, fin, pd.DataFrame(), year_ends={y: date(y, 3, 31) for y in YEARS})


def settings(**kw) -> Settings:
    return Settings().with_values(**({"wacc": "12%", "value_date": "balance_sheet"} | kw))


def case(series=None, actions=(), **kw):
    return build_case(series or company(), settings(**kw), actions, today=TODAY)


# --------------------------------------------------------------------------- settings

def test_values_are_checked():
    assert parse_value("growth", "12%") == parse_value("growth", " 0.12 ") == 0.12
    assert parse_value("growth_path", "10%;0.05; 2%") == (0.1, 0.05, 0.02)
    assert parse_value("exclude_years", "FY2024;2021") == (2021, 2024)
    assert parse_value("base_fcf", "-1,250.5") == -1250.5
    for name, bad in (("growth", "12"), ("growth", "1"), ("growth", "nan"), ("base_method", "magic"), ("base_years", "4.5"), ("base_years", "2"),
                      ("price", "0"), ("price_date", "31-03-2026"), ("growth_path", ""), ("nonsense", "1"), ("beta", "x")):
        with pytest.raises(SettingError, match=name):
            parse_value(name, bad)


def test_every_default_is_valid():
    for name, spec in SPECS.items():
        if spec.default is not None:
            assert parse_value(name, spec.default) == spec.default, name


def test_closer_settings_win(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("symbol,setting,value,as_of,source,note\n*,risk_free,7%,2026-06-01,bond,\n*,base_fcf,50,,,\n"
                    "acme,risk_free,7.5%,2026-06-02,bond,\nOTHER,beta,2,,,\n\nACME,base_method,latest,,,\n")
    s = read_settings(path, "ACME")
    assert s.get("risk_free") == 0.075 and s.given["risk_free"].as_of == date(2026, 6, 2) and s.get("beta") == 1.0
    assert s.closest("base_fcf", "base_method") == "base_method"                    # the company's method before the number for all
    s = s.with_values(base_fcf="80", base_method="avg3")
    assert s.closest("base_fcf", "base_method") == "base_fcf"                       # same distance: the number
    assert s.with_values(Level.ALL, risk_free="1%").get("risk_free") == 0.075


@pytest.mark.parametrize("row, message", [("ACME,groth,5%", "line 2.*unknown"), ("OTHER,growth,5", "line 2.*5%"), (",growth,5%", "symbol"),
                                          ("ACME,growth,5%\nACME,growth,6%", "line 3.*twice")])
def test_errors_in_the_file_name_the_line(tmp_path, row, message):
    path = tmp_path / "a.csv"
    path.write_text("symbol,setting,value\n" + row + "\n")
    with pytest.raises(SettingError, match=message):
        read_settings(path, "ACME")


# --------------------------------------------------------------------------- inputs

def test_defaults_by_hand():
    c = case()
    i = c.inputs
    assert c.status == "usable" and c.reasons == []
    assert i.base_fcf == pytest.approx(100) and i.high_growth == pytest.approx(0.10) and i.terminal_growth == 0.05
    assert (i.total_debt, i.cash, i.investments, i.minority) == (100, 50, 60, 20) and i.minority_share == pytest.approx(0.1)
    assert i.shares_cr == pytest.approx(10.2)
    # The same value in plain arithmetic
    fcf, value = 100.0, 0.0
    for year, g in enumerate([0.10] * 5 + [0.09, 0.08, 0.07, 0.06, 0.05], start=1):
        fcf *= 1 + g
        value += fcf / 1.12 ** year
    value += fcf * 1.05 / 0.07 / 1.12 ** 10
    assert run_dcf(i).value_per_share == pytest.approx((value - 100 + 50 + 60) * 0.9 / 10.2)


@pytest.mark.parametrize("kw, expected", [
    ({"base_method": "latest"}, 100), ({"base_method": "avg3"}, 0.1 * (1000 + 1000 / 1.1 + 1000 / 1.21) / 3),
    ({"base_method": "avg5"}, 20 * sum(1.1 ** -k for k in range(5))), ({"base_method": "normalised"}, 100),
    # EBIT 208 × 75 % + depreciation 50 − capex 50 − working capital 150/11 − leases 20
    ({"base_method": "nopat"}, 156 - 150 / 11 - 20),
    ({"lease_method": "ignore"}, 120), ({"base_fcf": "77"}, 77), ({"base_margin": "8%"}, 80)])
def test_starting_cash_flow(kw, expected):
    assert case(**kw).inputs.base_fcf == pytest.approx(expected)


def test_tax_saved_on_interest_is_not_in_the_cash_flow():
    """A4: the WACC uses the cost of debt after tax, so the saving must not be counted again. 25 % of 80 − 8."""
    indebted = company(finance_costs=80.0)
    for method, gross in (("latest", 100), ("normalised", 100), ("avg3", 0.1 * (1000 + 1000 / 1.1 + 1000 / 1.21) / 3)):
        assert case(indebted, base_method=method).inputs.base_fcf == pytest.approx(gross - 18)
    c = case(indebted)
    assert c.history["interest_tax_saving"].tolist() == pytest.approx([18] * 6)
    assert c.inputs.base_fcf == pytest.approx(100 - 18 * np.mean([1.1 ** k for k in range(5)]))      # a share of each year's revenue
    assert next(x.value for x in c.lines if x.name == "interest_tax_saving") == pytest.approx(18)
    assert case(indebted, base_method="latest", tax_rate="30%").inputs.base_fcf == pytest.approx(100 - 21.6)
    assert case(indebted, base_fcf="77").inputs.base_fcf == 77                      # an entered number is used as it is
    # EBIT × (1 − tax) has no such saving in it: only EBIT itself moves with the finance costs.
    assert case(indebted, base_method="nopat").inputs.base_fcf == pytest.approx((208 + 72) * 0.75 - 150 / 11 - 20)


def test_years_left_out_and_number_of_years():
    cfo = company().fin["cfo"].to_numpy().copy()
    cfo[3] *= 3                                                                     # FY2024
    assert case(company(cfo=cfo)).inputs.base_fcf > 150
    assert case(company(cfo=cfo), exclude_years="FY2024").inputs.base_fcf == pytest.approx(100)
    cfo[0] *= 3
    assert case(company(cfo=cfo), exclude_years="2024", base_years="4").inputs.base_fcf == pytest.approx(100)


def test_growth_methods_and_limits():
    for method in ("revenue", "profit", "eps", "fcf"):
        assert case(growth_method=method).inputs.high_growth == pytest.approx(0.10), method
    roe = np.mean([0.135 * 1000 / 1.1 ** k / 580 for k in range(3)])
    assert case(growth_method="sustainable").inputs.high_growth == pytest.approx(roe * 0.5, rel=1e-6)
    assert case(growth_max="6%").inputs.high_growth == 0.06
    fast = case(growth="18%", growth_method="eps")
    assert fast.inputs.high_growth == 0.18 and any("above the limit" in n for n in fast.notes)
    path = case(growth_path="20%;10%;5%")
    assert run_dcf(path.inputs).growth.tolist() == [0.2, 0.1, 0.05]


def test_growth_does_not_cross_a_merger_or_a_break():
    owners = company().fin["pat_owners"].to_numpy()
    merged = company(paid_up_capital=[70.0] + [100.0] * 5, eps_basic=owners / [7, 8, 10, 10, 10, 10])      # during FY2022
    c = case(merged)
    assert "FY2023 to FY2026" in next(line.source for line in c.lines if line.name == "growth")
    s = company()
    s.breaks = frozenset({(Statement.PL, 2024)})
    c = case(s)
    assert c.status == "weak" and any("growth could not be measured" in r for r in c.reasons)     # D2b
    assert case(s, growth="5%").status == "usable"


def test_discount_rate_from_its_parts():
    parts = dict(risk_free="7%", equity_premium="6%", beta="1.2", price="100")
    c = build_case(company(), Settings().with_values(as_of=TODAY, **parts), today=TODAY)
    ke, weight = 0.07 + 1.2 * 0.06, 100 / (100 + 1000)                              # 10 crore shares at ₹100
    assert c.inputs.wacc == pytest.approx(ke * (1 - weight) + 0.08 * 0.75 * weight)
    assert c.inputs.roll_factor == pytest.approx((1 + ke) ** (91 / 365))            # 31 March to 30 June
    entered = Settings().with_values(Level.COMPANY, wacc="11%").with_values(Level.ALL, risk_free="7%", equity_premium="6%")
    assert build_case(company(), entered, today=TODAY).inputs.wacc == 0.11
    closer = entered.with_values(beta="1")                                          # a part given for this run
    assert build_case(company(), closer, today=TODAY).inputs.wacc != 0.11


def test_carrying_forward_warns_about_dividends_paid_since():
    """B1: nothing is subtracted unless it is entered, and the report must say so."""
    def notes(**kw):
        return [n for n in build_case(company(), settings(value_date="price_date", price="150", price_date="2026-06-30", **kw), today=TODAY).notes
                if "dividends_since" in n]
    assert len(notes()) == 1 and "91 days" in notes()[0] and "₹6.75 per share" in notes()[0]
    assert notes(dividends_since="0") == notes(dividends_since="5") == []
    assert not [n for n in case(price="150").notes if "dividends_since" in n]           # value at the balance sheet date


def test_growth_from_results_files_is_marked():
    s = company()
    s.sources = {(Statement.PL, y): SourceRef("results" if y < 2023 else "annual_report", y) for y in YEARS}
    assert s.unchecked_growth == {2022}                                                 # nothing before FY2021
    source = next(line.source for line in case(s).lines if line.name == "growth")
    assert "FY2022 from results files" in source


def test_missing_discount_rate_stops_but_shows_the_rest():
    c = build_case(company(), today=TODAY)
    assert c.status == "incomplete" and c.inputs is None and "risk_free" in c.reasons[0]
    assert c.bases["margin5"] == pytest.approx(100) and len(c.lines) >= 6


def test_old_or_undated_market_rates_are_noted():
    old = Settings().with_values(Level.ALL, date(2026, 1, 1), risk_free="7%").with_values(Level.ALL, equity_premium="6%")
    notes = " ".join(build_case(company(), old, today=TODAY).notes)
    assert "risk_free is from 2026-01-01" in notes and "equity_premium has no date" in notes


def test_terminal_growth_and_exit_multiple():
    low = dict(risk_free="4%", equity_premium="6%")
    assert case(**low).inputs.terminal_growth == 0.04                               # default, limited to the risk-free rate
    entered = case(**low, terminal_growth="4.5%")
    assert entered.inputs.terminal_growth == 0.045 and any("terminal growth" in n for n in entered.notes)
    c = case(exit_multiple="9")
    assert c.inputs.exit_multiple == 9 and c.inputs.base_ebitda == pytest.approx(258 - 20)
    assert case(exit_multiple="9", terminal_method="gordon").inputs.exit_multiple is None
    assert "needs exit_multiple" in case(terminal_method="multiple").reasons[0]
    refused = case(terminal_growth="12%")
    assert refused.status == "incomplete" and "must be below WACC" in refused.reasons[0]


def test_balance_sheet_methods():
    assert case(investments_method="exclude").inputs.investments == 0 and case(investments="500").inputs.investments == 500
    book, share, own = case(minority_method="book").inputs, case(minority_method="profit_share").inputs, case(minority="33").inputs
    assert (book.minority, book.minority_share) == (20, 0) and (share.minority, round(share.minority_share, 6)) == (0, 0.1)
    assert (own.minority, own.minority_share) == (33, 0)
    assert case(shares_method="basic").inputs.shares_cr == 10 and case(shares_method="average").inputs.shares_cr == pytest.approx(10)
    assert case(shares="12").inputs.shares_cr == 12
    assert (case(debt="1", cash="2").inputs.total_debt, case(debt="1", cash="2").inputs.cash) == (1, 2)


def test_debt_that_is_not_tagged_stops_the_valuation():
    """A8: without it the company would look free of debt."""
    c = case(company(borrowings_noncurrent=np.nan))
    assert c.status == "incomplete" and len(c.reasons) == 1 and "not tagged" in c.reasons[0] and "enter debt" in c.reasons[0]
    assert c.investments == 60 and np.isnan(c.enterprise_value_at(1000))
    assert case(company(borrowings_noncurrent=np.nan), debt="100").inputs.total_debt == 100
    # Not knowing the debt must never raise the cash flow: lease interest inside interest paid is still deducted.
    known, unknown = (case(company(interest_paid=-16.0, **kw), debt="100") for kw in ({}, {"borrowings_noncurrent": np.nan}))
    assert known.history["lease_cost"].iloc[-1] == pytest.approx(28)
    assert unknown.inputs.base_fcf <= known.inputs.base_fcf + 1e-9


def test_other_bank_balances_have_their_own_line():
    """A5: shown apart, with the same value."""
    r = build_report(company(cash_and_equivalents=20.0, other_bank_balances=30.0), settings(), today=TODAY)
    assert r.case.inputs.cash == 50 and r.case.other_bank_balances == 30
    assert r.result.value_per_share == build_report(company(), settings(), today=TODAY).result.value_per_share
    bridge = render(r).split("FROM CASH FLOW TO VALUE")[1]
    amount = lambda label: bridge.split(label)[1].split()[0]  # noqa: E731
    assert (amount("+ Cash and current investments"), amount("+ Other bank balances")) == ("20", "30")
    entered = case(company(other_bank_balances=30.0), cash="25")
    assert entered.inputs.cash == 25 and entered.other_bank_balances == 0


@pytest.mark.parametrize("kw", [{}, {"minority_method": "book"}, {"investments": "200", "debt": "300", "cash": "10"}])
def test_multiples_use_the_bridge_of_the_dcf(kw):
    """A2: at a price equal to the value, the market's enterprise value is the DCF's."""
    c = case(shares_method="basic", **kw)
    r = run_dcf(c.inputs)
    assert c.enterprise_value_at(r.value_per_share * c.shares_basic) == pytest.approx(r.enterprise_value)
    report = build_report(company(), settings(price="150", **kw), today=TODAY)
    assert report.multiples["enterprise_value"] == pytest.approx(report.case.enterprise_value_at(1500))


def test_split_after_the_year_end():
    split = [(date(2026, 5, 10), 5.0)]
    assert case(actions=split).inputs.shares_cr == pytest.approx(51)
    assert case(actions=split, price="20", price_date="2026-04-30").inputs.shares_cr == pytest.approx(10.2)     # price from before it


def test_price_for_this_run_does_not_take_an_older_date_from_the_file():
    s = Settings().with_values(Level.COMPANY, price="90", price_date="2026-04-30")
    assert s.price_day(TODAY) == date(2026, 4, 30)
    assert s.with_values(as_of=TODAY, price="95").price_day(TODAY) == TODAY


def test_no_balance_sheet():
    gone = {n: [*company().fin[n][:-1], np.nan] for n in ("total_assets", "total_equity", "equity_owners", "borrowings_noncurrent",
                                                          "borrowings_current", "cash_and_equivalents", "other_bank_balances",
                                                          "investments_current", "investments_noncurrent")}
    c = case(company(**gone))
    assert c.status == "incomplete" and len(c.reasons) == 3 and all("no balance sheet for FY2026" in r for r in c.reasons)
    assert case(company(**gone), debt="100", cash="50", investments="0").inputs is not None


# --------------------------------------------------------------------------- how far a result can be trusted

def with_margins(*margins):
    revenue = company().fin["revenue"].to_numpy()
    return company(cfo=(np.array(margins) + 0.07) * revenue)


def test_one_negative_year_is_weak_two_are_not_meaningful():
    assert case(with_margins(0.1, 0.1, 0.1, -0.01, 0.1, 0.1)).status == "weak"
    bad = with_margins(0.1, 0.1, -0.01, -0.01, 0.1, 0.1)
    c = case(bad)
    assert c.status == "not meaningful" and "FY2023, FY2024" in c.reasons[0]
    assert case(bad, base_method="latest").status == "not meaningful"               # another method does not change the past
    own = case(bad, base_fcf="90")
    assert own.status == "weak" and "entered" in own.reasons[0] and own.base_sd == 0


def test_other_signs_of_a_weak_result():
    assert "depends on the method" in case(with_margins(0.05, 0.05, 0.05, 0.05, 0.05, 0.15)).reasons[0]
    assert "discontinued" in case(company(profit_discontinued=[0, 0, 0, 10, 0, 0])).reasons[0]
    assert "at book value" in case(investments="5000").reasons[0]
    assert "enterprise value" in case(wacc="6.5%", min_wacc_gap="1%").reasons[0]
    near = case(wacc="6.5%")                                                     # D4b: 1.5 points above the terminal growth
    assert near.status == "not meaningful" and "min_wacc_gap" in near.reasons[0]
    late = build_case(company(), settings(), today=date(2027, 8, 1))
    assert "15 months" in late.reasons[0]


def test_lease_payments_not_tagged():
    paid = company().fin["lease_payments"].to_numpy().copy()
    paid[4] = 0.0                                                                   # results files fill untagged lines with 0
    c = case(company(lease_payments=paid))
    assert c.inputs.base_fcf == pytest.approx(100) and 2025 not in _years(c) and "FY2025" in c.notes[0]


def _years(c):
    return [int(y) for y in c.history.index[c.history["fcf"].notna()]]


# --------------------------------------------------------------------------- report

def test_report_shows_the_range_alternatives_and_defaults():
    r = build_report(company(), settings(base_method="avg3", price="150"), today=TODAY)
    assert r.low < r.result.value_per_share < r.high
    by_method = {a.method: a.value for a in r.base_methods}
    assert by_method["avg3"] == pytest.approx(r.result.value_per_share) and by_method["latest"] > by_method["avg3"]
    assert r.settings.changed() == ["base_method", "value_date"]                    # the WACC has no default
    assert r.defaults.result.inputs.base_fcf == pytest.approx(100)
    assert r.multiples["market_cap"] == pytest.approx(1500)
    text = render(r)
    assert "base_method=avg3" in text and "not a recommendation" in text
    json.dumps(r.to_dict(), allow_nan=False)


def test_value_is_hidden_everywhere_if_not_meaningful():
    bad = with_margins(0.1, 0.1, -0.01, -0.01, 0.1, 0.1)
    r = build_report(bad, settings(price="150"), today=TODAY)
    assert not r.shown and r.low is None and r.implied is None and r.monte_carlo is None
    assert all(a.value is None for a in r.base_methods + r.growth_methods)
    d = r.to_dict()
    assert d["value"] is None and d["projection"] is None and d["multiples"]["pe"] > 0
    assert "Value per share: none" in render(r)
    shown = build_report(bad, settings(price="150", unreliable="show"), today=TODAY)
    assert shown.shown and "NOT MEANINGFUL" in render(shown)


def test_market_snapshot():
    snap = MarketSnapshot("ACME.NS", date(2026, 6, 29), 150.0, 50.0, 7500.0)
    s = with_market(settings(value_date="price_date"), snap)
    r = build_report(company(), s, today=TODAY, snapshot=snap)
    assert r.case.inputs.market_price == 150 and any("look for a split" in n for n in r.notes)
    assert with_market(settings(price="99"), snap).get("price") == 99
    assert nse_ticker("itc") == "ITC.NS" and nse_ticker("X.BO") == "X.BO"
    assert nse_ticker("500012", {"500012": "ANDHRAPET"}) == "ANDHRAPET.BO"      # Yahoo knows no numeric BSE codes
    with pytest.raises(MarketDataError, match="short name"):
        nse_ticker("599999", {})
    assert yahoo_ticker("ITC", "ITC", "500875") == "ITC.NS" and yahoo_ticker(None, "andhrapet", "500012") == "ANDHRAPET.BO"


# --------------------------------------------------------------------------- command line

@pytest.fixture
def imported(tmp_path, capsys):
    from finlib.sources.__main__ import main as import_main
    from tests.test_xbrl_map import annual
    table, folder, out = tmp_path / "t.csv", tmp_path / "in", tmp_path / "out"
    table.write_text("SYMBOL,NAME OF COMPANY,ISIN NUMBER,FACE VALUE\nACME,Acme Limited,INE1,1\n")
    folder.mkdir()
    (folder / "a.xml").write_bytes(annual().text("NameOfCompany", "D", "ACME LTD").text("CorporateIdentityNumber", "D", "L1").xml())
    import_main(["--folder", str(folder), "--csv-dir", str(out), "--companies", str(table)])
    capsys.readouterr()
    return out, ["--data", str(out), "--assumptions", str(tmp_path / "none.csv"), "--actions", str(tmp_path / "none.csv"),
                 "--dividends", str(tmp_path / "none.csv")]


def test_command_line(imported, capsys, monkeypatch):
    out, args = imported
    monkeypatch.setattr("finlib.valuation.__main__.fetch_snapshot", lambda s: pytest.fail("no fetching with --offline"))
    args = [*args, "--offline"]
    assert main(["ACME", *args]) == 1                                               # two years only, and no discount rate
    assert "INCOMPLETE" in capsys.readouterr().out and not (out / "ACME" / "valuation_ACME").exists()   # kept only on request
    assert main(["ACME", "--save", *args]) == 1
    assert "Saved in" in capsys.readouterr().out
    folder = next((out / "ACME" / "valuation_ACME").iterdir())
    record = read_record(folder)
    assert record["status"] == "incomplete" and len(record["source_files"]["a.xml"]) == 64
    assert main(["NOPE", *args]) == 2 and "not among the imported companies" in capsys.readouterr().err
    assert main(["ACME", "--set", "groth=5%", *args]) == 2 and "unknown setting" in capsys.readouterr().err
    assert main(["--settings"]) == 0 and "base_method" in capsys.readouterr().out
    assert len(pd.read_csv(out / "runs.csv")) == 1


def test_price_is_fetched_unless_it_fails(imported, capsys, monkeypatch):
    out, args = imported
    # A price of today: an older one than price_stale_days is set aside (D5), as in the portal.
    monkeypatch.setattr("finlib.valuation.__main__.fetch_snapshot", lambda s: MarketSnapshot("ACME.NS", date.today(), 150.0))
    main(["ACME", "--save", *args])
    main(["ACME", "--set", "price=99", "--save", *args])

    def fail(symbol):
        raise MarketDataError("no internet")
    monkeypatch.setattr("finlib.valuation.__main__.fetch_snapshot", fail)
    capsys.readouterr()
    main(["ACME", "--save", *args])
    assert "no market data fetched: no internet" in capsys.readouterr().out
    runs = pd.read_csv(out / "runs.csv")
    assert runs["price"].tolist()[:2] == [150, 99] and np.isnan(runs["price"][2])


def test_command_line_values_as_the_portal(imported, tmp_path, capsys, monkeypatch):
    """The command line runs value_report, as the portal does: D5 (old price), D12 (dividends file) and D1 (checks)."""
    from finlib.sources.batch import failed_checks, load_company
    out, args = imported
    monkeypatch.setattr("finlib.valuation.__main__.fetch_snapshot", lambda s: MarketSnapshot("ACME.NS", date(2020, 1, 2), 150.0))
    paid = tmp_path / "dividends.csv"
    paid.write_text("symbol,ex_date,amount,source,known_until,text\nACME,2019-08-01,2.5,nse,2020-01-31,Dividend\n")
    args = [a if a != str(tmp_path / "none.csv") or n < 6 else str(paid) for n, a in enumerate(args)]
    main(["ACME", *args])
    text = capsys.readouterr().out
    assert "is more than 30 days old (price_stale_days)" in text and "no price: nothing is compared" in text
    from finlib.valuation.__main__ import read_dividends
    assert read_dividends(paid) == ({"ACME": Dividends(((date(2019, 8, 1), 2.5),), date(2020, 1, 31))}, date(2020, 1, 31))
    assert failed_checks(out, load_company(out, "ACME")) == 0


# --------------------------------------------------------------------------- saved runs

NOW = datetime(2026, 6, 30, 15, 30, 12, tzinfo=timezone.utc)


def test_a_saved_run_can_be_repeated_exactly(tmp_path):
    snap = MarketSnapshot("ACME.NS", date(2026, 6, 29), 150.0, 10.0, 1500.0)
    given = with_market(Settings().with_values(Level.ALL, date(2026, 6, 1), "bond", risk_free="7%", equity_premium="6%")
                        .with_values(base_method="avg3", growth_path="10%;9%;8%", exclude_years="2022"), snap)
    r = build_report(company(), given, [(date(2026, 5, 10), 2.0)], today=TODAY, snapshot=snap)
    record = read_record(save(r, tmp_path, NOW))
    again = repeat(record, company())
    np.testing.assert_array_equal(again.monte_carlo.value_per_share, r.monte_carlo.value_per_share)
    assert again.to_dict() == {k: v for k, v in record.items() if k not in ("format", "run_at", "code")}
    assert record["settings"]["beta"] == {"value": 1.0, "level": "default", "as_of": None, "source": "", "note": ""}
    assert record["settings"]["risk_free"]["source"] == "bond" and record["market"]["price"] == 150
    assert set(record["settings"]) == set(SPECS)


def test_a_repeated_run_keeps_the_defaults_of_its_time(tmp_path):
    record = read_record(save(build_report(company(), settings(), today=TODAY), tmp_path, NOW))
    record["settings"]["terminal_growth"]["value"] = 0.04                           # as if that had been the default then
    again = repeat(record, company())
    assert again.case.inputs.terminal_growth == 0.04 and not again.settings.is_given("terminal_growth")


def test_tables_agree_with_the_record(tmp_path):
    r = build_report(company(), settings(price="150"), today=TODAY)
    folder = save(r, tmp_path, NOW, full=True)
    record = read_record(folder)
    table = {p.name: pd.read_csv(p) for p in folder.glob("*.csv*")}
    assert table["projection.csv"]["pv_fcf"].sum() == pytest.approx(record["value"]["sum_pv_fcf"])
    assert table["projection.csv"]["fiscal_year"].tolist() == list(range(2027, 2037))
    mc = record["monte_carlo"]
    assert table["monte_carlo.csv"]["runs"].sum() + mc["below_histogram"] + mc["above_histogram"] == mc["runs"] == 100_000
    assert len(table["monte_carlo_sample.csv"]) == 2000 and len(table["monte_carlo_full.csv.gz"]) == 100_000
    assert table["monte_carlo_full.csv.gz"]["value_per_share"].median() == pytest.approx(mc["percentiles"]["50"])
    used = table["methods.csv"].query("used")
    assert used["method"].tolist() == ["margin5", "revenue"]
    assert used["value_per_share"].tolist() == pytest.approx([record["value"]["base"]] * 2)
    row = pd.read_csv(tmp_path / "runs.csv").iloc[0]
    assert row["value_base"] == pytest.approx(record["value"]["base"]) and row["folder"] == "ACME/valuation_ACME/2026-06-30_153012"
    assert len(table["sensitivity.csv"]) == 20


def test_hidden_values_are_in_no_file(tmp_path):
    bad = with_margins(0.1, 0.1, -0.01, -0.01, 0.1, 0.1)
    folder = save(build_report(bad, settings(price="150"), today=TODAY), tmp_path, NOW)
    assert {p.name for p in folder.iterdir()} == {"valuation.json", "history.csv", "methods.csv", "inputs.csv"}
    assert pd.read_csv(folder / "methods.csv")["value_per_share"].isna().all()
    record, row = read_record(folder), pd.read_csv(tmp_path / "runs.csv").iloc[0]
    assert record["value"] is record["monte_carlo"] is record["sensitivity"] is record["implied_growth"] is None
    assert row[["value_low", "value_base", "value_high", "mc_p50", "upside"]].isna().all() and "negative" in row["reasons"]


def test_runs_are_never_overwritten_and_the_index_can_be_rebuilt(tmp_path):
    r = build_report(company(), settings(), today=TODAY)
    first, second = save(r, tmp_path, NOW), save(r, tmp_path, NOW)                  # within one second
    assert first != second and (first / "valuation.json").exists()
    index = tmp_path / "runs.csv"
    before = index.read_text()
    index.unlink()
    save(r, tmp_path, NOW.replace(hour=16))
    assert index.read_text().startswith(before) and len(pd.read_csv(index)) == 3
    index.write_text("old,columns\n1,2\n")
    save(r, tmp_path, NOW.replace(hour=17))
    assert len(pd.read_csv(index)) == 4 and rebuild_index(tmp_path) == 4


def test_a_failed_save_leaves_nothing_behind(tmp_path, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(pd.DataFrame, "to_csv", fail)
    with pytest.raises(OSError, match="disk full"):
        save(build_report(company(), settings(), today=TODAY), tmp_path, NOW)
    assert list((tmp_path / "ACME" / "valuation_ACME").iterdir()) == [] and not (tmp_path / "runs.csv").exists()


@pytest.mark.parametrize("year,warned", [(2026, True), (2023, False)])
def test_doubtful_face_value_of_the_latest_year_is_in_the_notes_of_the_value(year, warned):
    series = company()
    series.fin.loc[year, "face_value"] = 4045.0
    out = build_case(series, settings(), face_value=10.0, today=TODAY)
    assert any("EPS confirms it" in n for n in out.notes) is warned
    assert out.shares_basic == pytest.approx(10.0)                                  # EPS confirms the list's ₹10


@pytest.mark.parametrize("year, warned", [(2026, True), (2022, False)])
def test_doubtful_capital_of_the_latest_year_is_in_the_notes_of_the_value(year, warned):
    series = company(equity_share_capital=100.0)
    series.fin.loc[year, "paid_up_capital"] = 10.0
    out = build_case(series, settings(), today=TODAY)
    assert any("paid-up capital filed as" in n and "EPS confirms it" in n for n in out.notes) is warned
    if warned:
        assert out.shares_basic == pytest.approx(10.0)                              # the balance sheet's, which EPS confirms


def test_sustainable_growth_keeps_the_year_of_a_loss():
    series = company()
    series.fin.loc[2025, ["pat_owners", "profit_after_tax"]] = -100.0
    equity = series.fin["equity_owners"]
    kept = [(series.fin.loc[y, "pat_owners"] - abs(series.fin.loc[y, "dividends_paid"])) / equity[y] for y in (2024, 2025, 2026)]
    assert np.mean(kept) < 0
    assert case(series, growth_method="sustainable", growth_min="-50%").inputs.high_growth == pytest.approx(np.mean(kept))


@pytest.mark.parametrize("given, growths, bases", [
    ({}, {"default"}, {"margin5", "avg3", "latest"}),                       # three bases are for the check of the spread
    ({"growth_method": "profit", "base_method": "nopat"}, {"profit"}, {"nopat", "margin5", "avg3", "latest"}),
    ({"growth": "8%", "base_fcf": "90"}, set(), set()),
    ({"growth_path": "8%;6%;4%", "base_margin": "10%"}, set(), set()),
])
def test_only_the_methods_used_are_calculated_without_a_comparison(monkeypatch, given, growths, bases):
    if growths == {"default"}:
        growths = {SPECS["growth_method"].default}
    ran = {"growth": set(), "base": set()}
    for name in ran:
        real = getattr(DCFBuilder, name)
        monkeypatch.setattr(DCFBuilder, name, lambda self, method, _real=real, _name=name: ran[_name].add(method) or _real(self, method))
    quick = build_report(company(), settings(price="150", **given), today=TODAY, compare=False)
    assert ran == {"growth": growths, "base": bases}
    full = build_report(company(), settings(price="150", **given), today=TODAY)
    assert quick.case.lines == full.case.lines and quick.case.weak == full.case.weak and quick.implied == full.implied
    assert len(full.growth_methods) == len(GROWTH_METHODS) and len(full.base_methods) == len(BASE_METHODS)


def test_each_other_method_is_valued_without_calculating_the_rest(monkeypatch):
    real, ran = DCFBuilder.growth, []
    monkeypatch.setattr(DCFBuilder, "growth", lambda self, method: ran.append(method) or real(self, method))
    build_report(company(), settings(), today=TODAY)
    assert len(ran) == 2 * len(GROWTH_METHODS) + len(BASE_METHODS) + 1      # the list, one for each case, the defaults


# --------------------------------------------------------------------------- shares: two sources agree

@pytest.mark.parametrize("change, market, expected, why", [
    # Without EPS the yearly rule cannot decide; the market's count is the second source.
    ({"face_value": 4045.0, "eps_basic": float("nan")}, 10.2, 10.0, "exchange's face value"),       # CEAT's ₹4,045
    ({"face_value": 4045.0, "eps_basic": float("nan")}, 25.0, 100 / 4045, None),                   # nothing agrees with the market: as filed
    ({"face_value": 4045.0, "eps_basic": float("nan")}, None, 100 / 4045, None),                   # no market count: as filed
    ({"face_value": 4045.0}, None, 10.0, "EPS confirms it"),                                # EPS confirms the list's: the yearly rule
    ({"paid_up_capital": 10.0, "equity_share_capital": 100.0, "eps_basic": float("nan")}, 10.0, 10.0, "balance sheet's share capital"),   # AGI
    ({"paid_up_capital": 1e7}, 10.0, 10.0, "count behind the filed EPS"),           # a unit off by 100,000
    ({}, 11.5, 10.0, None),                                                         # a share issue since the filing: kept
    ({}, 10.4, 10.0, None),                                                         # close enough: nothing to look for
])
def test_a_filed_share_count_the_market_contradicts_gives_way_to_one_it_confirms(change, market, expected, why):
    series = company()
    for name, value in change.items():
        series.fin.loc[2026, name] = value
    out = build_case(series, settings(), face_value=10.0, today=TODAY, market_shares=market)
    assert out.shares_basic == pytest.approx(expected)
    notes = " ".join(out.notes)
    assert why in notes if why else ("shares from" not in notes and "EPS confirms" not in notes)


def test_entered_shares_are_never_replaced():
    series = company()
    series.fin.loc[2026, "face_value"] = 4045.0
    out = build_case(series, settings(shares="7"), face_value=10.0, today=TODAY, market_shares=10.0)
    assert out.shares_basic == pytest.approx(7.0)


def test_the_report_passes_the_market_count_on():
    series = company()
    series.fin.loc[2026, "face_value"] = 4045.0
    snap = MarketSnapshot("ACME.NS", TODAY, 150.0, 10.1, 1515.0, "Yahoo Finance")
    out = build_report(series, settings(price="150"), face_value=10.0, today=TODAY, snapshot=snap, compare=False, reverse=False)
    assert out.case.shares_basic == pytest.approx(10.0)
    assert not any("counts" in n and "but the filings give" in n for n in out.notes)


# --------------------------------------------------------------------------- decisions of 2026-12-17 (#55)

def _growth_source(c):
    return next(line.source for line in c.lines if line.name == "growth")


def test_a_fresh_issue_cuts_only_per_share_growth():
    """D2: shares issued for cash dilute EPS, not revenue; shares issued with no cash coming in are a merger and cut both."""
    owners = company().fin["pat_owners"].to_numpy()
    issued = dict(paid_up_capital=[70.0] + [100.0] * 5, eps_basic=owners / [7, 8, 10, 10, 10, 10])         # during FY2022
    fresh = company(**issued, share_issue_proceeds=[0, 300, 0, 0, 0, 0])
    assert "FY2021 to FY2026" in _growth_source(case(fresh))
    assert "FY2023 to FY2026" in _growth_source(case(fresh, growth_method="eps"))
    assert "FY2023 to FY2026" in _growth_source(case(company(**issued)))                     # no money raised: a merger
    no_cash_flow = company(**issued, cfo=[np.nan, np.nan] + list(0.17 * company().fin["revenue"].to_numpy()[2:]))
    assert "FY2021 to FY2026" in _growth_source(case(no_cash_flow, base_method="avg3"))      # cannot tell: no cut


def test_growth_is_the_lowest_span():
    """D4c: a trough at the start of the longest span does not set the growth."""
    revenue = company().fin["revenue"].to_numpy().copy()
    revenue[0] *= 0.6                                                               # FY2021 a trough
    c = case(company(revenue=revenue))
    assert "lowest" in _growth_source(c) and c.inputs.high_growth == pytest.approx(0.10, abs=1e-9)


def test_a_shrinking_company_fades_to_its_own_terminal_growth():
    """D4a: negative measured growth fades to terminal_growth_shrinking (0 %), not to 5 %."""
    shrinking = company(revenue=company().fin["revenue"].to_numpy()[::-1].copy())
    c = case(shrinking, growth_min="-10%")
    assert c.inputs.terminal_growth == 0.0 and "terminal_growth_shrinking" in next(l.source for l in c.lines if l.name == "terminal_growth")
    assert case(shrinking, growth_min="-10%", terminal_growth_shrinking="1%").inputs.terminal_growth == 0.01
    assert case(shrinking, growth_min="-10%", terminal_growth="3%").inputs.terminal_growth == 0.03     # entered closer: wins
    assert case(company()).inputs.terminal_growth == 0.05


def test_a_base_from_two_years_is_weak():
    """D4d: two years of cash flow give a base, marked weak; one gives none."""
    cfo = company().fin["cfo"].to_numpy().copy()
    cfo[:4] = np.nan
    c = case(company(cfo=cfo))
    assert c.inputs is not None and c.status == "weak" and any("only 2 usable years" in r for r in c.reasons)
    cfo[4] = np.nan
    assert case(company(cfo=cfo)).status == "incomplete"


def test_acquisitions_get_a_note():
    """D4e: money spent on buying businesses is noted, not deducted."""
    bought = -0.05 * company().fin["revenue"].to_numpy()                            # as much as capex
    c, plain = case(company(acquisitions=bought)), case(company())
    assert any("buying subsidiaries" in n for n in c.notes) and c.inputs.base_fcf == plain.inputs.base_fcf
    assert not any("buying subsidiaries" in n for n in case(company(acquisitions=bought * 0.1)).notes)


def test_dividends_from_the_exchanges():
    """D12: dividends listed with an ex-date after the balance sheet are subtracted; an entered figure wins; a later split divides."""
    from finlib.valuation.inputs import Dividends
    listed = Dividends(((date(2026, 2, 1), 9.0), (date(2026, 5, 10), 4.0), (date(2026, 6, 1), 2.0)), date(2026, 6, 30))
    on = dict(value_date="price_date", price="100", price_date="2026-06-30")
    c = build_case(company(), settings(**on), today=TODAY, dividends=listed)
    assert c.inputs.dividends_since == pytest.approx(6.0) and not any("Look them up" in n for n in c.notes)
    entered = build_case(company(), settings(dividends_since="1", **on), today=TODAY, dividends=listed)
    assert entered.inputs.dividends_since == 1.0
    split = build_case(company(), settings(**on), [(date(2026, 5, 20), 2.0)], today=TODAY, dividends=listed)
    assert split.inputs.dividends_since == pytest.approx(4.0 / 2 + 2.0)
    short = build_case(company(), settings(**on), today=TODAY, dividends=Dividends(listed.paid, date(2026, 6, 15)))
    assert any("after 2026-06-15" in n for n in short.notes)
    assert any("Look them up" in n for n in build_case(company(), settings(**on), today=TODAY).notes)
