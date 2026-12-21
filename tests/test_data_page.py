"""The Data page and the first start: lists that come with the copy, uploads, corporate actions to review, filings.
Needs PostgreSQL: scripts/dev_db.sh start. Queued jobs run at once in the tests (DJANGO_Q_SYNC)."""

from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command

from finlib.sources import listing
from finlib.sources.companies import read_action_rows
from tests.database import needs_database
from tests.test_company_lists import BSE as BSE_LIST, NSE as NSE_LIST, write
from webapp.accounts.models import User
from webapp.analysis import tasks, worker
from webapp.analysis.models import Assumption, BatchRun
from webapp.companies.models import Company, CorporateAction, InputFile

pytestmark = needs_database
ACTIONS = ("symbol,ex_date,factor,kind,source,status,company,text,note\n"
           "AAA,2023-05-02,,bonus,nse,review,Alpha Limited,Bonus issue in the ratio of one to one,ratio not read\n"
           "BBB,2022-01-10,5,split,nse,used,Beta Limited,Split From Rs 10 to Rs 2,\n")


@pytest.fixture
def folders(settings, tmp_path):
    settings.INPUT_DIR = tmp_path / "input"
    settings.WATCHLIST_DIR = tmp_path / "Watchlist"
    settings.DEFAULTS_DIR = None
    return settings


@pytest.fixture
def admin(client, folders):
    folders.INPUT_DIR.mkdir()
    client.force_login(User.objects.create_superuser("admin", password="x"))
    return client


def csv_of(path):
    return SimpleUploadedFile(path.name, path.read_bytes())


def test_the_first_start_copies_and_loads_the_lists_of_the_image(folders, tmp_path, capsys):
    defaults = folders.DEFAULTS_DIR = tmp_path / "defaults"
    defaults.mkdir()
    write(defaults, "01_12_2026", NSE_LIST, BSE_LIST)
    listing.merge(defaults).write()                                               # what the repository carries: no exchange file
    for raw in defaults.glob("equity_*.csv"):
        raw.unlink()
    (defaults / "corporate_actions.csv").write_text(ACTIONS)
    (defaults / "valuation_assumptions.csv").write_text("symbol,setting,value,as_of,source,note\n*,risk_free,7%,2026-12-11,test,\n")
    folders.INPUT_DIR.mkdir()
    write(folders.INPUT_DIR, "05_12_2026", NSE_LIST)                             # the user's newer NSE list is not replaced

    call_command("default_lists")
    out = capsys.readouterr().out
    assert sorted(p.name for p in folders.INPUT_DIR.iterdir()) == [
        "companies.csv", "company_changes.csv", "corporate_actions.csv", "equity_nse_05_12_2026.csv", "valuation_assumptions.csv"]
    assert "listed companies" in out and Company.objects.count() > 100 and Assumption.objects.exists()
    assert set(InputFile.objects.filter(kind="company_list").values_list("exchange", "as_of")) == {
        ("nse", date(2026, 12, 5)), ("bse", date(2026, 12, 1))}                   # the newer NSE list merged in
    assert BatchRun.objects.get().kind == "load_lists"

    call_command("default_lists")                                                 # every later start
    assert "nothing to do" in capsys.readouterr().out and BatchRun.objects.count() == 1


def test_the_first_start_without_lists_still_starts(folders, capsys):
    call_command("default_lists")
    assert "the lists were not loaded" in capsys.readouterr().out and not Company.objects.exists()


def test_lists_are_uploaded_under_any_name(admin, folders, tmp_path):
    write(tmp_path, "01_12_2026", NSE_LIST, BSE_LIST)
    nse, bse_list = tmp_path / "equity_nse_01_12_2026.csv", tmp_path / "equity_bse_01_12_2026.csv"
    page = admin.get("/data/")
    assert "Company lists" in page.text and "Nothing to review" in page.text and "Upload and import" in page.text
    upload = [SimpleUploadedFile("EQUITY_L.csv", nse.read_bytes()), SimpleUploadedFile("Equity.csv", bse_list.read_bytes()),
              SimpleUploadedFile("prices.csv", b"a,b\n1,2\n"), SimpleUploadedFile("equity_nse_02_12_2026.csv", b"\x00\x01binary"),
              SimpleUploadedFile("equity_bse_03_12_2026.csv", nse.read_bytes()), SimpleUploadedFile("mine.csv", b"Symbol\nAAA\n")]
    response = admin.post("/data/lists/", {"files": upload, "day": "2026-12-04"})
    run = BatchRun.objects.get()
    assert response.url == f"/jobs/{run.pk}/" and (run.kind, run.status, run.started_from) == ("load_lists", "finished", "portal")
    assert sorted(p.name for p in folders.INPUT_DIR.iterdir()) == [
        "companies.csv", "company_changes.csv", "equity_bse_04_12_2026.csv", "equity_nse_04_12_2026.csv", "mine.csv"]
    assert Company.objects.count() > 100

    page = admin.get(response.url)
    assert "EQUITY_L.csv: kept as equity_nse_04_12_2026.csv (NSE company list)" in page.text
    assert "mine.csv: kept as mine.csv (your own list of companies)" in page.text
    assert "prices.csv: not a list the program reads" in page.text
    assert "equity_nse_02_12_2026.csv: not a CSV file" in page.text
    assert "the name says BSE company list, but the columns security code, isin no are missing" in page.text
    page = admin.get("/data/")
    assert "equity_nse_04_12_2026.csv" in page.text and "not yet" not in page.text


    (folders.INPUT_DIR / "equity_nse_05_12_2026.csv").write_bytes(nse.read_bytes() + b"NEW,New Limited,EQ,01-JAN-2001,10,1,INE999Z01010,10\n")
    assert "not yet" in admin.get("/data/").text                                  # newer than the one merged
    (folders.INPUT_DIR / "companies.csv").write_text((folders.INPUT_DIR / "companies.csv").read_text().replace("Alpha Limited", "Alpha"))
    page = admin.get("/data/").text
    assert page.count("not yet") == 2                                             # and companies.csv changed since it was loaded


def test_corporate_actions_are_decided_on_the_page(admin, folders):
    write(folders.INPUT_DIR, "01_12_2026", NSE_LIST, BSE_LIST)
    path = folders.INPUT_DIR / "corporate_actions.csv"
    path.write_text(ACTIONS)
    tasks.load_lists(folders.INPUT_DIR)
    assert CorporateAction.objects.get(company__nse_symbol="AAA").needs_review
    page = admin.get("/data/")
    assert "Bonus issue in the ratio of one to one" in page.text and 'name="factor|AAA|2023-05-02|bonus"' in page.text

    bad = admin.post("/data/actions/", {"factor|AAA|2023-05-02|bonus": "two"}, follow=True)
    assert "not a number: two" in bad.text and path.read_text() == ACTIONS
    response = admin.post("/data/actions/", {"factor|AAA|2023-05-02|bonus": "2", "factor|BBB|2022-01-10|split": ""})
    run = BatchRun.objects.latest("pk")
    assert response.url == f"/jobs/{run.pk}/" and (run.kind, run.status) == ("load_lists", "finished")
    aaa = next(a for a in read_action_rows(path) if a.symbol == "AAA")
    assert (aaa.factor, aaa.status) == (2, "review") and "set by hand" in aaa.note    # kept so by the next build from the exchanges' files
    action = CorporateAction.objects.get(company__nse_symbol="AAA")
    assert (action.factor, action.needs_review) == (2, False)
    assert "Nothing to review" in admin.get("/data/").text


def test_filings_are_uploaded_and_imported(admin, folders):
    upload = [SimpleUploadedFile("notes.txt", b"hello"), SimpleUploadedFile("fake.xml", b"PK\x03\x04zip"),
              SimpleUploadedFile("ITC result.xml", b"<?xml version='1.0'?><xbrl/>")]
    response = admin.post("/data/filings/", {"files": upload})
    run = BatchRun.objects.get(kind="import")
    assert response.url == f"/jobs/{run.pk}/" and run.scope["request"]["folder"].endswith("Watchlist/uploaded")
    assert [p.name for p in (folders.WATCHLIST_DIR / "uploaded").iterdir()] == ["ITC_result.xml"]
    page = admin.get(response.url)
    assert "notes.txt: not a filing" in page.text and "fake.xml: not an XML or HTML file" in page.text
    assert "1 filing kept" in page.text


def test_the_data_page_names_the_archive_and_offers_no_download(admin, folders):
    page = admin.get("/data/").content.decode()
    assert f"come from {folders.ARCHIVE_DIR}" in page and "Download from BSE" not in page


INDUSTRIES = ("bse_code,isin,bse_id,macro_sector,sector,industry,basic_industry,source,as_of\n"
              "500001,INE001A01011,AAA,Industrials,Capital Goods,Electrical Equipment,Heavy Electrical Equipment,bse,2026-12-17\n")


def test_industries_are_uploaded_merged_and_loaded_and_the_page_counts_them(admin, folders, tmp_path):
    write(folders.INPUT_DIR, "01_12_2026", NSE_LIST, BSE_LIST)
    tasks.load_lists(folders.INPUT_DIR)
    assert "0 of" in admin.get("/data/").text
    response = admin.post("/data/lists/", {"files": [SimpleUploadedFile("anything.csv", INDUSTRIES.encode())], "day": "2026-12-18"})
    run = BatchRun.objects.latest("pk")
    assert response.url == f"/jobs/{run.pk}/" and (run.kind, run.status) == ("load_lists", "finished")
    assert (folders.INPUT_DIR / "industries.csv").exists() and Company.objects.get(bse_code="500001").industry.level == 4
    page = admin.get("/data/").text
    assert "1 of" in page and "2026-12-17" in page and "Industries of the companies" in page

    mine = INDUSTRIES.replace(",bse,", ",owner,").replace("Capital Goods", "Mine")
    admin.post("/data/lists/", {"files": [SimpleUploadedFile("industries.csv", mine.encode())]})
    admin.post("/data/lists/", {"files": [SimpleUploadedFile("industries.csv", INDUSTRIES.replace("2026-12-17", "2026-12-30").encode())]})
    assert Company.objects.get(bse_code="500001").industry.parent.parent.name == "Mine"     # set by hand: a later bse row does not replace it
    bad = admin.post("/data/lists/", {"files": [SimpleUploadedFile("industries.csv", b"bse_code,isin,macro_sector,sector,industry,basic_industry\n,,,,,\n")]},
                     follow=True)
    assert "not usable as industries" in bad.text
