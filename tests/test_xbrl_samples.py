"""Acceptance: every XBRL file kept in samples/xbrl/ goes through the same rules (skipped if there is none).

The curated samples (41 files of six companies, all of a supported kind) are kept apart from Watchlist/, which holds whatever
was downloaded, banks and filer errors included.

A file of a supported kind must import, with every identity check passing. The pinned figures (₹ crore)
are from companies of different industries and cover what ITC does not show.
"""

from datetime import date
from pathlib import Path

import pytest

from finlib.ratios import derive
from finlib.shares import share_basis
from finlib.sources.batch import checks_of, load, run_folder
from finlib.sources.companies import CompanyTable, default_tables
from finlib.taxonomy import Basis
from finlib.timeseries import merge
from finlib.valuation.inputs import build_case
from finlib.valuation.settings import Settings

ROOT = Path(__file__).parent.parent
SAMPLES = ROOT / "samples" / "xbrl"
FILES = sorted(SAMPLES.rglob("*.xml"))
pytestmark = pytest.mark.skipif(not FILES, reason="no XBRL files in samples/xbrl/")


@pytest.fixture(scope="module")
def series():
    table = CompanyTable.from_csv(*default_tables(ROOT / "input"))
    groups = {}
    for path in sorted(FILES, key=lambda p: "AR_" in p.name):       # results first: they state a symbol
        filing = load(path)
        groups.setdefault((table.resolve(filing.doc).key, filing.doc.basis), []).append((path.name, filing))
    return {k: merge(*k, files) for k, files in groups.items()}


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name[:22])
def test_every_file_passes_its_checks(path):
    failed = [f"FY{c.year} {c.name}" for c in checks_of(load(path)) if c.passed is False and c.severity == "error"]
    assert failed == []


PINNED = [
    ("INDUSTOWER", 2026, {"revenue": 32493.10, "pat": 7144.90, "lease_liabilities": 20206.0, "total_debt": 920.90}),
    ("INDUSTOWER", 2022, {"pat": 6373.10, "pat_owners": 6373.10}),          # owners' split left at zero
    ("INFY", 2024, {"revenue": 153670, "pat_owners": 26233, "lease_liabilities": 8359}),
    ("INFY", 2026, {"lease_liabilities": 9176}),                            # "Current lease liabilities"
    ("HEROMOTOCO", 2025, {"revenue": 40923.42, "pat": 4375.81, "lease_liabilities": 243.17}),
    ("NATIONALUM", 2026, {"lease_liabilities": 59.83, "eps": 31.56}),       # EPS tagged per class of shares
    ("NATIONALUM", 2024, {"eps": 10.83}),
]


@pytest.mark.parametrize("key,year,expected", PINNED)
def test_pinned_figures(series, key, year, expected):
    if (key, Basis.CONSOLIDATED) not in series:
        pytest.skip(f"no {key} files")
    row = derive(series[key, Basis.CONSOLIDATED].fin).loc[year]
    assert {k: row[k] for k in expected} == pytest.approx(expected, abs=0.005)


def test_no_split_is_seen_where_there_was_none(series):
    """None of these companies split its shares or issued a bonus in FY20–FY26; Indus merged in FY21."""
    for (key, basis), s in series.items():
        if key in {"ITC", "INFY", "HEROMOTOCO", "INDUSTOWER", "NATIONALUM"}:
            assert (share_basis(s.fin).later == 1.0).all(), key


def test_real_bonus_is_found_without_the_actions_file(series):
    """GAIL: 1:2 bonus in September 2022, after a buyback in the same year."""
    if ("GAIL", Basis.CONSOLIDATED) not in series:
        pytest.skip("no GAIL files")
    basis = share_basis(series["GAIL", Basis.CONSOLIDATED].fin)
    assert basis.factors == {2023: 1.5} and basis.later.loc[[2022, 2023]].tolist() == [1.5, 1.0]


def test_whole_folder_in_one_run(tmp_path):
    table = CompanyTable.from_csv(*default_tables(ROOT / "input"))
    report = run_folder(SAMPLES, tmp_path, table)
    assert report.refused == {} and report.exit_code == 0


# Base cash flow (₹ crore), lease cost of the latest year, shares (crore), status. The WACC of 11 % is a test figure.
VALUATION = [
    ("GAIL", 2166.2, 1126.08, 657.51, "not meaningful"), ("HEROMOTOCO", 4252.7, 80.35, 20.03, "weak"),
    ("INDUSTOWER", 3330.5, 4093.37, 263.82, "weak"), ("INFY", 28021.8, 2824.0, 405.37, "usable"),
    ("ITC", 16675.1, 68.24, 1253.71, "weak"), ("NATIONALUM", 2652.1, 4.62, 183.66, "weak")]


@pytest.mark.parametrize("key,base,lease,shares,status", VALUATION)
def test_valuation_inputs(series, key, base, lease, shares, status):
    if (key, Basis.CONSOLIDATED) not in series:
        pytest.skip(f"no {key} files")
    s = series[key, Basis.CONSOLIDATED]
    if s.fin.index[-1] != (2025 if key == "GAIL" else 2026):
        pytest.skip("other years than the pinned ones")
    case = build_case(s, Settings().with_values(wacc="11%", value_date="balance_sheet"), today=date(2026, 12, 11))
    assert case.status == status, case.reasons
    assert (case.inputs.base_fcf, case.inputs.shares_cr) == pytest.approx((base, shares), abs=0.06)
    assert case.history["lease_cost"].iloc[-1] == pytest.approx(lease, abs=0.01)


def test_lease_cost_does_not_depend_on_the_filing():
    """Indus Towers moved lease interest from lease payments to interest paid, also for the year before."""
    costs = []
    for path in (p for p in FILES if p.name.startswith("AR_XBRL_INDUSTOWER")):
        filing = load(path)
        costs += [row["lease_cost"] for fy, row in derive(merge("X", Basis.CONSOLIDATED, [(path.name, filing)]).fin).iterrows() if fy == 2025]
    if len(costs) < 2:
        pytest.skip("needs the FY2025 and FY2026 reports")
    assert max(costs) / min(costs) < 1.02
