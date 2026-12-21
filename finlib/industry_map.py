"""Which filing format a company of an industry is expected to file in (Milestone 8, step 2: "a taxonomy for each industry").

The formats follow the **company type**, not the industry (docs/milestone8_design.md §4.1): an ordinary company files the same
format whether it makes cement or software. What the industry gives is the *expectation*: banks file as banks, insurers as insurers,
and in *Financial Services → Finance* a company may be an NBFC or file as an ordinary company (a holding or investment company
need not be registered as an NBFC). So each *basic industry* of NSE's classification maps to the set of formats it may file in, and
anything not named is ordinary.

Formats: ``ordinary`` (Ind AS, the format read today), ``nbfc``, ``bank``, ``insurer``. The company types of the database are the same
words, with ``non_financial`` for ordinary. A company whose filed type is outside its industry's set is worth a look, not an error:
the industry is BSE's and may be late, and the type is the filings'.
"""

from __future__ import annotations

ORDINARY = frozenset({"ordinary"})
BANK, INSURER, NBFC = frozenset({"bank"}), frozenset({"insurer"}), frozenset({"nbfc"})

BY_BASIC_INDUSTRY: dict[str, frozenset[str]] = {
    "Private Sector Bank": BANK, "Public Sector Bank": BANK, "Other Bank": BANK,
    "Life Insurance": INSURER, "General Insurance": INSURER,
    "Non Banking Financial Company (NBFC)": NBFC, "Housing Finance Company": NBFC, "Microfinance Institutions": NBFC,
    "Financial Institution": NBFC | BANK,                       # development banks and the like: some file as banks
    "Investment Company": NBFC | ORDINARY, "Holding Company": NBFC | ORDINARY, "Other Financial Services": NBFC | ORDINARY,
    "Asset Management Company": NBFC | ORDINARY, "Stockbroking & Allied": NBFC | ORDINARY,
    "Other Capital Market related Services": NBFC | ORDINARY, "Financial Products Distributor": NBFC | ORDINARY,
    "Depositories, Clearing Houses and Other Intermediaries": NBFC | ORDINARY, "Exchange and Data Platform": NBFC | ORDINARY,
    "Ratings": ORDINARY, "Insurance Distributors": ORDINARY, "Financial Technology (Fintech)": NBFC | ORDINARY,
}
TYPE_FORMAT = {"non_financial": "ordinary", "bank": "bank", "nbfc": "nbfc", "insurer": "insurer"}      # "unknown" says nothing


def expected_formats(basic_industry: str) -> frozenset[str]:
    """The formats a company of this basic industry may file in; ordinary for every industry not named."""
    return BY_BASIC_INDUSTRY.get(basic_industry, ORDINARY)


def mismatch(basic_industry: str, company_type: str) -> bool:
    """The filed type is known and the industry does not expect it."""
    filed = TYPE_FORMAT.get(company_type)
    return filed is not None and filed not in expected_formats(basic_industry)
