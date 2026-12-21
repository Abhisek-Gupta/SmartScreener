"""How well the format maps (finlib/xbrl_maps/) match the filings of the archive: read-only, no database.

    python scripts/concept_report.py [--family IFOtherthan] [--sample 150] [--unknown 25]

For the archive's files of a name family (the part of BSE's file name after the quarter code) it reads the facts, tells the format of each by
:func:`concept_map.detect`, and reports: files read and failed, the formats detected, and for the expected format how often the core fields are
found and which concepts of the filings the map does not know (extensions, or the older formats' names: the work of M8-4).
"""

from __future__ import annotations

import argparse
import gzip
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finlib.sources import concept_map as cm  # noqa: E402
from finlib.sources import xbrl  # noqa: E402

ARCHIVE = Path(__file__).resolve().parent.parent / "archives"
# name family → the format it is expected to be
FAMILIES = {"IFOtherthan": "other_than_bank", "Integrated_Finance_NBFC": "nbfc", "IFBanking": "bank", "Banking": "bank", "NBFC": "nbfc",
            "NonBanking": "other_than_bank", "GI": "general_insurer", "LI": "life_insurer"}
CORE = ("total_income", "profit_before_tax", "profit_after_tax", "pat_owners", "total_equity", "equity_share_capital", "total_assets",
        "total_equity_and_liabilities", "cfo", "eps_basic")
NAME = re.compile(r"^(?:standalone|consolidated)_[A-Z]{2}\d{4}-\d{4}_(.+)\.(?:xml|html)\.gz$")


def family(name: str) -> str | None:
    m = NAME.match(name)
    if not m:
        return None
    rest = m.group(1)
    for fam in sorted(FAMILIES, key=len, reverse=True):
        if re.search(rf"(^|_){fam}(_|$)", rest):
            return fam
    return None


def identities(f: dict) -> dict[str, bool]:
    """Checks of the matched fields against each other (within 1 % of the larger, or ₹ 1 lakh): a wrong map breaks them."""
    def near(a, b) -> bool:
        return abs(a - b) <= max(1e5, 0.01 * max(abs(a), abs(b)))
    f = {k: float(v) for k, v in f.items()}
    out = {}
    if "total_assets" in f and "total_equity_and_liabilities" in f:
        out["assets = equity and liabilities"] = near(f["total_assets"], f["total_equity_and_liabilities"])
    if "profit_before_tax" in f and "profit_after_tax" in f and "total_tax" in f:
        out["PBT - tax = profit"] = near(f["profit_before_tax"] - f["total_tax"] + f.get("share_of_associates", 0) + f.get("profit_discontinued", 0),
                                         f["profit_after_tax"]) or near(f["profit_before_tax"] - f["total_tax"], f["profit_after_tax"])
    if "total_equity" in f and "total_assets" in f:
        out["0 < equity < assets"] = 0 < f["total_equity"] < f["total_assets"]
    if "equity_share_capital" in f and "total_equity" in f:
        out["share capital <= equity"] = f["equity_share_capital"] <= f["total_equity"] + 1e5
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--family", choices=sorted(FAMILIES))
    p.add_argument("--sample", type=int, default=150)
    p.add_argument("--unknown", type=int, default=20, help="how many unknown concepts to list")
    args = p.parse_args()
    by_family: dict[str, list[Path]] = {}
    for f in ARCHIVE.glob("*/*.gz"):
        if (fam := family(f.name)) and (not args.family or fam == args.family):
            by_family.setdefault(fam, []).append(f)
    random.seed(1)
    for fam, files in sorted(by_family.items()):
        expected = FAMILIES[fam]
        sample = random.sample(files, min(args.sample, len(files)))
        detected, failed, found, unknown, nonzero = Counter(), Counter(), Counter(), Counter(), 0
        checks: Counter = Counter()
        bases: Counter = Counter()
        for f in sample:
            try:
                facts = xbrl.read_facts(gzip.decompress(f.read_bytes()))[0]
            except Exception as exc:  # noqa: BLE001
                failed[type(exc).__name__ + ": " + str(exc)[:50]] += 1
                continue
            fmt, _ = cm.detect(facts)
            detected[fmt or "none"] += 1
            m = cm.match(facts, expected)
            nonzero += 1
            found.update(k for k, v in m.fields.items() if k in CORE)
            basis = "consolidated" if f.name.startswith("consolidated") else "standalone"
            bases[basis] += 1
            if "pat_owners" in m.fields:
                found[basis + ":pat_owners"] += 1
            for name, ok in identities(m.fields).items():
                checks[name, ok] += 1
            unknown.update(m.unknown)
        n = nonzero or 1
        print(f"\n== {fam} (expected {expected}): {len(files)} files, {len(sample)} sampled, {nonzero} read")
        print("   detected:", dict(detected), "| failed:", dict(failed) or "none")
        print("   core fields found:", ", ".join(f"{k} {found[k] * 100 // n}%" for k in CORE))
        print("   pat_owners found, by basis:", {b: f"{found[b + ':pat_owners']}/{n_}" for b, n_ in bases.items()})
        print("   identities (holds / checked):", {name: f"{checks[name, True]}/{checks[name, True] + checks[name, False]}"
                                                  for name in sorted({k[0] for k in checks})})
        print(f"   concepts the map does not know ({len(unknown)}): " + ", ".join(f"{c}×{k}" for c, k in unknown.most_common(args.unknown)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
