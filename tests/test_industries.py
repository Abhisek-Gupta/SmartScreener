"""``input/industries.csv``: its merge rules (no database), and its load into the database (needs PostgreSQL)."""

from datetime import date

import pytest

from finlib.sources import industries as file
from tests.database import needs_database

def database(test):
    for mark in needs_database:
        test = mark(test)
    return test


HEAD = "bse_code,isin,bse_id,macro_sector,sector,industry,basic_industry,source,as_of\n"
ABB = "500002,INE117A01022,ABB,Industrials,Capital Goods,Electrical Equipment,Heavy Electrical Equipment,bse,2026-12-17\n"
HDFC = "500180,INE040A01034,HDFCBANK,Financial Services,Financial Services,Banks,Private Sector Bank,bse,2026-12-17\n"
NONE = "500009,INE432A01017,AMBALALSA,,,,,bse,2026-12-17\n"


def rows(*lines):
    return file.parse(HEAD + "".join(lines))


# --- the file ---------------------------------------------------------------

def test_the_file_in_use_is_read_and_sorted_on_writing(tmp_path):
    r = rows(HDFC, ABB)
    file.write(tmp_path / "i.csv", r)
    assert list(file.read(tmp_path / "i.csv")) == ["500002", "500180"]


def test_a_file_that_is_not_industries_or_not_a_tree_is_refused():
    with pytest.raises(file.IndustryFileError, match="columns"):
        file.parse("isin,name\nINE1,x\n")
    with pytest.raises(file.IndustryFileError, match="below one that is empty"):
        rows("1,INE1,A,,Capital Goods,,,bse,2026-12-17\n")
    with pytest.raises(file.IndustryFileError, match="source"):
        rows("1,INE1,A,X,,,,mine,2026-12-17\n")
    with pytest.raises(file.IndustryFileError, match="two different parents"):
        rows(ABB, "500003,INE208C01025,AEGIS,Energy,Capital Goods,Gas,Trading - Gas,bse,2026-12-17\n")


def test_a_company_without_a_bse_code_is_keyed_by_isin():
    assert list(rows("," + "INE999A01011,X,Energy,,,,owner,2026-12-18\n")) == ["INE999A01011"]


def test_the_path_names_the_levels_given():
    assert file.path_of(rows(ABB)["500002"]) == "Industrials > Capital Goods > Electrical Equipment > Heavy Electrical Equipment"
    assert file.path_of(rows("1,INE1,A,Energy,Oil,,,owner,2026-12-17\n")["1"]) == "Energy > Oil"


# --- the merge --------------------------------------------------------------

def test_an_upload_adds_and_changes_rows_and_keeps_the_others():
    new, n = file.merge(rows(ABB), rows(HDFC, ABB.replace("2026-12-17", "2026-12-18")))
    assert n == {"added": 1, "changed": 1, "kept": 0} and set(new) == {"500002", "500180"}


def test_a_row_set_by_hand_is_not_replaced_by_a_row_of_bse():
    mine = ABB.replace(",bse,", ",owner,")
    new, n = file.merge(rows(mine), rows(ABB.replace("Heavy Electrical Equipment", "Other").replace("2026-12-17", "2026-12-30")))
    assert new["500002"]["source"] == "owner" and new["500002"]["basic_industry"] == "Heavy Electrical Equipment" and n["kept"] == 1


def test_an_empty_answer_never_wipes_levels_and_an_older_row_never_wins():
    new, n = file.merge(rows(ABB), rows(NONE.replace("500009", "500002")))
    assert new["500002"]["macro_sector"] == "Industrials" and n["kept"] == 1
    older = ABB.replace("Heavy Electrical Equipment", "Other").replace("2026-12-17", "2026-01-01")
    new, n = file.merge(rows(ABB), rows(older))
    assert new["500002"]["basic_industry"] == "Heavy Electrical Equipment" and n["kept"] == 1


# --- the database -----------------------------------------------------------

@pytest.fixture
def companies(db):
    from webapp.companies.models import Company
    day = date(2026, 12, 1)
    for code, isin, name in (("500002", "INE117A01022", "ABB"), ("500180", "INE040A01034", "HDFC Bank"), ("500009", "INE432A01017", "Ambalal")):
        Company.objects.create(name=name, bse_code=code, isin=isin, first_seen_on=day, last_seen_on=day)
    Company.objects.create(name="NSE only", nse_symbol="NSEONLY", isin="INE777A01011", first_seen_on=day, last_seen_on=day)


@pytest.fixture
def folder(tmp_path, companies):
    (tmp_path / "industries.csv").write_text(HEAD + ABB + HDFC + NONE + "500999,INE000Z01010,GONE,Energy,Oil,,,bse,2026-12-17\n")
    return tmp_path


@database
def test_load_builds_the_tree_and_places_each_company(folder):
    from webapp.companies import industries
    from webapp.companies.models import Company, Industry
    count = industries.load(folder / "industries.csv")
    assert (count["read"], count["set"], count["without"], count["unmatched"]) == (4, 2, 1, 1)
    assert count["companies_without"] == 2                              # Ambalal has no levels, the NSE-only company has no row
    abb = Company.objects.get(bse_code="500002")
    assert [n.name for n in abb.industry.path()] == ["Industrials", "Capital Goods", "Electrical Equipment", "Heavy Electrical Equipment"]
    assert (abb.industry.level, abb.industry_source, abb.industry_as_of) == (4, "bse", date(2026, 12, 17))
    assert Industry.objects.filter(level=1).count() == 2 and Industry.objects.count() == 8


@database
def test_load_twice_changes_nothing_and_a_new_industry_is_a_change_in_the_history(folder):
    from webapp.companies import industries
    from webapp.companies.models import Company, CompanyChange, InputFile
    industries.load(folder / "industries.csv")
    again = industries.load(folder / "industries.csv")
    assert again["set"] == 0 and again["same"] == 2
    assert InputFile.objects.filter(kind="industry").count() == 1 and not CompanyChange.objects.filter(kind="industry").exists()
    (folder / "industries.csv").write_text(HEAD + ABB.replace("Electrical Equipment,Heavy Electrical Equipment", "Capital Goods Other,Other").replace("2026-12-17", "2027-03-01"))
    industries.load(folder / "industries.csv")
    [change] = CompanyChange.objects.filter(kind="industry")
    assert change.company == Company.objects.get(bse_code="500002") and change.old_value.endswith("Heavy Electrical Equipment")
    assert change.new_value.endswith("Capital Goods Other > Other") and change.effective_on == date(2027, 3, 1)


@database
def test_a_company_set_by_hand_keeps_its_industry(folder):
    from webapp.companies import industries
    from webapp.companies.models import Company
    industries.load(folder / "industries.csv")
    Company.objects.filter(bse_code="500002").update(industry_source="owner")
    (folder / "industries.csv").write_text(HEAD + ABB.replace("Heavy Electrical Equipment", "Other"))
    count = industries.load(folder / "industries.csv")
    assert count["kept"] == 1 and Company.objects.get(bse_code="500002").industry.name == "Heavy Electrical Equipment"


@database
def test_an_industry_in_the_history_is_no_old_name_for_search_and_does_not_upset_the_filings_matching(companies):
    from webapp.companies import industries
    from webapp.companies.models import CompanyChange
    from webapp.companies.search import search
    from webapp.filings.services import company_table
    folder = __import__("pathlib").Path(__import__("tempfile").mkdtemp())
    (folder / "industries.csv").write_text(HEAD + ABB)
    industries.load(folder / "industries.csv")
    (folder / "industries.csv").write_text(HEAD + ABB.replace("Heavy Electrical Equipment", "Other Heavy").replace("2026-12-17", "2027-01-01"))
    industries.load(folder / "industries.csv")
    assert CompanyChange.objects.filter(kind="industry").count() == 1
    assert not search("Heavy Electrical Equipment")                       # an industry is not an old name of the company
    company_table()                                                       # a change of kind industry is skipped, not a KeyError
