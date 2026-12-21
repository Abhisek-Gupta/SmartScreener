"""The identities of banks, NBFCs and insurers (finlib/validate.py, financial_checks)."""

from __future__ import annotations

from finlib.statements import StatementData
from finlib.taxonomy import Statement
from finlib.validate import summary, validate

PL, BS = Statement.PL, Statement.BS


def data(statement, values, step=0.01):
    return StatementData(statement, [2026], None, step, {k: {2026: v} for k, v in values.items()})


def by_name(checks):
    return {c.name: c for c in checks}


def bank_pl(**changes):
    values = {"interest_earned": 800.0, "other_income": 200.0, "total_income": 1000.0, "interest_expended": 450.0, "bank_operating_expenses": 250.0,
              "operating_profit_pre_provision": 300.0, "provisions_contingencies": 60.0, "exceptional_items": 0.0, "profit_before_tax": 240.0}
    return data(PL, values | changes)


def test_a_bank_passes_its_identities():
    bs = data(BS, {"advances": 6000.0, "deposits": 8000.0, "total_assets": 10000.0, "gross_npa": 120.0, "net_npa": 30.0, "gross_npa_pct": 0.02})
    got = by_name(validate(pl=bank_pl(), bs=bs))
    names = [n for n in got if n.startswith("Bank:")]
    assert len(names) == 7 and all(got[n].passed for n in names)


def test_a_bank_that_adds_up_wrongly_fails():
    got = by_name(validate(pl=bank_pl(profit_before_tax=200.0)))
    assert got["Bank: operating profit − provisions (and exceptional items) = profit before tax"].passed is False
    got = by_name(validate(pl=bank_pl(total_income=900.0)))
    assert got["Bank: interest earned + other income = total income"].passed is False


def test_exceptional_items_may_be_in_the_banks_profit_with_either_sign_or_not_at_all():
    for pbt in (240.0, 240.0 + 40, 240.0 - 40):
        got = by_name(validate(pl=bank_pl(exceptional_items=40.0, profit_before_tax=pbt)))
        assert got["Bank: operating profit − provisions (and exceptional items) = profit before tax"].passed, pbt


def test_a_filed_zero_npa_is_not_stated_so_not_checked():
    bs = data(BS, {"advances": 6000.0, "total_assets": 10000.0, "gross_npa": 0.0, "net_npa": 0.0, "gross_npa_pct": 0.0})
    got = by_name(validate(bs=bs))
    assert not [n for n in got if "NPA" in n]
    bs = data(BS, {"advances": 6000.0, "total_assets": 10000.0, "gross_npa": 20.0, "net_npa": 30.0})
    assert by_name(validate(bs=bs))["Bank: net NPA does not exceed gross NPA"].passed is False


def test_an_nbfc_cannot_lend_more_than_it_owns():
    bs = data(BS, {"loans": 1200.0, "total_assets": 1000.0, "borrowings_total": 900.0, "debt_securities": 200.0})
    got = by_name(validate(bs=bs))
    assert got["NBFC: loans do not exceed total assets"].passed is False and got["NBFC: loans do not exceed total assets"].severity == "error"
    debt = got["NBFC: borrowings, debt securities and subordinated liabilities do not exceed total assets"]
    assert debt.passed is False and debt.severity == "warning"           # negative equity can make it true


def test_an_nbfcs_named_expense_lines_are_a_warning_not_an_error():
    pl = data(PL, {"impairment_financial_instruments": 10.0, "finance_costs": 40.0, "employee_benefits": 20.0, "other_expenses": 10.0, "total_expenses": 80.0})
    check = by_name(validate(pl=pl))["NBFC: the named expense lines add up to total expenses"]
    assert check.passed and check.severity == "warning"


def test_a_general_insurers_underwriting_result_and_a_premium_that_is_too_big():
    pl = data(PL, {"premium_earned": 800.0, "incurred_claims": 560.0, "net_commission": 60.0, "insurance_operating_expenses": 120.0,
                   "underwriting_result": 60.0, "net_premium": 900.0, "gross_premium": 850.0})
    got = by_name(validate(pl=pl))
    assert got["Insurer: premium earned − claims − commission − operating expenses = underwriting result"].passed
    assert got["Insurer: net premium does not exceed gross premium"].passed is False


def test_the_solvency_ratio_is_read_as_filed_or_as_a_hundredth():
    for filed, passed in ((2.1, True), (0.019, True), (0.8, False), (0.004, False)):
        got = by_name(validate(bs=data(BS, {"solvency_ratio": filed})))
        assert got["Insurer: solvency ratio is at least 1 (the regulator asks 1.5)"].passed is passed, filed


def test_an_ordinary_company_gets_no_financial_check():
    pl = data(PL, {"total_income": 100.0, "total_expenses": 80.0, "profit_before_exceptional": 20.0, "profit_before_tax": 20.0})
    assert not [c for c in validate(pl=pl) if c.name.split(":")[0] in ("Bank", "NBFC", "Insurer")]
    assert summary(validate(pl=pl))["failed"] == 0
