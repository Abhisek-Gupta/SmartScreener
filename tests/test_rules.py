"""Calculation rules and valuation limits as settings (finlib/rules.py, the Settings page). The page tests need PostgreSQL."""

import pytest

from finlib import rules
from finlib.valuation.settings import SettingError, parse_value, read_rows
from finlib.validate import _check
from tests.database import needs_database
from tests.test_valuation_db import DAY, HEAD, acme, rates  # noqa: F401 — fixtures
from webapp.accounts.models import User
from webapp.analysis import valuation
from webapp.analysis.models import Assumption, Calculation
from webapp.analysis.rules import calculation_version


def test_rules_have_defaults_and_can_be_changed_for_a_while():
    assert rules.rule("lease_rate") == 0.10 and rules.fingerprint() == ""
    with rules.use({"lease_rate": 0.12}):
        assert rules.rule("lease_rate") == 0.12 and rules.fingerprint() != "" and rules.fingerprint("import") == ""
    assert rules.rule("lease_rate") == 0.10
    with pytest.raises(KeyError):
        rules.set_rules({"nope": 1})


def test_a_rule_changes_what_is_calculated():
    assert not _check("total", 2025, 10_000.0, 10_050.0, 0.0, 1).passed                    # 0.5 % off: more than 0.1 %
    with rules.use({"check_tolerance": 0.01}):
        assert _check("total", 2025, 10_000.0, 10_050.0, 0.0, 1).passed


def test_rules_are_read_like_settings_but_only_for_all(tmp_path):
    assert parse_value("unit_jump", "60") == 60 and parse_value("ratio_cost_of_debt", "9%") == 0.09
    with pytest.raises(SettingError, match="between"):
        parse_value("lease_rate", "90%")
    (tmp_path / "s.csv").write_text(HEAD + "*,lease_rate,12%,,,\nACME,lease_rate,11%,,,\n")
    with pytest.raises(SettingError, match="same for all companies"):
        read_rows(tmp_path / "s.csv")


@pytest.fixture
def page(client, db, rates, acme):  # noqa: F811
    client.force_login(User.objects.create_superuser("admin", password="x"))
    return client


@needs_database[1]
def test_limits_are_valuation_settings(page, acme):  # noqa: F811
    report, _ = valuation.value_on_request(acme, {"stale_days": "30"}, fetch=False, today=DAY)
    assert any("more than 30 days" in w for w in report.case.weak)
    report, _ = valuation.value_on_request(acme, fetch=False, today=DAY)
    assert not any("days" in w for w in report.case.weak)
    assert 'name="stale_days"' in page.get("/c/ACME/value/").text and "Limits" in page.get("/c/ACME/value/").text


@needs_database[1]
def test_rules_on_the_settings_page(page, acme):  # noqa: F811
    Calculation.objects.update(rules_version=calculation_version())              # calculated with the rules of now
    text = page.get("/settings/").text
    assert "Calculation rules" in text and "ratio_cost_of_debt" in text and "were calculated with other rules" not in text
    before = calculation_version()
    page.post("/settings/rule/lease_rate/", {"value": "12%", "note": "mine"})
    assert Assumption.objects.get(company=None, setting="lease_rate").value == "12%" and calculation_version() != before
    Calculation.objects.update(rules_version=before)
    text = page.get("/settings/").text
    assert "The ratios of 1 company were calculated with other rules" in text and "Calculate them again" in text
    assert "lease_rate" not in valuation.copy_settings(acme).given                    # a rule is not a valuation setting
    assert "Not saved" in page.post("/settings/rule/lease_rate/", {"value": "90%"}, follow=True).text
    assert "Not saved" in page.post("/settings/save/", {"company": "ACME", "setting": "lease_rate", "value": "11%"}, follow=True).text
    page.post("/settings/rule/lease_rate/", {"value": ""})
    assert not Assumption.objects.filter(setting="lease_rate").exists() and calculation_version() == before
    page.post("/settings/rule/check_tolerance/", {"value": "1%"})
    assert "Read every filing again" in page.get("/settings/").text
    assert "*,check_tolerance,1%" in page.get("/settings/export.csv").content.decode()


@needs_database[1]
def test_a_rule_for_one_run_is_kept_with_it(page, acme):  # noqa: F811
    report, saved = valuation.value_on_request(acme, {"lease_rate": "12%"}, save=True, name="leases", fetch=False, today=DAY)
    assert saved.record["rules"] == {"lease_rate": 0.12} and rules.rule("lease_rate") == 0.10      # for that run only
    assert "lease_rate = 12%" in page.get(f"/c/ACME/value/{saved.pk}/").text


@needs_database[1]
def test_every_rule_back_to_its_default_at_once(page):
    assert "Restore all defaults" not in page.get("/settings/").text                 # nothing to restore
    page.post("/settings/rule/lease_rate/", {"value": "12%"})
    page.post("/settings/rule/unit_jump/", {"value": "80"})
    text = page.get("/settings/").text
    assert "Restore all defaults" in text and "2 rules differ from the default" in text
    assert text.index('id="file"') < text.index('id="rules"')                        # the file right after the valuation settings
    text = page.post("/settings/rules/default/", follow=True).text
    assert "Back to the defaults: lease_rate, unit_jump." in text
    assert not Assumption.objects.filter(setting__in=["lease_rate", "unit_jump"]).exists()
    assert Assumption.objects.filter(setting="risk_free").exists()                    # valuation settings stay


def test_the_new_ratio_rules_change_the_ratios():
    import pandas as pd

    from finlib import type_ratios as tr
    from finlib.ratios import _avg
    s = pd.Series([100.0, 200.0], index=[2025, 2026])
    assert _avg(s)[2026] == 150.0
    with rules.use({"average_balances": "year_end"}):
        assert _avg(s)[2026] == 200.0                                               # returns over the closing balance
    fin = pd.DataFrame({"solvency_ratio": [0.15, 0.25]}, index=pd.Index([2025, 2026], name="fiscal_year"))
    assert tr.type_ratios(fin, "insurer")["solvency_ratio"].tolist() == pytest.approx([15.0, 0.25])       # 0.15 is a hundredth; 0.25 is not
    with rules.use({"solvency_scale_limit": 0.3}):
        assert tr.type_ratios(fin, "insurer")["solvency_ratio"].tolist() == pytest.approx([15.0, 25.0])


def test_the_new_import_rules_change_the_checks_and_what_is_read():
    from finlib.statements import StatementData
    from finlib.taxonomy import Statement
    from finlib.validate import validate
    bs = StatementData(Statement.BS, [2026], None, 0.01, {"solvency_ratio": {2026: 1.2}})
    solvency = lambda: [c for c in validate(bs=bs) if c.name.startswith("Insurer: solvency")][0]  # noqa: E731
    assert solvency().passed                                                        # at least 1
    with rules.use({"solvency_minimum": 1.5}):
        assert solvency().passed is False and "at least 1.5" in solvency().name
    assert parse_value("year_end_window_days", "45") == 45 and rules.rule("year_end_window_days") == 31
    with pytest.raises(SettingError):
        parse_value("average_balances", "median")                                  # a choice


@needs_database[1]
def test_rules_are_grouped_and_say_when_they_apply(page, acme):  # noqa: F811
    text = page.get("/settings/").text
    assert text.index("Ratios</th>") < text.index("Share counts</th>") < text.index("Company pages</th>")
    for name in ("days_in_year", "average_balances", "solvency_scale_limit", "solvency_minimum", "year_end_window_days", "peers_shown",
                 "peers_least", "dividend_yield_days", "negative_fcf_years"):
        assert f"<code>{name}</code>" in text
    assert "at once, on the pages" in text
    Calculation.objects.update(rules_version=calculation_version())
    page.post("/settings/rule/peers_shown/", {"value": "5"})
    assert "it applies when the program will open the next page" in page.get("/settings/", follow=True).text or Assumption.objects.get(setting="peers_shown").value == "5"
    assert "were calculated with other rules" not in page.get("/settings/").text      # a page rule makes no stored result out of date
    page.post("/settings/rule/average_balances/", {"value": "year_end"})
    assert "were calculated with other rules" in page.get("/settings/").text         # a ratio rule does


@needs_database[1]
def test_the_command_line_sets_lists_and_resets_the_rules_like_the_page(db):
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    def run(*args):
        out = StringIO()
        call_command("rules", *args, stdout=out)
        return out.getvalue()

    assert "Company pages" in run() and "days_in_year" in run() and "(default 365;" in run()
    assert "applies when the program will calculate again" in run("--set", "lease_rate=12%", "--note", "mine")
    assert Assumption.objects.get(company=None, setting="lease_rate").note == "mine" and "* lease_rate" in run()
    assert "applies when the program will open the next page" in run("--set", "peers_shown=5")
    with pytest.raises(CommandError, match="between"):
        run("--set", "lease_rate=90%")
    with pytest.raises(CommandError, match="no calculation rule"):
        run("--set", "nope=1")
    assert "back to the defaults: lease_rate" in run("--default", "lease_rate")
    assert run("--default", "all").startswith("back to the defaults: peers_shown")
    assert not Assumption.objects.filter(company=None, setting__in=list(rules.RULES)).exists()
