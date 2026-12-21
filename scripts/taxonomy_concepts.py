"""One-off: draft concept lists of the five Integrated Filing (finance) formats, from the taxonomy archives of ``input/taxonomy/``.

    python scripts/taxonomy_concepts.py [--out finlib/xbrl_maps] [--force]

Reads each format's presentation linkbase (which statement and role a concept is in, its order and depth), the shared label file and
the schema (type, balance, period type), and writes ``<format>.csv``. Concepts already mapped by the ordinary map (``xbrl_map.COMMON``
and its tables) get their standard field and ``kind`` core; the rest are ``kind`` type (a monetary line of the statements or the ratios
of the format: its field is named in phase 3), ``detail`` (a breakdown) or ``left_out`` (text, segments, defaults, related parties).
**The CSV is then the master and is edited by hand: an existing file is never overwritten without ``--force``.**
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finlib.sources import xbrl_map  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TAXONOMY = ROOT / "input" / "taxonomy"
# format → (archive, folder inside, presentation linkbase). The Ind AS archive is misnamed: it holds the "other than bank" format of 2026.
FORMATS = {
    "other_than_bank": ("Integrated_Filing_Financial_Ind_AS.zip", "IntegratedFinance_OtherThanBank", "in-capmkt-pre-2026-01-31.xml"),
    "nbfc": ("Integrated_Filing_Financial_NBFC.zip", "IntegratedFinance_NBFC", "in-capmkt-pre-2026-01-31.xml"),
    "bank": ("Integrated_Filing_Financial_Banking.zip", "IntegratedFinance_Banking", "in-capmkt-pre-2026-01-31.xml"),
    "life_insurer": ("Integrated_Filing_Financial_Life_Insurance.zip", "IntegratedFinance_LI", "in-capmkt-pre-2025-01-31.xml"),
    "general_insurer": ("Integrated_Filing_Financial_General_Insurance.zip", "IntegratedFinance_GI", "in-capmkt-pre-2025-01-31.xml"),
}
COLUMNS = ["concept", "statement", "kind", "standard_field", "combine", "rank", "sign", "role", "depth", "order", "period", "balance", "type", "label", "note"]
LINK, XLINK, XSD = "{http://www.xbrl.org/2003/linkbase}", "{http://www.w3.org/1999/xlink}", "{http://www.w3.org/2001/XMLSchema}"
STATEMENT_OF = [(re.compile(r"^(QuarterlyAndHalfYearlyFinancialResultFormat|StatementOfFinancialResultsOf)"), "pl"),
                (re.compile(r"^(StatementOfAssetsAndLiabilities|BalanceSheetOf)"), "bs"), (re.compile(r"^CashFlowStatement"), "cf"),
                (re.compile(r"^FinancialDetailsOfTheCompany$"), "ratios"),
                (re.compile(r"^(DisclosureOfGeneralInformation)"), "general"),
                (re.compile(r"^(Other|ShareholdersAccount|PolicyholdersAccount)(?!FinancialItemAsFelt)"), "detail")]
PRIORITY = ["pl", "bs", "cf", "ratios", "detail", "general", "other", "other_names"]


def statement_of(role: str) -> str:
    return next((s for pattern, s in STATEMENT_OF if pattern.match(role)), "other")


Assignment = tuple[str, str, int, str]            # standard field, combine (first_of | sum), rank, sign (outflow | "")


def known_fields() -> dict[str, list[Assignment]]:
    """Concept → the fields the ordinary map reads it for. ``first_of``: the first of a field's concepts that is present, by ``rank``;
    ``sum``: the field is the sum of its concepts that are present (the ordinary map's ``parts``)."""
    out: dict[str, list[Assignment]] = {}
    for name, source in xbrl_map.COMMON.items():
        sign = "outflow" if source.outflow else ""
        for rank, concept in enumerate(source.concepts):
            out.setdefault(concept, []).append((name, "first_of", rank, sign))
        for concept in source.parts:
            out.setdefault(concept, []).append((name, "sum", 0, sign))
    return out


# What the formats call things, as the ordinary map does not know it (decided 2026-12-19, M8-11 to M8-13): only the core fields are
# named here; the fields of a type (interest, NPAs, premiums …) stay empty until phase 3. A concept listed for a format replaces what the
# ordinary map would say of it. Entries: (concept, field, combine, rank, sign, note).
GAAP = [   # Indian GAAP, as "other than bank" (and, where the names are the same, banks and insurers) file
    ("DepreciationAndAmortisationExpense", "depreciation", "first_of", 0, "", ""),
    ("ProfitBeforeExceptionalAndExtraordinaryItemsAndTax", "profit_before_exceptional", "first_of", 0, "", ""),
    ("ExceptionalItems", "exceptional_items", "first_of", 0, "", ""),
    ("ProfitLossForThePeriodFromContinuingOperations", "pat_continuing", "first_of", 0, "", ""),
    ("ProfitLossFromDiscontinuingOperationAfterTax", "profit_discontinued", "first_of", 0, "", ""),
    ("ProfitLossForPeriodBeforeMinorityInterest", "profit_after_tax", "first_of", 0, "", "consolidated: the whole profit, minority included"),
    ("ProfitLossForThePeriod", "profit_after_tax", "first_of", 1, "", "standalone: the profit; consolidated: after minority, used only if the whole profit is not filed"),
    ("ProfitLossForThePeriod", "pat_owners", "first_of", 0, "", ""),
    ("ProfitLossOfMinorityInterest", "pat_nci", "first_of", 0, "", ""),
    ("ShareOfProfitLossOfAssociates", "share_of_associates", "first_of", 0, "", ""),
    ("ShareCapital", "equity_share_capital", "first_of", 0, "", ""),
    ("ReservesAndSurplus", "other_equity", "first_of", 0, "", "Indian GAAP: reserves and surplus are what Ind AS calls other equity"),
    ("ShareholdersFunds", "equity_owners", "first_of", 0, "", ""),
    ("ShareholdersFunds", "total_equity", "sum", 0, "", "with the minority interest, where there is one"),
    ("MinorityInterest", "total_equity", "sum", 0, "", ""),
    ("MinorityInterest", "non_controlling_interest", "first_of", 0, "", ""),
    ("LongTermBorrowings", "borrowings_noncurrent", "first_of", 0, "", ""),
    ("ShortTermBorrowings", "borrowings_current", "first_of", 0, "", ""),
    ("TradePayables", "trade_payables", "first_of", 0, "", ""),
    ("TradeReceivables", "trade_receivables", "first_of", 0, "", ""),
    ("IntangibleAssets", "intangibles", "first_of", 0, "", ""),
    ("PropertyPlantAndEquipmentCapitalWorkInProgress", "cwip", "first_of", 0, "", ""),
    ("IntangibleAssetsUnderDevelopmentOrWorkInProgress", "intangibles_under_dev", "first_of", 0, "", ""),
    ("ProceedsFromIssuingShares", "share_issue_proceeds", "first_of", 0, "", ""),
]
# The older results formats (BSE's in-bse-fin, FY2019-FY2024) use some other names; found by reading the archive (scripts/concept_report.py).
OLDER = {
    "other_than_bank": [
        ("Revenue", "total_income", "first_of", 1, "", "older format: Revenue is revenue from operations PLUS other income (checked on a filing), not RevenueFromOperations"),
        ("TangibleAssets", "ppe", "first_of", 1, "", "older format"),
        ("TangibleAssetsCapitalWorkInProgress", "cwip", "first_of", 1, "", "older format"),
        ("ProceedsFromSalesOfTangibleAssetsClassifiedAsInvestingActivities", "ppe_sale_proceeds", "first_of", 1, "", "older format"),
        ("PurchaseOfTangibleAssetsClassifiedAsInvestingActivities", "capex", "sum", 0, "outflow", "older format"),
    ],
    "nbfc": [], "bank": [],
    "life_insurer": [("ReserveAndSurplus", "other_equity", "first_of", 1, "", "older format"),
                     ("ShareholderFund", "equity_owners", "first_of", 1, "", "older format"),
                     ("ShareholderFund", "total_equity", "sum", 0, "", "older format"),
                     ("ProvisionsForTax", "total_tax", "first_of", 1, "", "older format")],
    "general_insurer": [("ReserveAndSurplus", "other_equity", "first_of", 1, "", "older format"),
                        ("ShareholderFund", "equity_owners", "first_of", 1, "", "older format"),
                        ("ShareholderFund", "total_equity", "sum", 0, "", "older format")],
}
COMMON_UNNAMED = [("ProceedsFromChangesInOwnershipInterestsInSubsidiariesThatDoNotResultInLossOfControl", "type"),
                  ("PaymentsFromChangesInOwnershipInterestsInSubsidiariesThatDoNotResultInLossOfControl", "type")]
# Known to the format but not a core field: (concept, kind). Older names and concepts that every format's filings carry.
UNNAMED = {
    "other_than_bank": [("FixedAssets", "type"), *COMMON_UNNAMED, ("OutstandingDuesOfMicroEnterprisesAndSmallEnterprises", "type"),
                        ("OutstandingDuesOfCreditorsOtherThanMicroEnterprisesAndSmallEnterprises", "type"),
                        ("PaidUpValueOfDebtCapital", "type"), ("FaceValueOfDebtSecurities", "type"), ("DebentureRedemptionReserve", "type")],
    "nbfc": [*COMMON_UNNAMED, ("IncomeTaxRelatingToItmesThatWillNotBeReclassifiedToProfitOrLoss", "type"),
             ("IncomeTaxRelatingToItmesThatWillBeReclassifiedToProfitOrLoss", "type")],
    "bank": [*COMMON_UNNAMED],
    "life_insurer": [*COMMON_UNNAMED, ("PolicyholdersFundExcludingLinkedAssets", "type"), ("NoOfInvestorComplaintsRemainingUnresolvedAtTheEndOfThePeriod", "left_out")],
    "general_insurer": [*COMMON_UNNAMED, ("PolicyholdersFund", "type"), ("ShareholderFund", "type"),
                        ("NoOfInvestorComplaintsRemainingUnresolvedAtTheEndOfThePeriod", "left_out")],
}
NBFC = [("TradeReceivables", "trade_receivables", "first_of", 0, "", "financial asset of an NBFC, not trade receivables of a seller")]
BANK = [
    ("Capital", "equity_share_capital", "first_of", 0, "", ""),
    ("ReservesAndSurplus", "other_equity", "first_of", 0, "", ""),
    ("Capital", "total_equity", "sum", 0, "", "a bank's balance sheet has no minority interest line"),
    ("ReservesAndSurplus", "total_equity", "sum", 0, "", ""),
    ("Capital", "equity_owners", "sum", 0, "", ""),
    ("ReservesAndSurplus", "equity_owners", "sum", 0, "", ""),
    ("CapitalAndLiabilities", "total_equity_and_liabilities", "first_of", 0, "", ""),
    ("ProfitLossFromOrdinaryActivitiesBeforeTax", "profit_before_tax", "first_of", 0, "", ""),
    ("ProfitLossFromOrdinaryActivitiesAfterTax", "pat_continuing", "first_of", 0, "", ""),
    ("ProfitLossForThePeriod", "profit_after_tax", "first_of", 0, "", ""),
    ("ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates", "pat_owners", "first_of", 0, "", "the group's own profit"),
    ("ProfitLossForThePeriod", "pat_owners", "first_of", 1, "", "standalone"),
    ("ProfitLossOfMinorityInterest", "pat_nci", "first_of", 0, "", ""),
    ("ShareOfProfitLossOfAssociates", "share_of_associates", "first_of", 0, "", ""),
    ("ExceptionalItems", "exceptional_items", "first_of", 0, "", ""),
    ("EmployeesCost", "employee_benefits", "first_of", 0, "", ""),
    ("BasicEarningsPerShareAfterExtraordinaryItems", "eps_basic", "first_of", 0, "", ""),
    ("DilutedEarningsPerShareAfterExtraordinaryItems", "eps_diluted", "first_of", 0, "", ""),
    ("BasicEarningsPerShareBeforeExtraordinaryItems", "eps_basic_continuing", "first_of", 0, "", ""),
    ("DilutedEarningsPerShareBeforeExtraordinaryItems", "eps_diluted_continuing", "first_of", 0, "", ""),
]
INSURER = [
    ("ApplicationOfFunds", "total_assets", "first_of", 0, "", "an insurer's balance sheet: application of funds = assets"),
    ("Assets", "total_assets", "first_of", 1, "", ""),
    ("SourcesOfFunds", "total_equity_and_liabilities", "first_of", 0, "", "sources of funds = equity and liabilities"),
    ("ShareCapital", "equity_share_capital", "first_of", 0, "", ""),
    ("ReservesAndSurplus", "other_equity", "first_of", 0, "", ""),
    ("ShareholdersFunds", "equity_owners", "first_of", 0, "", ""),
    ("ShareholdersFunds", "total_equity", "sum", 0, "", "with the minority interest, where there is one"),
]
LIFE = INSURER + [
    ("PaidUpEquityShareCapital", "paid_up_capital", "first_of", 0, "", ""),
    ("ProfitLossBeforeTax", "profit_before_tax", "first_of", 0, "", ""),
    ("ProfitLossAfterTaxBeforeExtraordinaryItems", "pat_continuing", "first_of", 0, "", ""),
    ("ProfitLossAfterTaxAndExtraordinaryItems", "profit_after_tax", "first_of", 0, "", ""),
    ("ProfitLossAfterTaxAndExtraordinaryItems", "pat_owners", "first_of", 0, "", ""),
    ("CurrentTaxes", "current_tax", "first_of", 0, "", ""),
    ("DefferedTaxes", "deferred_tax", "first_of", 0, "", "(the taxonomy's spelling)"),
    ("ProvisionsForTaxes", "total_tax", "first_of", 0, "", ""),
]
GENERAL = INSURER + [
    ("MinorityInterest", "total_equity", "sum", 0, "", ""),
    ("MinorityInterest", "non_controlling_interest", "first_of", 0, "", ""),
    ("PaidUpEquityCapital", "paid_up_capital", "first_of", 0, "", ""),
    ("ProfitOrLossBeforeTax", "profit_before_tax", "first_of", 0, "", ""),
    ("ProfitLossAfterTax", "profit_after_tax", "first_of", 0, "", ""),
    ("ProfitLossAfterTax", "pat_owners", "first_of", 0, "", ""),
    ("ProvisionForTax", "total_tax", "first_of", 0, "", ""),
]
# M8-13: banks and insurers have no revenue, cost of goods or finance costs in the ordinary sense, so those fields get no concept there
# (their income and costs are the type's own figures); a screen then finds them empty, not a bank's interest called revenue.
_SELLER = {"revenue", "finance_costs", "cost_of_materials", "purchases_stock_in_trade", "change_in_inventories", "excise_duty", "power_and_fuel",
           "inventories", "trade_receivables", "lease_interest"}
NO_FIELDS = {"bank": _SELLER, "life_insurer": _SELLER, "general_insurer": _SELLER}
CURATED = {"other_than_bank": GAAP, "nbfc": NBFC, "bank": BANK, "life_insurer": LIFE, "general_insurer": GENERAL}


def schema_info(xsd: bytes) -> dict[str, dict]:
    info = {}
    for el in ET.fromstring(xsd).iter(XSD + "element"):
        info[el.get("name")] = {"type": (el.get("type") or "").split(":")[-1], "abstract": el.get("abstract") == "true",
                                "balance": el.get("{http://www.xbrl.org/2003/instance}balance") or "",
                                "period": el.get("{http://www.xbrl.org/2003/instance}periodType") or ""}
    return info


def labels(xml: bytes) -> dict[str, str]:
    root = ET.fromstring(xml)
    text = {}
    for lab in root.iter(LINK + "label"):
        if lab.get(XLINK + "role", "").endswith("/role/label"):
            text[lab.get(XLINK + "label")] = " ".join((lab.text or "").split())
    return {arc.get(XLINK + "from"): text[arc.get(XLINK + "to")] for arc in root.iter(LINK + "labelArc") if arc.get(XLINK + "to") in text}


def presentation(xml: bytes) -> dict[str, dict]:
    """Concept → its best role (by statement priority), depth and order there, and every role it is in."""
    found: dict[str, dict] = {}
    for link in ET.fromstring(xml).iter(LINK + "presentationLink"):
        role = link.get(XLINK + "role", "").rsplit("/", 1)[-1]
        names = {loc.get(XLINK + "label"): loc.get(XLINK + "href", "").rsplit("#", 1)[-1].removeprefix("in-capmkt_") for loc in link.iter(LINK + "loc")}
        children: dict[str, list[tuple[float, str]]] = {}
        targets = set()
        for arc in link.iter(LINK + "presentationArc"):
            children.setdefault(arc.get(XLINK + "from"), []).append((float(arc.get("order") or 0), arc.get(XLINK + "to")))
            targets.add(arc.get(XLINK + "to"))
        n = 0

        def walk(label: str, depth: int) -> None:
            nonlocal n
            n += 1
            concept = names.get(label, label)
            entry = found.setdefault(concept, {"roles": [], "best": None})
            entry["roles"].append(role)
            rank = PRIORITY.index(statement_of(role))
            if entry["best"] is None or rank < entry["best"][0]:
                entry["best"] = (rank, role, depth, n)
            for _, child in sorted(children.get(label, [])):
                walk(child, depth + 1)

        for root_label in (l for l in names if l not in targets):
            walk(root_label, 0)
    return found


def draft(name: str, known: dict[str, list[Assignment]]) -> list[dict]:
    archive, folder, pre = FORMATS[name]
    with zipfile.ZipFile(TAXONOMY / archive) as z:
        pres = presentation(z.read(f"{folder}/{pre}"))
        info, lab = schema_info(z.read("core/in-capmkt.xsd")), labels(z.read("core/in-capmkt-lab.xml"))
    dropped = NO_FIELDS.get(name, set())
    known = {c: kept for c, v in known.items() if (kept := [a for a in v if a[0] not in dropped])}
    curated: dict[str, list[tuple]] = {}
    for entry in CURATED[name] + OLDER[name]:
        curated.setdefault(entry[0], []).append(entry)
    rows = []
    for concept, p in pres.items():
        meta = info.get(concept, {})
        if meta.get("abstract"):
            continue
        _, role, depth, order = p["best"]
        statement = statement_of(role)
        if concept in curated:
            fields = [(f, c, r, sg, note) for _, f, c, r, sg, note in curated[concept]]
        else:
            fields = [(f, c, r, sg, "") for f, c, r, sg in known.get(concept, [])]
        if not fields:
            if statement in ("pl", "bs", "cf", "ratios") and meta.get("type") not in ("stringItemType", "textBlockItemType", "dateItemType"):
                kind = "type"
            elif statement == "detail" and meta.get("type") == "monetaryItemType":
                kind = "detail"
            else:
                kind = "left_out"
            fields = [("", "", 0, "", "")]
        else:
            kind = "core"
        for field, combine, rank, sign, note in fields:
            rows.append({"concept": concept, "statement": statement, "kind": kind, "standard_field": field, "combine": combine, "rank": rank if field else "",
                         "sign": sign, "role": role, "depth": depth, "order": order, "period": meta.get("period", ""),
                         "balance": meta.get("balance", ""), "type": meta.get("type", ""), "label": lab.get(concept, ""), "note": note})
    present = {r["concept"] for r in rows}
    unnamed = dict(UNNAMED[name])
    for concept in sorted((curated.keys() | known.keys() | unnamed.keys()) - present):
        # not in the presentation of this vintage: the ordinary map's concepts, the older formats' names, a few the filings carry anyway
        if concept in curated:
            fields = [(f, c, r, sg, note) for _, f, c, r, sg, note in curated[concept]]
        elif concept in known:
            fields = [(f, c, r, sg, "") for f, c, r, sg in known[concept]]
        else:
            fields = [("", "", 0, "", "")]
        kind = "core" if fields[0][0] else unnamed.get(concept, "left_out")
        for field, combine, rank, sign, note in fields:
            rows.append({"concept": concept, "statement": "other_names", "kind": kind, "standard_field": field, "combine": combine,
                         "rank": rank if field else "", "sign": sign, "role": "not in the 2025-26 presentation", "depth": "", "order": "",
                         "period": "", "balance": "", "type": "", "label": lab.get(concept, ""), "note": note})
    return sorted(rows, key=lambda r: (PRIORITY.index(r["statement"]), r["role"], r["order"] or 0, r["standard_field"]))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", type=Path, default=ROOT / "finlib" / "xbrl_maps")
    p.add_argument("--force", action="store_true", help="overwrite a map that exists (it is edited by hand)")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    known = known_fields()
    for name in FORMATS:
        path = args.out / f"{name}.csv"
        if path.exists() and not args.force:
            print(f"{path.name}: exists, left as it is")
            continue
        rows = draft(name, known)
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, COLUMNS, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        kinds = {k: sum(1 for r in rows if r["kind"] == k) for k in ("core", "type", "detail", "left_out")}
        print(f"{path.name}: {len(rows)} concepts {kinds}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
