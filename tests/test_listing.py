"""The exchanges' company lists merged into companies.csv and company_changes.csv (files only, no database)."""

from datetime import date

import pytest

from finlib.sources import listing
from finlib.sources.actions import main as build_actions
from finlib.sources.companies import CompanyTable, default_tables, read_action_rows
from finlib.sources.listing import ListingError, merge, read_changes, read_companies
from tests.test_company_lists import BSE, NSE, write


@pytest.fixture
def folder(tmp_path):
    write(tmp_path, "01_12_2026", NSE, BSE, [("OLDA", "AAA", "05-MAY-2010")], [("500001", "First Ltd", "Alpha Ltd", "05 May 2010")])
    assert listing.main(["--folder", str(tmp_path)]) == 0
    return tmp_path


def by(folder, column):
    return {r[column]: r for r in read_companies(folder / "companies.csv") if r[column]}


def drop_exchange_files(folder):
    for raw in folder.glob("*_??_??_????.csv"):
        raw.unlink()


def test_one_row_per_company_joined_by_isin(folder, capsys):
    assert "204 companies, 1 on both exchanges, 102 only NSE, 101 only BSE" in merge(folder).summary()[0]
    aaa = by(folder, "nse_symbol")["AAA"]
    assert (aaa["bse_code"], aaa["bse_id"], aaa["name"], aaa["nse_as_of"], aaa["bse_as_of"]) == ("500001", "AAA", "Alpha Limited", date(2026, 12, 1), date(2026, 12, 1))
    assert by(folder, "nse_symbol")["SAME"]["bse_code"] is None                  # a symbol never joins
    assert {(c["kind"], c["code"], c["old"], c["new"]) for c in read_changes(folder / "company_changes.csv")} == {
        ("nse_symbol", "AAA", "OLDA", "AAA"), ("name", "500001", "First Ltd", "Alpha Ltd")}
    before = (folder / "companies.csv").read_text()
    assert listing.main(["--folder", str(folder)]) == 0 and "companies.csv: unchanged" in capsys.readouterr().out
    assert (folder / "companies.csv").read_text() == before


def test_a_list_of_one_exchange_keeps_the_other(folder):
    drop_exchange_files(folder)                                                   # as in a copy made from the repository
    nse = {k: v for k, v in NSE.items() if k != "N100"} | {"NEW": ("New Limited", "INE005A01012")}
    write(folder, "01_02_2027", nse, symbols=[("NEW0", "NEW", "10-JAN-2027")])
    merged = merge(folder)
    assert merged.as_of == {"nse": date(2027, 2, 1), "bse": date(2026, 12, 1)} and list(merged.merged) == ["nse"]
    merged.write()
    rows = by(folder, "nse_symbol")
    assert rows["AAA"]["bse_code"] == "500001" and "N100" not in rows and rows["NEW"]["nse_as_of"] == date(2027, 2, 1)
    assert len(by(folder, "bse_code")) == 102
    changes = {(c["code"], c["old"]) for c in read_changes(folder / "company_changes.csv")}
    assert {("AAA", "OLDA"), ("500001", "First Ltd"), ("NEW", "NEW0")} <= changes      # the old ones are kept


def test_wrong_lists_write_nothing(folder, tmp_path):
    before = (folder / "companies.csv").read_text()
    for day, nse, reason in (("01_01_2027", dict(list(NSE.items())[:50]), "incomplete"), ("01_11_2026", NSE, "list of 2026-12-01 already")):
        drop_exchange_files(folder)
        write(folder, day, nse)
        with pytest.raises(ListingError, match=reason):
            merge(folder)
        assert listing.main(["--folder", str(folder)]) == 2
    assert (folder / "companies.csv").read_text() == before
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    write(fresh, "01_01_2000", NSE)
    with pytest.raises(ListingError, match="entries up to 2001-01-01"):
        merge(fresh)


def test_the_other_readers_take_companies_csv(folder):
    drop_exchange_files(folder)
    assert default_tables(folder) == [folder / "companies.csv"]
    table = CompanyTable.from_csv(*default_tables(folder))
    assert {c.key for c in table.companies} >= {"AAA", "SAME", "600100"}         # BSE-only companies too


def test_corporate_actions_without_the_exchanges_files(folder):
    (folder / "corporateaction_bse_01_12_2026.csv").write_text(
        "Security Code,Security Name,Company Name,Ex Date,Purpose,Record Date\n500001,X,A,06 Sep 2022,Bonus issue 1:2,-\n"
        "500002,X,S,02 Jun 2023,Consolidation of Shares,-\n")
    (folder / "corporateaction_nse_01_12_2026.csv").write_text('"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE"\n'
                                                                '"AAA","A","EQ","Bonus 1:2","10","06-Sep-2022"\n')
    assert build_actions(["--folder", str(folder)]) == 0
    made = (folder / "corporate_actions.csv").read_text()
    drop_exchange_files(folder)                                                   # the repository carries only the result
    assert build_actions(["--folder", str(folder)]) == 0 and (folder / "corporate_actions.csv").read_text() == made
    rows = {(a.symbol, a.kind): a for a in read_action_rows(folder / "corporate_actions.csv")}
    assert (rows["AAA", "bonus"].factor, rows["AAA", "bonus"].source) == (1.5, "nse+bse") and rows["500002", "consolidation"].status == "review"
