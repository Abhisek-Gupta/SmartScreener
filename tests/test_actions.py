"""One file of splits and bonus issues from the lists of NSE and BSE."""

from datetime import date

import pytest

from finlib.sources.actions import main, parse_purpose
from finlib.sources.companies import read_action_rows, read_actions


@pytest.mark.parametrize("text, expected", [
    ("Bonus issue 1:2", [("bonus", 1.5)]), (" Bonus 3:1", [("bonus", 4)]), ("Bonus- 1:1", [("bonus", 2)]), ("Bonus 1: 1", [("bonus", 2)]),
    ("Bonus 1:1 /Dividend- Rs 29 Per Share", [("bonus", 2)]),
    ("Stock  Split From Rs.10/- to Rs.2/-", [("split", 5)]),
    ("Face Value Split (Sub-Division) - From Rs 2 /- Per Share To Re 1/- Per Share", [("split", 2)]),
    ("Bonus 1:2/Face Value Split (Sub-Division) From Rs 2/- Per Share To Re 1/- Per Share", [("bonus", 1.5), ("split", 2)]),
    ("Consolidation Of Equity Shares From Re 1 Per Share To Rs 10 Per Share", [("consolidation", 0.1)]),
    ("Capital Reduction Rs 10 To Rs 3.30 / Consolidation Rs 3.30 To Rs.10", [("consolidation", None), ("capital_reduction", None)]),
    ("Consolidation of Shares", [("consolidation", None)]), ("Bonus issue 44100", [("bonus", None)]), ("Bonus issue 0:0", [("bonus", None)]),
    ("Stock  Split From Rs.1/- to Rs.10/-", [("split", None)]),                         # the wrong way round
    ("Scheme Of Arrangement - Bonus Ncrps 4:1", []), ("Scheme Of Arangement- Bonus - 1 Debenture For 1 Equity Share Held", []),
    ("Final Dividend - Rs. - 5.0000", []), ("Right Issue of Equity Shares", []), ("Spin Off", []), ("Annual General Meeting", [])])
def test_purpose(text, expected):
    assert [(kind, factor) for kind, factor, _ in parse_purpose(text)] == expected


def write(folder, nse=(), bse=(), day="01_12_2026"):
    (folder / f"corporateaction_nse_{day}.csv").write_text(
        '﻿"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE"\n'
        + "".join(f'"{s}","{s} Limited","EQ","{p}","10","{d}","-"\n' for s, d, p in nse), encoding="utf-8")
    (folder / f"corporate_action_bse_{day}.csv").write_text(
        "Security Code,Security Name,Company Name,Ex Date,Purpose,Record Date\n" + "".join(f"{s},X,{s} Ltd,{d},{p},-\n" for s, d, p in bse))


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "equity_nse_01_12_2026.csv").write_text("SYMBOL,NAME OF COMPANY, ISIN NUMBER\nAAA,A,INE001A01011\nBBB,B,INE002A01011\n")
    (tmp_path / "equity_bse_01_12_2026.csv").write_text("Security Code,Issuer Name,ISIN No\n500001,A,INE001A01011\n500003,C,INE003A01011\n")
    return tmp_path


def result(folder):
    assert main(["--folder", str(folder)]) == 0
    return {(a.symbol, str(a.ex_date), a.kind): a for a in read_action_rows(folder / "corporate_actions.csv")}


def test_both_exchanges_become_one_row(folder, capsys):
    write(folder, [("AAA", "06-Sep-2022", "Bonus 1:2"), ("BBB", "01-Jun-2023", "Bonus 1:1"), ("GONE", "01-Jun-2023", "Bonus 1:1")],
          [("500001", "06 Sep 2022", "Bonus issue 1:2"), ("500003", "02 Jun 2023", "Stock  Split From Rs.10/- to Rs.1/-"),
           ("500003", "05 Jun 2023", "Final Dividend - Rs. - 5.0000")])
    rows = result(folder)
    assert {k: (a.factor, a.source, a.status) for k, a in rows.items()} == {
        ("AAA", "2022-09-06", "bonus"): (1.5, "nse+bse", "used"), ("BBB", "2023-06-01", "bonus"): (2, "nse", "used"),
        ("500003", "2023-06-02", "split"): (10, "bse", "used")}
    assert rows["AAA", "2022-09-06", "bonus"].text == "NSE: Bonus 1:2 | BSE: Bonus issue 1:2"
    assert "left out: 1 rows" in capsys.readouterr().out
    assert main(["--folder", str(folder)]) == 0 and "unchanged" in capsys.readouterr().out


def test_contradictions_are_not_used_until_decided(folder):
    write(folder, [("AAA", "06-Sep-2022", "Bonus 1:2"), ("AAA", "06-Sep-2024", "Bonus 1:1")],
          [("500001", "06 Sep 2022", "Bonus issue 2:1"), ("500001", "09 Sep 2024", "Bonus issue 1:1"), ("500003", "02 Jun 2023", "Consolidation of Shares")])
    rows = result(folder)
    assert len(rows) == 4 and all(a.factor is None and a.status == "review" for a in rows.values())
    assert {a.note.split(";")[0] for a in rows.values()} == {"the ratios differ", "no ratio in the text", "the same ratio also on 2024-09-09", "the same ratio also on 2024-09-06"}
    path = folder / "corporate_actions.csv"
    assert read_actions(path) == {}
    path.write_text(path.read_text().replace("500003,2023-06-02,,", "500003,2023-06-02,0.1,"))
    assert read_actions(path) == {"500003": [(date(2023, 6, 2), 0.1)]}                  # at once, and after the next run
    row = result(folder)["500003", "2023-06-02", "consolidation"]
    assert (row.factor, row.source, row.status) == (0.1, "hand", "used") and result(folder)["500003", "2023-06-02", "consolidation"] == row


def test_rows_typed_by_hand_are_kept(folder):
    write(folder, [("AAA", "06-Sep-2022", "Bonus 1:2"), ("BBB", "01-Jun-2023", "Bonus 1:1")])
    (folder / "corporate_actions.csv").write_text("symbol,ex_date,factor,note\nAAA,2022-09-06,1.5\nBBB,2023-06-01,1,not a bonus\nOLD,2020-01-01,2\n")
    rows = result(folder)
    assert rows["AAA", "2022-09-06", "bonus"].source == "nse"                           # confirmed by the exchange
    assert (rows["BBB", "2023-06-01", ""].factor, rows["BBB", "2023-06-01", ""].source) == (1, "hand") and len(rows) == 3
    assert rows["OLD", "2020-01-01", ""].factor == 2 and result(folder) == rows


def test_a_newer_file_counts_for_the_dates_it_covers(folder):
    write(folder, [("AAA", "06-Sep-2022", "Bonus 1:2"), ("BBB", "01-Nov-2026", "Bonus 1:1"), ("AAA", "20-Nov-2026", "Dividend")])
    write(folder, [("AAA", "15-Oct-2026", "Dividend"), ("BBB", "05-Dec-2026", "Bonus 2:1")], day="31_12_2026")      # the one of 1 November was called off
    assert sorted(result(folder)) == [("AAA", "2022-09-06", "bonus"), ("BBB", "2026-12-05", "bonus")]


def test_nothing_is_written_if_a_file_is_missing_or_odd(folder, capsys):
    assert main(["--folder", str(folder)]) == 2 and "corporateaction_nse" in capsys.readouterr().err
    write(folder, [("AAA", "06/09/2022", "Bonus 1:2")])
    assert main(["--folder", str(folder)]) == 2 and "not a date" in capsys.readouterr().err
    assert not (folder / "corporate_actions.csv").exists()
