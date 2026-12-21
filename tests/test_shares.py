"""Splits and bonus issues (rule D11). Profit grows 10 % a year; only the share count changes."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finlib.ratios import compute_ratios, growth_summary, reported_figures
from finlib.shares import share_basis
from finlib.sources.companies import read_actions
from finlib.sources.xbrl import XbrlError
from finlib.taxonomy import Basis
from finlib.timeseries import CompanySeries

YEARS = [2021, 2022, 2023, 2024]
PROFIT = [100.0, 110.0, 121.0, 133.1]


def frame(capital, face, count, **kw):
    """``count``: shares (crore) behind the EPS of each year."""
    data = dict(profit_after_tax=PROFIT, pat_owners=PROFIT, profit_discontinued=0.0, paid_up_capital=capital,
                face_value=face, eps_basic=[p / c for p, c in zip(PROFIT, count)], share_issue_proceeds=0.0)
    return pd.DataFrame(data | kw, index=YEARS)


def check_smooth(fin, count, **kw):
    r = compute_ratios(fin, **kw)
    assert r["eps"].tolist() == pytest.approx([p / count for p in PROFIT])
    assert r["eps_growth"].iloc[1:].tolist() == pytest.approx([0.1] * 3)
    g = growth_summary(fin, (3,), kw.get("originals"), kw.get("breaks", ()), kw.get("actions"), kw.get("face_value"))
    assert g.loc["eps", "3y_cagr"] == pytest.approx(0.1)
    return r


def test_nothing_happened():
    r = check_smooth(frame([10] * 4, [1] * 4, [10] * 4), 10)
    assert not r["shares_adjusted"].any() and r.attrs["share_notes"] == []


def test_split():
    fin = frame([10] * 4, [10, 10, 2, 2], [1, 1, 5, 5], dividends_paid=-50.0, total_equity=500.0)
    r = check_smooth(fin, 5)
    assert r["shares_cr"].tolist() == [5] * 4 and r["dps"].tolist() == [10] * 4 and r["bvps"].tolist() == [100] * 4
    assert r["shares_adjusted"].tolist() == [True, True, False, False]
    assert "face value changed, 5 shares" in r.attrs["share_notes"][0]
    assert reported_figures(fin)["reported_eps_basic"].tolist() == fin["eps_basic"].tolist()     # as filed


@pytest.mark.parametrize("ratio", [2, 1.5, 1.1])
def test_bonus(ratio):
    check_smooth(frame([10, 10, 10 * ratio, 10 * ratio], [1] * 4, [10, 10, 10 * ratio, 10 * ratio]), 10 * ratio)


def test_split_and_bonus_in_one_year_and_in_two_years():
    check_smooth(frame([10, 10, 20, 20], [10, 10, 5, 5], [1, 1, 4, 4]), 4)
    check_smooth(frame([10, 10, 10, 20], [10, 10, 5, 5], [1, 1, 2, 4]), 4)


def test_consolidation_of_shares():
    check_smooth(frame([10] * 4, [1, 1, 10, 10], [10, 10, 1, 1]), 1)


def test_eps_already_on_the_later_basis():
    """A comparative column, or a bonus between the year end and the board meeting."""
    check_smooth(frame([10, 10, 20, 20], [1] * 4, [10, 20, 20, 20]), 20)
    r = check_smooth(frame([10] * 4, [1] * 4, [10, 10, 10, 20]), 20)        # after the latest year end
    assert "EPS already uses 2 times" in r.attrs["share_notes"][0] and r["shares_cr"].tolist() == [20] * 4


def test_growth_into_a_restated_year():
    fin = frame([10, 10, 10, 20], [1] * 4, [10, 10, 20, 20])                # FY2023 from the FY2024 report
    first = fin.loc[[2023]].assign(eps_basic=12.1)                          # as first filed, old count
    check_smooth(fin, 20, originals=first)


def test_merger_and_fresh_issue_are_not_a_bonus():
    merger = frame([10, 10, 14.57, 14.57], [1] * 4, [10, 10, 12, 14.57])
    midyear = frame([10, 10, 20, 20], [1] * 4, [10, 10, 15, 20])
    first_day = frame([10, 10, 20, 20], [1] * 4, [10, 10, 20, 20], total_equity=[500, 600, 1400, 1500],
                      total_comprehensive_income=100.0)
    for fin in (merger, midyear, first_day):
        r = compute_ratios(fin)
        assert r["eps"].tolist() == pytest.approx(fin["eps_basic"].tolist()) and not r["shares_adjusted"].any()
        assert "not as a bonus issue" in r.attrs["share_notes"][0]


def test_bonus_with_a_buyback_in_the_same_year():
    """As GAIL in FY2023: 1.3 % of the shares bought back, then a 1:2 bonus, so capital rises by 48 %."""
    fin = frame([10, 10, 14.81, 14.81], [1] * 4, [10, 10, 14.85, 14.81], share_buyback=[0, 0, -30, 0])
    b = share_basis(fin)
    assert b.factors == {2023: 1.5} and "bonus issue, 1.5 shares" in b.notes[0]
    assert compute_ratios(fin)["eps"].tolist() == pytest.approx([100 / 15, 110 / 15, 121 / 14.85, 133.1 / 14.81])


def test_unusual_rise_without_money_is_unclear():
    """Not enough to call it a merger: EPS uses the new count all year and nothing came in."""
    for capital, bought in ((14.81, 0.0), (14.57, 0.0), (27.2, -30.0)):     # the last fits 2.75 and 2.8
        fin = frame([10, 10, capital, capital], [1] * 4, [10, 10, capital, capital], share_buyback=[0, 0, bought, 0])
        r = compute_ratios(fin)
        assert r["eps"].isna().tolist() == [True, True, False, False], capital
        assert "corporate actions file" in r.attrs["share_notes"][0]


def test_buyback_is_not_a_split():
    fin = frame([10, 10, 10, 8], [1] * 4, [10, 10, 10, 9.6])
    assert compute_ratios(fin)["eps"].tolist() == pytest.approx(fin["eps_basic"].tolist())


def test_unclear_case_is_left_out_until_the_user_decides():
    fin = frame([10, 10, 20, 20], [1] * 4, [10, 10, 20, 20], share_issue_proceeds=np.nan)
    r = compute_ratios(fin)
    assert r["eps"].isna().tolist() == [True, True, False, False] and np.isnan(r.loc[2023, "eps_growth"])
    assert "corporate actions file" in r.attrs["share_notes"][0]
    check_smooth(fin, 20, actions={2023: 2.0})
    assert compute_ratios(fin, actions={2023: 1.0})["eps"].tolist() == pytest.approx(fin["eps_basic"].tolist())


def test_wrong_face_value_in_one_filing():
    middle = frame([10] * 4, [1, 1, 10, 1], [10] * 4)
    check_smooth(middle, 10)                                                # it cancels out
    r = compute_ratios(frame([10] * 4, [1, 1, 1, 10], [10] * 4))
    assert r["eps"].isna().tolist() == [True, True, True, False]
    assert any("one of them is wrong" in n for n in r.attrs["share_notes"])


def test_year_without_share_data():
    b = share_basis(frame([10, 0, 10, 10], [1, 0, 1, 1], [10] * 4))
    assert b.later.tolist() == [1] * 4 and np.isnan(b.shares[2022])


def test_outside_shareholders_do_not_look_like_a_bonus():
    fin = frame([10] * 4, [1] * 4, [10] * 4).assign(pat_owners=np.nan, non_controlling_interest=50.0)
    fin["eps_basic"] = [p * 0.5 / 10 for p in PROFIT]                       # half belongs to others
    assert share_basis(fin).later.tolist() == [1] * 4


def test_stated_action_just_before_the_year_end():
    """Ex-date in March, shares issued in April: the capital rises a year later, and it must count once."""
    for count in ([10, 10, 20, 20], [10, 20, 20, 20]):                      # EPS of FY2022 as filed, or already with the new shares
        check_smooth(frame([10, 10, 20, 20], [1] * 4, count), 20, actions={2022: 2.0})
    twice = frame([10, 10, 20, 40], [1] * 4, [10, 10, 20, 40])
    check_smooth(twice, 40, actions={2022: 2.0, 2024: 2.0})
    for last in (10, 20):
        b = share_basis(frame([10] * 4, [1] * 4, [10, 10, 10, last]), {2024: 2.0})
        assert b.later.tolist() == [2] * 4 and "not yet in the year-end capital" in b.notes[0]


def test_shares_issued_beside_a_stated_bonus():
    b = share_basis(frame([10, 10, 30, 30], [1] * 4, [10, 10, 30, 30]), {2023: 2.0})
    assert b.factors == {2023: 2.0} and b.issues == {2023: pytest.approx(1.5)}


def test_user_actions_file(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("symbol,ex_date,factor,note\nabc,2022-07-28,10,split\nABC,2023-03-31,2,bonus\nABC,2019-01-01,5,old\n")
    actions = read_actions(path)
    s = CompanySeries("ABC", Basis.CONSOLIDATED, frame([10] * 4, [1] * 4, [10] * 4), pd.DataFrame(),
                      year_ends={y: date(y, 3, 31) for y in YEARS})
    assert s.actions_by_year(actions["ABC"]) == {2023: 20.0}                # the first two; the last is too old
    path.write_text("symbol,ex_date,factor\nABC,28-07-2022,10\n")
    with pytest.raises(XbrlError, match="line 2"):
        read_actions(path)


@pytest.mark.parametrize("face,listed,year", [
    ([10, 10, 100, 10], 10, 2),             # back to the list's value the next year
    ([10, 10, 10, 100], 10, 3),             # the latest year
    ([10, 10, 3246, 10], 10, 2),            # the paid-up capital typed as face value
    ([47.6, 47.6, 47.6, 47.6], 10, 0),      # no share has such a face value
    ([10, 976.7, 10, 1], 1, 1),             # before a split
])
@pytest.mark.parametrize("with_eps", [True, False])
def test_doubtful_face_value_gives_way_if_eps_confirms_the_lists(face, listed, year, with_eps):
    """With EPS on the list's count, two sources agree and the list's face value is used (2026-12-16); without EPS
    nothing confirms either, so the filed one is used, with a warning."""
    fin = frame([10] * 4, face, [10 / listed] * 4)
    if not with_eps:
        fin["eps_basic"] = float("nan")
    basis = share_basis(fin, None, listed)
    y = YEARS[year]
    if with_eps:
        assert basis.shares[y] == pytest.approx(10 / listed) and y in basis.replaced and y not in basis.doubts
        assert basis.replaced[y] in basis.notes and "EPS confirms it" in basis.replaced[y]
    else:
        assert basis.shares.tolist() == pytest.approx([10 / f for f in face])
        assert y in basis.doubts and basis.doubts[y] in basis.notes and not basis.replaced
        assert "seems wrong" in basis.doubts[y] and f"exchange list has ₹{listed}" in basis.doubts[y]


@pytest.mark.parametrize("face,count,listed", [
    ([10, 10, 2, 2], [1, 1, 5, 5], 2),          # a split
    ([10, 10, 2, 2], [1, 5, 5, 5], 2),          # the same, and the EPS of the year before already uses it
    ([1, 1, 10, 10], [10, 10, 1, 1], 10),       # a consolidation
    ([10, 10, 10, 10], [1, 1, 1, 1], 2),        # split after the latest year end
    ([10, 10, 10, 10], [1, 1, 1, 5], 2),        # the same, and EPS already uses it
    ([10, 1, 1, 1], [1, 10, 10, 10], 10),       # back at the list's value since: EPS confirms the filing
    ([6, 6, 2, 2], [1, 1, 3, 3], 2),            # an unusual but real face value
])
def test_plausible_face_values_get_no_warning(face, count, listed):
    basis = share_basis(frame([10] * 4, face, count), None, listed)
    assert basis.shares.tolist() == pytest.approx([10 / f for f in face]) and not basis.doubts


def test_corrected_face_value_clears_the_warning():
    fin = frame([10] * 4, [10, 10, 3246, 10], [1] * 4)
    fin["eps_basic"] = float("nan")                         # nothing confirms the list's value: a warning, not a replacement
    assert share_basis(fin, None, 10).doubts
    fin = frame([10] * 4, [10, 10, 3246, 10], [1] * 4)
    fin.loc[YEARS[2], "face_value"] = 10
    assert not share_basis(fin, None, 10).doubts
    check_smooth(fin, 1, face_value=10)


@pytest.mark.parametrize("count,warned", [(10.1, False), (float("nan"), True)])
def test_paid_up_capital_that_differs_from_the_balance_sheet_gets_a_warning(count, warned):
    """EPS on the paid-up count confirms it; missing, nothing confirms either: as filed, with a warning."""
    fin = frame([10.1] * 4, [1] * 4, [10.1, 10.1, 10.1, count], equity_share_capital=[10.1, 10.1, 10.1, 101.2])
    basis = share_basis(fin)
    assert basis.shares.tolist() == pytest.approx([10.1] * 4)                           # as filed
    assert list(basis.capital_doubts) == ([2024] if warned else [])
    if warned:
        text = basis.capital_doubts[2024]
        assert text in basis.notes and "FY2024" in text and "₹10.10 crore" in text and "₹101.20 crore" in text
    fin.loc[2024, "paid_up_capital"] = 101.2                                            # corrected
    assert not share_basis(fin).capital_doubts


@pytest.mark.parametrize("paid,balance", [(10, 10.4), (0, 50), (10, 0), (10, float("nan"))])
def test_capital_without_a_disagreement_gets_no_warning(paid, balance):
    assert not share_basis(frame([paid] * 4, [1] * 4, [99] * 4, equity_share_capital=balance)).capital_doubts


def test_paid_up_capital_gives_way_to_the_balance_sheet_if_eps_confirms_it():
    """Vesuvius FY2024: ₹202.3 crore paid-up capital filed, ₹20.3 crore in the balance sheet and behind EPS. Taken as filed it
    looked like a 10x rise, and the real split of the next year was then counted a second time."""
    fin = frame([20.3, 202.3, 20.3, 20.3], [10, 10, 1, 1], [2.03, 2.03, 20.3, 20.3], equity_share_capital=[20.3] * 4)
    basis = share_basis(fin, {YEARS[2]: 10.0}, 1.0)
    assert basis.shares.tolist() == pytest.approx([2.03, 2.03, 20.3, 20.3]) and list(basis.replaced) == [YEARS[1]]
    assert basis.adjusted_shares.tolist() == pytest.approx([20.3] * 4)                  # the split once
    assert "₹202.30 crore" in basis.replaced[YEARS[1]] and not basis.capital_doubts
