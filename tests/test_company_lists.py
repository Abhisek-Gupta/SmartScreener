"""Loading the exchanges' lists, merged into companies.csv first. Needs PostgreSQL: scripts/dev_db.sh start."""

import errno
from datetime import date
from pathlib import Path

import pytest

from webapp.companies.lists import ListError, load_lists
from webapp.companies.models import Company, CompanyChange, CorporateAction, InputFile
from tests.database import needs_database


pytestmark = needs_database

# symbol/code → (name, ISIN); the filler keeps one missing company below the limit of 2 %
NSE = {"AAA": ("Alpha Limited", "INE001A01011"), "BBB": ("Beta Limited", "INE002A01019"), "SAME": ("Same One Limited", "INE003A01017")}
BSE = {"500001": ("AAA", "Alpha Ltd", "INE001A01011"), "500002": ("SAME", "Same Two Ltd", "INE004A01015")}
NSE |= {f"N{i}": (f"Filler {i} Limited", f"INE{i:03}N01010") for i in range(100, 200)}
BSE |= {f"6{i:05}": (f"F{i}", f"Other {i} Ltd", f"INE{i:03}B01010") for i in range(100, 200)}


def write(folder, day, nse=None, bse=None, symbols=(), names=(), face=10):
    if nse is not None:
        (folder / f"equity_nse_{day}.csv").write_text(
            "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
            + "".join(f"{s},{n},EQ,01-JAN-2001,10,1,{i},{face}\n" for s, (n, i) in nse.items()))
    if bse is not None:
        (folder / f"equity_bse_{day}.csv").write_text(
            "Security Code,Issuer Name,Security Id,Security Name,Status,Group,Face Value,ISIN No,Instrument\n"
            + "".join(f"{c},{n},{s},{n},Active,A ,{face},{i},Equity,,,,,\n" for c, (s, n, i) in bse.items()))
    if symbols:
        (folder / f"symbolchange_nse_{day}.csv").write_text("NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
                                                            + "".join(f"x,{a},{b},{d}\n" for a, b, d in symbols))
    if names:
        (folder / f"namechange_bse_{day}.csv").write_text("Security Code,Old Name,New Name,Date\n"
                                                          + "".join(f"{c},{a},{b},{d},,,\n" for c, a, b, d in names))


@pytest.fixture
def folder(tmp_path):
    write(tmp_path, "01_12_2026", NSE, BSE, [("OLDA", "AAA", "05-MAY-2010"), ("BBB", "GONE", "05-MAY-2009")], [("500001", "First Ltd", "Alpha Ltd", "05 May 2010")])
    load_lists(tmp_path)
    return tmp_path


def loaded(exchange, day):
    return InputFile.objects.get(kind="company_list", exchange=exchange, as_of=day)


def get(**k):
    return Company.objects.get(**k)


def changes(company):
    return set(company.changes.values_list("kind", "old_value", "new_value", "source"))


def test_isin_joins_the_exchanges_and_the_symbol_does_not(folder):
    a = get(nse_symbol="AAA")
    assert (a.bse_code, a.bse_id, a.name, a.first_seen_on) == ("500001", "AAA", "Alpha Limited", date(2026, 12, 1))
    assert get(nse_symbol="SAME").bse_code is None and get(bse_id="SAME").nse_symbol is None
    assert Company.objects.count() == 204
    assert changes(a) == {("nse_symbol", "OLDA", "AAA", "file"), ("name", "First Ltd", "Alpha Ltd", "file")}
    assert changes(get(nse_symbol="BBB")) == set()           # an earlier company had this symbol


def test_other_securities_are_left_out(tmp_path):
    odd = {"700001": ("FUND", "Fund", "INF001A01011"), "700002": ("RE", "Alpha Ltd", "INE001A20011"), "700003": ("PP", "Alpha Ltd", "IN9001A01011"),
           "700004": ("NOISIN", "No Isin Ltd", "-"), "700005": ("DVR", "Alpha Ltd", "INE001A01029")}
    write(tmp_path, "01_12_2026", NSE, BSE | odd)
    load_lists(tmp_path)
    assert set(Company.objects.filter(bse_code__startswith="70000").values_list("bse_code", "isin")) == {("700004", None), ("700005", "INE001A01029")}
    f = InputFile.objects.get(kind="company_list", exchange="bse")
    assert (f.rows_read, f.rows_added, f.rows_ignored) == (107, 103, 3)
    assert len(f.problems) == 2 and "no ISIN" in f.problems[0] and "same issuer as 500001" in f.problems[1]


def test_the_same_files_change_nothing(folder):
    before = list(Company.objects.order_by("pk").values())
    assert all(s.known for s in load_lists(folder))
    assert list(Company.objects.order_by("pk").values()) == before and InputFile.objects.count() == 3


def test_update(folder):
    ids = {k: get(nse_symbol=k).pk for k in ("AAA", "BBB", "SAME", "N100")}
    nse = {k: v for k, v in NSE.items() if k not in ("AAA", "BBB", "SAME", "N100")}
    nse |= {"ALPHA": ("Alpha Global Limited", "INE001A01029"),              # new symbol, name and (after a split) ISIN at once
            "SAME": ("Beta Limited", "INE002A01019"), "BBB": ("Same One Limited", "INE003A01017"),      # symbols exchanged
            "NEW": ("New Limited", "INE005A01012")}                       # N100 is gone
    write(folder, "01_02_2027", nse, {k: v for k, v in BSE.items() if k != "600100"}, [("AAA", "ALPHA", "10-JAN-2027")])
    load_lists(folder)
    a = get(pk=ids["AAA"])
    assert (a.nse_symbol, a.name, a.isin, a.bse_code, a.last_seen_on) == ("ALPHA", "Alpha Global Limited", "INE001A01029", "500001", date(2027, 2, 1))
    assert changes(a) >= {("nse_symbol", "AAA", "ALPHA", "file"), ("name", "Alpha Limited", "Alpha Global Limited", "list_update"),
                          ("isin", "INE001A01011", "INE001A01029", "list_update")}
    assert a.changes.filter(kind="nse_symbol", old_value="AAA").count() == 1                            # not told twice
    assert (get(pk=ids["BBB"]).nse_symbol, get(pk=ids["SAME"]).nse_symbol) == ("SAME", "BBB")
    gone = get(pk=ids["N100"])
    assert (gone.status, gone.nse_symbol, gone.last_seen_on) == ("not_listed", "N100", date(2026, 12, 1))
    assert get(bse_code="600100").status == "not_listed" and get(nse_symbol="NEW").first_seen_on == date(2027, 2, 1)
    assert any("on NSE INE001A01029" in p for p in loaded("bse", date(2027, 2, 1)).problems)    # BSE still has the old ISIN


def test_leaving_one_exchange_and_both_and_coming_back(folder):
    key = get(nse_symbol="AAA").pk
    without = {k: v for k, v in NSE.items() if k != "AAA"}
    write(folder, "01_01_2027", without, BSE, face=5)
    load_lists(folder)
    a = get(pk=key)
    assert (a.status, a.nse_symbol, a.nse_series, a.bse_code) == ("active", None, None, "500001")
    assert ("nse_symbol", "AAA", "", "list_update") in changes(a)
    write(folder, "01_02_2027", without, {k: v for k, v in BSE.items() if k != "500001"}, face=2)
    load_lists(folder)
    assert get(pk=key).status == "not_listed"
    # Another company takes the old symbol, then the first one returns on BSE.
    write(folder, "01_03_2027", without | {"AAA": ("Newcomer Limited", "INE009A01014")}, BSE, face=1)
    load_lists(folder)
    assert get(nse_symbol="AAA").pk != key and (get(pk=key).status, get(pk=key).bse_code) == ("active", "500001")


def test_a_symbol_taken_over_by_another_issuer(folder):
    key = get(nse_symbol="BBB").pk
    write(folder, "01_01_2027", NSE | {"BBB": ("Newcomer Limited", "INE009A01014")}, BSE)
    load_lists(folder)
    assert get(pk=key).status == "not_listed" and get(nse_symbol="BBB", status="active").name == "Newcomer Limited"
    assert "another issuer" in loaded("nse", date(2027, 1, 1)).problems[0]


def test_wrong_files_change_nothing(folder):
    before = list(Company.objects.order_by("pk").values())
    for day, nse, reason in (("01_01_2027", dict(list(NSE.items())[:50]), "incomplete"), ("01_11_2026", NSE | {"X": ("X", "INE009A01014")}, "already loaded"),
                             ("01_01_2000", NSE | {"X": ("X", "INE009A01014")}, "entries up to 2001-01-01")):
        for old in folder.glob("*.csv"):
            old.unlink()
        write(folder, day, nse, BSE)
        with pytest.raises(ListError, match=reason):
            load_lists(folder)
    assert list(Company.objects.order_by("pk").values()) == before and InputFile.objects.count() == 3


def test_lists_entered_by_hand(folder):
    (folder / "company_aliases.csv").write_text("symbol,isin\nOLDA,INE001A01011\nOLDB,INE002A01019\nX,INE999A01010\n")
    actions = folder / "corporate_actions.csv"
    actions.write_text("symbol,ex_date,factor,note\nAAA,2022-09-06,1.5\nNOBODY,2022-09-06,2\n")
    load_lists(folder)
    assert list(CompanyChange.objects.filter(source="manual").values_list("company__nse_symbol", "old_value")) == [("BBB", "OLDB")]
    assert CorporateAction.objects.get().factor == 1.5
    assert InputFile.objects.get(kind="corporate_action").problems == ["NOBODY: no listed company has this symbol or BSE code"]
    first = actions.read_text()
    actions.write_text("symbol,ex_date,factor,note\nAAA,2022-09-06,3\n")
    load_lists(folder)
    assert CorporateAction.objects.get().factor == 3
    actions.write_text(first)                                               # back to the earlier state
    load_lists(folder)
    assert CorporateAction.objects.get().factor == 1.5


def test_actions_of_the_exchanges(folder):
    (folder / "corporate_actions.csv").write_text(
        "symbol,ex_date,factor,kind,source,status,company,text,note\nAAA,2022-09-06,1.5,bonus,nse+bse,used,A,NSE: Bonus 1:2,\n"
        "AAA,2022-09-06,2,split,bse,used,A,BSE: Split,\n500002,2023-01-02,,consolidation,bse,review,S,BSE: Consolidation of Shares,no ratio in the text\n")
    load_lists(folder)
    assert set(CorporateAction.objects.values_list("company__bse_code", "exchange", "kind", "factor", "needs_review")) == {
        ("500001", "nse", "bonus", 1.5, False), ("500001", "bse", "split", 2.0, False), ("500002", "bse", "consolidation", None, True)}


def unwritable(code):
    def write_text(self, *a, **k):
        raise OSError(code, "cannot write", str(self))
    return write_text


def test_newer_list_in_a_read_only_folder_is_loaded(folder, monkeypatch):
    write(folder, "02_12_2026", NSE | {"NEW": ("New Limited", "INE999A01010")})
    before, said = (folder / "companies.csv").read_text(), []
    monkeypatch.setattr(Path, "write_text", unwritable(errno.EROFS))       # a read-only mount of input/ :ro
    load_lists(folder, note=said.append)
    assert get(nse_symbol="NEW").first_seen_on == date(2026, 12, 2) and loaded("nse", date(2026, 12, 2))
    assert (folder / "companies.csv").read_text() == before and any("read-only" in line for line in said)
    again = load_lists(folder)                                              # every night until input/ is copied again
    assert all(s.known for s in again) and Company.objects.filter(nse_symbol="NEW").count() == 1


@pytest.mark.parametrize("code", [errno.EACCES, errno.ENOSPC])
def test_any_other_write_error_still_changes_nothing(folder, monkeypatch, code):
    write(folder, "02_12_2026", NSE | {"NEW": ("New Limited", "INE999A01010")})
    monkeypatch.setattr(Path, "write_text", unwritable(code))
    with pytest.raises(OSError):
        load_lists(folder)
    assert not Company.objects.filter(nse_symbol="NEW").exists()


def test_industries_are_loaded_after_the_lists_and_a_bad_file_is_only_noted(folder):
    notes = []
    (folder / "industries.csv").write_text("bse_code,isin,bse_id,macro_sector,sector,industry,basic_industry,source,as_of\n"
                                           "500001,INE001A01011,AAA,Energy,Oil,,,bse,2026-12-17\n")
    load_lists(folder, note=notes.append)
    assert get(bse_code="500001").industry.name == "Oil" and any(n.startswith("industries: ") for n in notes)
    (folder / "industries.csv").write_text("isin,name\nx,y\n")
    notes.clear()
    load_lists(folder, note=notes.append)
    assert any("industries.csv not loaded" in n for n in notes) and get(bse_code="500001").industry.name == "Oil"
