"""Command line and folder import, on synthetic filings."""

import json

import pandas as pd
import pytest

from finlib.sources.__main__ import main
from finlib.sources.batch import load_company
from finlib.sources.companies import default_tables
from tests.test_xbrl_map import annual, results
from tests.xbrl_builder import AR, Instance


@pytest.fixture
def setup(tmp_path):
    table = tmp_path / "table.csv"
    table.write_text("SYMBOL,NAME OF COMPANY,ISIN NUMBER,FACE VALUE\nACME,Acme Limited,INE1,1\nZED,Zed Limited,INE2,1\n")
    folder, out = tmp_path / "in", tmp_path / "out"
    folder.mkdir()
    ar = annual().text("NameOfCompany", "D", "ACME LTD").text("CorporateIdentityNumber", "D", "L1")
    (folder / "a.xml").write_bytes(ar.xml())
    return folder, out, ["--companies", str(table)]


def run_folder(setup):
    folder, out, table = setup
    return main(["--folder", str(folder), "--csv-dir", str(out), *table])


def test_folder_import_continues_after_bad_files(setup, capsys):
    folder, out, _ = setup
    (folder / "bad.xml").write_text("<html/>")
    (folder / "broken.xml").write_bytes(annual().xml()[:500])
    (folder / "bank.XML").write_bytes(Instance(AR.replace("ind-as", "in-gaap")).text("X", "D", "y").xml())
    (folder / "who.xml").write_bytes(results().text("Symbol", "Q", "NOBODY").xml())
    (folder / "copy.xml").write_bytes((folder / "a.xml").read_bytes())
    (folder / "zed.xml").write_bytes(results().text("Symbol", "Q", "ZED").xml())
    assert run_folder(setup) == 2
    text = capsys.readouterr().out
    assert "imported 2 files, unchanged 0, refused 4, duplicates 1" in text
    for reason in ("not an XBRL instance", "not a readable XML", "not supported yet", "NOBODY"):
        assert reason in text
    table = pd.read_csv(out / "ACME" / "ACME_consolidated.csv", index_col="field")
    assert table.loc["revenue", "2026"] == 1000
    ratios = pd.read_csv(out / "ZED" / "ZED_consolidated_ratios.csv", index_col="ratio")
    assert list(ratios.index)[-5:] == ["reported_profit_after_tax", "reported_pat_owners", "profit_discontinued",
                                       "reported_eps_basic", "reported_eps_diluted"]


def test_second_run_skips_and_new_file_is_merged_with_the_old(setup, capsys):
    folder, out, _ = setup
    assert run_folder(setup) == 0
    capsys.readouterr()
    assert run_folder(setup) == 0 and "imported 0 files, unchanged 1" in capsys.readouterr().out

    older = annual(start="2024-04-01", end="2025-03-31", before="2024-03-31", pnl=dict(OtherIncome=51))
    older.text("CorporateIdentityNumber", "D", "L1").text("NameOfCompany", "D", "Former Name Ltd")  # CIN was learned
    (folder / "b.xml").write_bytes(older.xml())
    run_folder(setup)
    assert list(pd.read_csv(out / "ACME" / "ACME_consolidated.csv", index_col="field").columns) == ["2025", "2026"]

    (out / "ACME" / "ACME_consolidated.csv").unlink()                 # a lost result is written again
    run_folder(setup)
    assert (out / "ACME" / "ACME_consolidated.csv").exists()

    state = json.loads((out / "import_state.json").read_text())
    state["code"] = "older rules"                            # changed rules apply to all files
    (out / "import_state.json").write_text(json.dumps(state))
    capsys.readouterr()
    run_folder(setup)
    assert "imported 2 files" in capsys.readouterr().out


def test_single_files(setup, tmp_path, capsys):
    folder, _, table = setup
    a = str(folder / "a.xml")
    assert main([a, "--json", str(tmp_path / "o.json"), "--csv", str(tmp_path / "o.csv"), *table]) == 0
    value = next(v for v in json.loads((tmp_path / "o.json").read_text())[0]["values"] if v["field"] == "revenue")
    assert (value["value"], value["source_ref"]) == (1000, "xbrl:RevenueFromOperations@D")
    assert (tmp_path / "o.csv").exists()

    wrong = folder / "wrong.xml"
    wrong.write_bytes(annual(bs=dict(EquityAndLiabilities=800)).xml())
    assert main([str(wrong)]) == 1 and "FAILED FY2026 BS: total assets" in capsys.readouterr().out
    assert main([str(wrong), str(folder / "none.xml")]) == 2
    with pytest.raises(SystemExit):
        main([a, "--folder", str(folder)])


def test_stated_split_and_outdated_tables(setup, tmp_path, capsys):
    folder, out, table = setup
    older = annual(start="2024-04-01", end="2025-03-31", before="2024-03-31").text("CorporateIdentityNumber", "D", "L1")
    (folder / "b.xml").write_bytes(older.fact("BasicEarningsLossPerShare", "D", "10", unit="EPS", decimals="2").xml())
    actions = tmp_path / "actions.csv"
    actions.write_text("symbol,ex_date,factor\n")
    args = ["--folder", str(folder), "--csv-dir", str(out), *table, "--actions", str(actions)]
    main(args)
    actions.write_text("symbol,ex_date,factor\nACME,2025-09-01,2\n")
    capsys.readouterr()
    main(args)                                               # only the actions changed
    assert "SHARES ACME consolidated FY2026: 2 shares for each one before (corporate actions file)" in capsys.readouterr().out
    (folder / "a.xml").unlink()
    (folder / "b.xml").unlink()
    main(args)
    assert "OUTDATED ACME/consolidated" in capsys.readouterr().out


def test_a_renamed_folder_is_found_again(setup, capsys):
    folder, out, _ = setup
    (folder / "one").mkdir()
    (folder / "a.xml").rename(folder / "one" / "a.xml")
    run_folder(setup)
    (folder / "one").rename(folder / "two")
    capsys.readouterr()
    assert run_folder(setup) == 0 and "unchanged 1" in capsys.readouterr().out
    assert load_company(out, "ACME").fin.loc[2026, "revenue"] == 1000


def test_default_tables_are_the_newest_list_and_the_old_symbols(tmp_path):
    assert default_tables(tmp_path) == []
    (tmp_path / "company_aliases.csv").write_text("symbol,isin\n")
    assert default_tables(tmp_path) == []                    # old symbols alone are no company table
    for day in ("30_11_2026", "02_12_2026", "31_12_2025"):  # by date, not by name
        (tmp_path / f"equity_nse_{day}.csv").write_text("SYMBOL\n")
    (tmp_path / "equity_nse_copy.csv").write_text("SYMBOL\n")
    assert [p.name for p in default_tables(tmp_path)] == ["equity_nse_02_12_2026.csv", "company_aliases.csv"]
