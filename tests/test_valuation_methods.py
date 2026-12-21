"""The valuation methods are plugged in (finlib/valuation/methods): the DCF is one of them, and another can be added without changing it."""

from __future__ import annotations

import pytest

from finlib.valuation.dcf import DCFResult
from finlib.valuation.inputs import Case, CaseBuilder, build_case
from finlib.valuation.methods import DCF, ValuationMethod, default_method, get_method, methods, methods_for, register
from finlib.valuation.methods import base as methods_base
from finlib.valuation.methods.dcf import DCFBuilder
from finlib.valuation.report import Report, build_report, value_report
from tests.test_valuation import TODAY, company, settings


def test_the_dcf_is_registered_and_the_default_of_every_type():
    assert methods()["dcf"] is DCF and get_method("dcf") is DCF and DCF.label == "Discounted cash flow"
    assert default_method() == default_method("bank") == default_method("insurer") == "dcf"
    assert DCF in methods_for("bank") and DCF.applies_to("nbfc")
    with pytest.raises(KeyError, match="no valuation method 'pb'"):
        get_method("pb")


def test_the_shared_builder_has_no_dcf_in_it_and_the_dcf_builder_adds_it():
    shared = {n for n in vars(CaseBuilder) if not n.startswith("__")}
    assert {"share_count", "amount", "investments", "minority", "read_history", "tax_rate"} <= shared
    assert not shared & {"base_fcf", "high_growth", "discount_rate", "terminal_growth", "run", "roll"}
    assert issubclass(DCFBuilder, CaseBuilder) and {"base_fcf", "high_growth", "discount_rate", "terminal_growth", "run"} <= set(vars(DCFBuilder))


def test_the_functions_of_before_give_what_the_class_gives():
    s = settings(price="150")
    via_function = build_report(company(), s, today=TODAY, compare=False)
    via_class = DCF().report(company(), s, today=TODAY, compare=False)
    assert via_function.method == via_class.method == "dcf"
    assert via_function.result.value_per_share == via_class.result.value_per_share and via_function.low == via_class.low
    assert build_case(company(), s, today=TODAY).inputs == DCF.build_case(company(), s, today=TODAY).inputs
    assert value_report(company(), s, today=TODAY, compare=False).to_dict()["method"] == "dcf"
    assert isinstance(via_class.result, DCFResult)


class Toy(ValuationMethod):
    """A method that is not the DCF: twice the latest profit per share, to show what a new one has to do."""

    key = "toy"
    label = "Twice the profit"
    company_types = ("bank",)

    def report(self, series, settings=None, actions=(), face_value=None, today=None, snapshot=None, compare=True, reverse=True, memo=None,
               dividends=None, failed_checks=0):
        case = Case(series.company, int(series.fin.index[-1]), None)
        out = Report(case, settings, today, series.basis.value, snapshot, method=self.key)

        class Result:
            value_per_share = 2 * float(series.fin["eps_basic"].iloc[-1])
            upside = None

            def summary(self):
                return {"value_per_share": self.value_per_share, "upside": None}

        out.result, out.low, out.high = Result(), 0.9 * Result.value_per_share, 1.1 * Result.value_per_share
        return out


@pytest.fixture
def toy():
    register(Toy)
    yield Toy
    methods_base._METHODS.pop("toy")


def test_another_method_is_plugged_in_without_touching_the_dcf(toy):
    assert get_method("toy") is Toy and [m.key for m in methods_for("bank")] == ["dcf", "toy"] and [m.key for m in methods_for("insurer")] == ["dcf"]
    r = build_report(company(), settings(), today=TODAY, method="toy")
    assert r.method == "toy" and r.shown and r.result.value_per_share == pytest.approx(2 * 0.135 * 1000 / 10)
    d = r.to_dict()
    assert d["method"] == "toy" and d["value"]["base"] == r.result.value_per_share and d["projection"] is None      # no DCF years
    assert build_report(company(), settings(price="150"), today=TODAY, compare=False).method == "dcf"           # the default is unchanged
    with pytest.raises(ValueError, match="registered twice"):
        register(type("Other", (ValuationMethod,), {"key": "toy", "label": "x", "report": lambda self: None}))


def test_a_record_without_a_method_is_the_dcfs():
    from finlib.valuation.store import make_record
    from datetime import datetime
    r = build_report(company(), settings(price="150"), today=TODAY, compare=False)
    assert make_record(r, datetime(2026, 6, 30))["method"] == "dcf"
