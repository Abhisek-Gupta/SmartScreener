"""The expectations of finlib/industry_map.py, and the command that checks the filed types against them (the command needs PostgreSQL)."""

from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command

from finlib.industry_map import BY_BASIC_INDUSTRY, expected_formats, mismatch
from tests.database import needs_database


def test_banks_and_insurers_have_one_format_and_unnamed_industries_are_ordinary():
    assert expected_formats("Private Sector Bank") == {"bank"} and expected_formats("Life Insurance") == {"insurer"}
    assert expected_formats("Heavy Electrical Equipment") == {"ordinary"}
    assert expected_formats("Investment Company") == {"nbfc", "ordinary"}


def test_only_a_known_type_outside_the_set_is_a_mismatch():
    assert mismatch("Life Insurance", "nbfc") and mismatch("Pharmaceuticals", "bank")
    assert not mismatch("Investment Company", "non_financial") and not mismatch("Investment Company", "nbfc")
    assert not mismatch("Private Sector Bank", "unknown")                          # not filed yet: says nothing


def test_every_basic_industry_of_the_file_in_use_is_known_or_ordinary():
    from finlib.sources import industries
    rows = industries.read(industries.INDUSTRIES)
    financial = {r["basic_industry"] for r in rows.values() if r["macro_sector"] == "Financial Services" and r["basic_industry"]}
    if financial:                                                                    # the file is not in every checkout
        assert financial <= set(BY_BASIC_INDUSTRY), financial - set(BY_BASIC_INDUSTRY)


@needs_database[1]
def test_the_command_lists_what_does_not_fit(db):
    from webapp.companies.models import Company, Industry
    macro = Industry.objects.create(name="Financial Services", level=1)
    sector = Industry.objects.create(name="Insurance", level=2, parent=macro)
    industry = Industry.objects.create(name="Insurance", level=3, parent=sector)
    life = Industry.objects.create(name="Life Insurance", level=4, parent=industry)
    day = date(2026, 12, 1)
    Company.objects.create(name="Odd Life", bse_code="1", company_type="nbfc", industry=life, first_seen_on=day, last_seen_on=day)
    Company.objects.create(name="Fine Life", bse_code="2", company_type="insurer", industry=life, first_seen_on=day, last_seen_on=day)
    Company.objects.create(name="New Life", bse_code="3", industry=life, first_seen_on=day, last_seen_on=day)
    out = StringIO()
    call_command("industry_check", stdout=out)
    text = out.getvalue()
    assert "Odd Life (1): filed as NBFC" in text and "Fine Life" not in text
    assert "3 companies with an industry; 1 filed" in text and "1 companies in industries that file as insurer have no filed type" in text
