"""Library tool: ``python -m finlib.sources FILE.xml|FILE.html …`` or ``--folder DIR --csv-dir OUT``, without the database.

Shows what the library reads from a filing, or writes the tables of a test folder. The program's import is
``python manage.py import_filings`` (decision #56): it matches companies with the database's past names and codes, applies the
rules of the Settings page and keeps every filing.

Exit code: 0 all checks pass, 1 a check failed, 2 a file is invalid or not supported.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from finlib.sources.batch import checks_of, load, run_folder
from finlib.sources.companies import ACTIONS, INPUT, CompanyTable, default_tables, read_actions
from finlib.sources.xbrl import XbrlError
from finlib.sources.xbrl_map import MappedFiling
from finlib.taxonomy import FIELDS_BY_NAME, Basis
from finlib.timeseries import merge
from finlib.validate import summary


def _as_json(path: Path, m: MappedFiling) -> dict:
    d = m.doc
    return {
        "file": path.name, "company": d.company_name, "identifiers": d.identifiers, "kind": d.kind,
        "taxonomy": d.taxonomy, "basis": d.basis.value if d.basis else None,
        "period_end": str(d.period_end), "warnings": m.warnings, "absent": [s.value for s in m.absent],
        "values": [{"statement": st.value, "field": name, "fiscal_year": fy, "value": v,
                    "source_ref": data.refs.get(name, {}).get(fy), "flags": list(data.flags.get(name, {}).get(fy, ()))}
                   for st, data in m.statements.items() for name, by_year in data.values.items()
                   for fy, v in by_year.items()],
        "checks": [{"name": c.name, "fiscal_year": c.year, "expected": c.expected, "actual": c.actual,
                    "passed": c.passed, "severity": c.severity, "detail": c.detail} for c in checks_of(m)],
    }


def _print_filing(path: Path, m: MappedFiling, unmapped: bool) -> bool:
    d = m.doc
    ids = ", ".join(f"{k} {v}" for k, v in d.identifiers.items())
    print(f"\n{path.name}\n  {d.company_name or ''} ({ids}) · {d.kind} · {d.basis.value} · year to {d.period_end}")
    for st, data in m.statements.items():
        print(f"\n  {st.value.upper():<46}" + "".join(f"{f'FY{y}':>14}" for y in data.years))
        for name, by_year in data.values.items():
            cells = "".join(f"{by_year[y]:>14,.2f}" if y in by_year else f"{'–':>14}" for y in data.years)
            print(f"  {FIELDS_BY_NAME[name].label[:45]:<46}{cells}")
    if m.absent:
        print("\n  not in the file: " + ", ".join(s.value.upper() for s in m.absent))
    for w in m.warnings:
        print(f"  note: {w}")
    checks = checks_of(m)
    count = summary(checks)
    print("  checks: " + ", ".join(f"{v} {k}" for k, v in count.items()))
    for c in checks:
        if c.passed is False:
            print(f"    {'FAILED' if c.severity == 'error' else 'differs'} FY{c.year} {c.name}: "
                  f"{c.expected:,.2f} vs {c.actual:,.2f}" + (f" ({c.detail})" if c.detail else ""))
    if unmapped:
        print("  not used:")
        for u in m.unmapped:
            print(f"    {u.value:>14,.2f}  {u.concept} @{u.context}")
    return count["failed"] == 0


def _table(args) -> CompanyTable:
    paths = args.companies or default_tables()
    if not paths:
        raise XbrlError(f"no company table: neither {INPUT}/companies.csv nor equity_nse_<day>_<month>_<year>.csv; give one with --companies")
    return CompanyTable.from_csv(*paths)


def _folder(args) -> int:
    path = args.actions or (ACTIONS if ACTIONS.exists() else None)
    report = run_folder(args.folder, args.csv_dir, _table(args), args.basis, read_actions(path) if path else None)
    print(f"imported {len(report.imported)} files, unchanged {report.skipped}, refused {len(report.refused)}, "
          f"duplicates {len(report.duplicates)}; results in {args.csv_dir}")
    for f in report.imported:
        status = "; ".join(filter(None, (
            f"not in the file: {', '.join(f.absent)}" if f.absent else "",
            f"FAILED: {' | '.join(f.failed)}" if f.failed else "")))
        print(f"  {f.company} {f.basis} FY{f.year} {f.kind}: {status or 'ok'}")
    for group in report.outdated:
        print(f"  OUTDATED {group}: its source files are gone, so its tables are no longer updated; delete them if not needed")
    for note in report.notes:
        print(f"  SHARES {note}")
    for path, reason in report.refused.items():
        print(f"  REFUSED {path}: {reason}")
    return report.exit_code


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m finlib.sources", description="Read XBRL financial statements with the library (the program imports with manage.py import_filings).")
    p.add_argument("files", nargs="*", type=Path, metavar="FILE")
    p.add_argument("--folder", type=Path, help="import every filing (.xml, inline .html) below this folder")
    p.add_argument("--csv-dir", type=Path, help="where the folder import writes its tables, one folder per company")
    p.add_argument("--json", type=Path, help="write values with their sources")
    p.add_argument("--csv", type=Path, help="write the merged time series")
    p.add_argument("--unmapped", action="store_true", help="list concepts that are not used")
    p.add_argument("--basis", type=Basis, choices=list(Basis), help="only if the file does not state it")
    p.add_argument("--companies", type=Path, action="append",
                   help=f"company table, may be repeated (default: companies.csv, else the newest equity_nse_*.csv, and company_aliases.csv in {INPUT})")
    p.add_argument("--actions", type=Path,
                   help=f"splits and bonus issues (default {ACTIONS})")
    args = p.parse_args(argv)
    if bool(args.folder) == bool(args.files) or bool(args.folder) != bool(args.csv_dir):
        p.error("give either files, or --folder together with --csv-dir")
    if args.folder and (args.json or args.csv or args.unmapped):
        p.error("--json, --csv and --unmapped are for single files")
    if args.folder and not args.folder.is_dir():
        p.error(f"{args.folder} is not a folder")

    try:
        if args.folder:
            return _folder(args)
        code, done = 0, []
        for path in args.files:
            try:
                filing = load(path, args.basis)
            except (XbrlError, OSError) as exc:
                print(f"\n{path}: {exc}", file=sys.stderr)
                code = 2
                continue
            done.append((path, filing))
            if not _print_filing(path, filing, args.unmapped):
                code = max(code, 1)
        if args.json:
            args.json.write_text(json.dumps([_as_json(p, m) for p, m in done], ensure_ascii=False, indent=1),
                                 encoding="utf-8")
        if args.csv and done:
            table = _table(args)
            companies = {table.resolve(m.doc).key for _, m in done}
            bases = {m.doc.basis for _, m in done}
            if len(companies) > 1 or len(bases) > 1:
                raise XbrlError("the files are of different companies or bases: "
                                + ", ".join(sorted(companies) + sorted(b.value for b in bases)))
            series = merge(companies.pop(), bases.pop(), [(p.name, m) for p, m in done])
            series.fin.T.to_csv(args.csv, index_label="field")
            for w in series.warnings:
                print(f"merged: {w}")
        return code
    except XbrlError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
