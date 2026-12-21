"""``python -m finlib.sources.actions``: one file of splits and bonus issues from the lists of NSE and BSE.

Reads every ``corporateaction_nse_<day>_<month>_<year>.csv`` and ``corporateaction_bse_…`` in ``input/`` and writes
``input/corporate_actions.csv``, which all calculations use. Only what changes the number of shares is taken. For the dates
(or an exchange) that no file covers, the rows of the existing ``corporate_actions.csv`` stay: the repository carries
that file, not the exchanges' ones.

* An action on both exchanges is one row. One that only one exchange reports is used too.
* If the ratio cannot be read, or the lists contradict each other, the row has ``review`` as its status and no
  factor, and is not used. Fill in the factor to decide it.
* Rows with the source ``hand`` (or none) are yours. They are kept and go before the exchanges' rows of that day.
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

from finlib.sources.companies import (ACTION_COLUMNS, ACTIONS, DIVIDEND_COLUMNS, DIVIDENDS, INPUT, Action, Dividend, file_date, newest_file,
                                      read_action_rows)
from finlib.sources.listing import COMPANIES, read_companies
from finlib.sources.xbrl import XbrlError
from finlib.rules import rule

# Days within which the same ratio twice is probably one action with two dates: the rule same_event_days (finlib/rules.py).
COLUMNS = {"nse": ("symbol", "company name", "purpose", "ex-date"), "bse": ("security code", "company name", "purpose", "ex date")}

_N = r"(\d+(?:\.\d+)?)"
_RS = r"R[se]\.?\s*"
_BONUS = re.compile(rf"bonus(?:\s+issue)?[\s-]*{_N}\s*:\s*{_N}", re.I)
_FACE = re.compile(rf"(split|consolidation)[^/\d]*?from\s*{_RS}{_N}.*?\bto\s*{_RS}{_N}", re.I)
_OTHER_PAPER = re.compile(r"ncrps|debenture|preference|warrant", re.I)      # a bonus of something else than shares
_DIVIDEND = re.compile(rf"dividend[^/|]*?\b{_RS}-?\s*{_N}", re.I)
_WORDS = {"bonus": r"bonus", "split": r"split|sub-?\s?division", "consolidation": r"consolidation", "capital_reduction": r"capital reduction|reduction of capital"}


def parse_purpose(text: str) -> list[tuple[str, float | None, str]]:
    """``(kind, shares after ÷ before, the part of the text)`` for each change of the number of shares. None: not readable."""
    if _OTHER_PAPER.search(text):
        return []
    out: list[tuple[str, float | None, str]] = []
    for m in _BONUS.finditer(text):                             # 1:2 = one new share for two held
        new, held = float(m[1]), float(m[2])
        out.append(("bonus", 1 + new / held if new and held else None, m[0]))
    for m in _FACE.finditer(text):
        old, new = float(m[2]), float(m[3])
        factor = old / new if old and new else None
        kind = m[1].lower()
        out.append((kind, factor if factor and (factor > 1) == (kind == "split") and factor != 1 else None, m[0]))
    found = {kind for kind, *_ in out}
    out += [(kind, None, text) for kind, words in _WORDS.items() if kind not in found and re.search(words, text, re.I)]
    return out


def parse_dividend(text: str) -> float | None:
    """₹ per share of every dividend in an exchange's purpose (\"Final Dividend - Rs 5 Per Share / Special Dividend - Rs 2\"), or None."""
    if _OTHER_PAPER.search(text):
        return None
    amounts = [float(m[1]) for m in _DIVIDEND.finditer(text)]
    return sum(amounts) if amounts and sum(amounts) > 0 else None


def _rows(path: Path, columns: Iterable[str]) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        lines = csv.reader(fh)
        head = [h.strip().lower() for h in next(lines, [])]
        if missing := [c for c in columns if c not in head]:
            raise XbrlError(f"{path}: no column {', '.join(missing)}")
        return [dict(zip(head, (v.strip() for v in line), strict=False)) for line in lines if any(v.strip() for v in line)]


def _day(path: Path, text: str) -> date:
    try:
        return datetime.strptime(text.replace(" ", "-"), "%d-%b-%Y").date()
    except ValueError as exc:
        raise XbrlError(f"{path}: not a date: {text!r}") from exc


def exchange_rows(folder: Path, exchange: str) -> tuple[list[tuple[date, dict[str, str]]], list[Path], list[tuple[date, date]]]:
    """All rows of an exchange, its files and the dates they cover. Within the dates that a newer file covers, only that file counts."""
    files = sorted(((day, p) for p in folder.glob(f"corporate*action_{exchange}_*.csv") if (day := file_date(p))), reverse=True)
    out: list[tuple[date, dict[str, str]]] = []
    covered: list[tuple[date, date]] = []
    for _, path in files:
        rows = [(_day(path, r[COLUMNS[exchange][3]]), r) for r in _rows(path, COLUMNS[exchange])]
        out += [(day, r) for day, r in rows if not any(a <= day <= b for a, b in covered)]
        if rows:
            days = [day for day, _ in rows]
            covered.append((min(days), max(days)))
    return out, [p for _, p in files], covered


def company_keys(folder: Path) -> dict[tuple[str, str], str]:
    """(exchange, its code) → NSE symbol, or the BSE code of a company that is only there. The ISIN joins the two.

    From the program's ``companies.csv``, and from the exchanges' newest lists if they are there (they may be newer)."""
    out: dict[tuple[str, str], str] = {}
    for r in read_companies(folder / COMPANIES.name):
        key = (r["nse_symbol"] or r["bse_code"] or "").upper()
        out |= {(x, r[c].upper()): key for x, c in (("nse", "nse_symbol"), ("bse", "bse_code")) if r[c]}
    lists = {x: newest_file(folder, f"equity_{x}") for x in COLUMNS}
    if not out and None in lists.values():
        raise XbrlError(f"no company list in {folder}: neither {COMPANIES.name} nor equity_nse_… and equity_bse_…")
    by_isin = {}
    if lists["nse"]:
        nse = _rows(lists["nse"], ("symbol", "isin number"))
        by_isin = {r["isin number"]: r["symbol"].upper() for r in nse if r["isin number"]}
        out |= {("nse", r["symbol"].upper()): r["symbol"].upper() for r in nse}
    if lists["bse"]:
        out |= {("bse", r["security code"]): by_isin.get(r["isin no"], out.get(("bse", r["security code"]), r["security code"]))
                for r in _rows(lists["bse"], ("security code", "isin no"))}
    return out


@dataclass
class _Event:
    """The same change on the same day, as one or both exchanges report it."""
    company: str
    texts: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    factors: set[float] = field(default_factory=set)
    unread: bool = False


def merge_actions(reports: Iterable[tuple[str, str, str, date, str]], by_hand: Iterable[Action] = ()) -> list[Action]:
    """One list from ``(exchange, symbol, company, ex-date, purpose)`` of both exchanges and the rows typed by hand."""
    events: dict[tuple[str, date, str], _Event] = {}
    for exchange, symbol, company, day, purpose in reports:
        for kind, factor, text in parse_purpose(purpose):
            e = events.setdefault((symbol, day, kind), _Event(company))
            if text not in e.texts[exchange]:
                e.texts[exchange].append(text)
            if factor is None:
                e.unread = True
            else:
                e.factors.add(round(factor, 10))

    dates = defaultdict(list)
    for (symbol, day, kind), e in events.items():
        for f in e.factors:
            dates[symbol, kind, f].append(day)
    out = []
    for (symbol, day, kind), e in events.items():
        twins = sorted({d for f in e.factors for d in dates[symbol, kind, f] if 0 < abs((d - day).days) <= rule("same_event_days")})
        note = ""
        if not e.factors:
            note = "no ratio in the text"
        elif len(e.factors) > 1:
            note = "the ratios differ"
        elif twins:
            note = f"the same ratio also on {', '.join(map(str, twins))}; probably one action"
        source = "+".join(x for x in COLUMNS if x in e.texts)
        text = " | ".join(f"{x.upper()}: {'; '.join(e.texts[x])}" for x in COLUMNS if x in e.texts)
        out.append(Action(symbol, day, None if note else next(iter(e.factors)), kind, source, "review" if note else "used", e.company, text, note))

    for h in by_hand:
        same = [a for a in out if (a.symbol, a.ex_date) == (h.symbol, h.ex_date) and h.kind in ("", a.kind)]
        if len(same) == 1 and not h.note and same[0].factor is not None and abs(same[0].factor / h.factor - 1) < 1e-4:
            continue                                            # the exchanges confirm it
        out = [a for a in out if a not in same]
        first = same[0] if same else h
        out.append(replace(h, source="hand", status="used", company=h.company or first.company, text=h.text or first.text))
    return sorted(out, key=lambda a: (a.symbol, a.ex_date, a.kind))


def to_csv(actions: Iterable[Action]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(ACTION_COLUMNS)
    for a in actions:
        w.writerow([a.symbol, a.ex_date, "" if a.factor is None else f"{a.factor:.11g}", a.kind, a.source, a.status, a.company, a.text, a.note])
    return out.getvalue()


def _part(text: str, exchange: str) -> str:
    """The exchange's part of the text of a row: 'NSE: Bonus 1:1 | BSE: Bonus issue 1:1' → 'Bonus 1:1'."""
    head = f"{exchange.upper()}: "
    return next((p[len(head):] for p in text.split(" | ") if p.startswith(head)), "")


def build(folder: Path = INPUT) -> list[str]:
    """Write ``corporate_actions.csv`` in ``folder`` from the exchanges' files there. Returns what to tell the user.

    An error (a missing file, one that cannot be read) leaves the old file as it was.
    """
    target = folder / ACTIONS.name
    lines = []
    before = read_action_rows(target) if target.exists() else []
    keys, reports, unlisted, found = company_keys(folder), [], Counter(), False
    for x, (code, name, purpose, _) in COLUMNS.items():
        rows, files, covered = exchange_rows(folder, x)
        # What the file made before says of the dates no file of the exchange covers now: the repository has no exchange file.
        kept = [(a, part) for a in before if x in a.source.split("+") and not any(lo <= a.ex_date <= hi for lo, hi in covered)
                and (part := _part(a.text, x))]
        found |= bool(files or kept)
        lines.append(f"{x.upper()}: {len(rows):,} rows from {', '.join(f.name for f in files) or 'no file'}"
                     + (f"; {len(kept):,} kept from {ACTIONS.name} for the dates before" if kept else ""))
        reports += [(x, a.symbol, a.company, a.ex_date, part) for a, part in kept]
        for day, r in rows:
            if key := keys.get((x, r[code].upper())):
                reports.append((x, key, r[name], day, r[purpose]))
            elif parse_purpose(r[purpose]):
                unlisted[x] += 1
    if not found:
        raise XbrlError(f"no file corporateaction_nse_<day>_<month>_<year>.csv or corporateaction_bse_… in {folder}, and no {ACTIONS.name}")
    # A review row with a factor was decided by you.
    actions = merge_actions(reports, [a for a in before if a.factor is not None and (a.source in ("", "hand") or a.status == "review")])
    text = to_csv(actions)
    changed = not target.exists() or target.read_text(encoding="utf-8") != text
    if changed:
        new = target.with_suffix(".tmp")
        new.write_text(text, encoding="utf-8")
        new.replace(target)
    used = [a for a in actions if a.factor is not None]
    lines.append(f"{target}: {'written' if changed else 'unchanged'}, {len(used):,} actions of {len({a.symbol for a in used}):,} companies")
    lines.append("  " + ", ".join(f"{n:,} {what}" for what, n in Counter(a.kind or "other" for a in used).most_common()))
    lines.append("  from " + ", ".join(f"{n:,} {what}" for what, n in Counter(a.source for a in used).most_common()))
    if unlisted:
        lines.append(f"  left out: {sum(unlisted.values())} rows of companies that are in neither list any more")
    if review := [a for a in actions if a.factor is None]:
        lines.append(f"  not used until you fill in the factor: {len(review)} (status review): "
                     + ", ".join(f"{n} {k}" for k, n in Counter(a.kind for a in review).items()))
    return lines + build_dividends(folder, keys)


def build_dividends(folder: Path = INPUT, keys: dict[tuple[str, str], str] | None = None) -> list[str]:
    """Write ``dividends.csv`` in ``folder``: ₹ per share by company and ex-date, from the exchanges' files (D12).

    One row for a dividend both exchanges list; where their amounts differ the larger is taken (the lower value), with both
    texts. ``known_until`` is the date of the older of the two exchanges' newest files: dividends after it may be missing. Without
    any exchange file the old ``dividends.csv`` is left as it is."""
    target = folder / DIVIDENDS.name
    keys = company_keys(folder) if keys is None else keys
    seen: dict[tuple[str, date], dict[str, tuple[float, str]]] = defaultdict(dict)
    newest: list[date] = []
    for x, (code, _, purpose, _) in COLUMNS.items():
        rows, files, _ = exchange_rows(folder, x)
        if dated := [d for f in files if (d := file_date(f))]:
            newest.append(max(dated))
        for day, r in rows:
            if (amount := parse_dividend(r[purpose])) and (key := keys.get((x, r[code].upper()))):
                seen[key, day][x] = (amount, r[purpose])
    if not newest:
        return [f"{target}: unchanged, no exchange file of corporate actions"]
    until = min(newest)
    out = []
    for (key, day), by in sorted(seen.items()):
        amount = max(a for a, _ in by.values())
        out.append(Dividend(key, day, amount, "+".join(x for x in COLUMNS if x in by), until,
                            " | ".join(f"{x.upper()}: {by[x][1]}" for x in COLUMNS if x in by)))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(DIVIDEND_COLUMNS)
    w.writerows((d.symbol, d.ex_date.isoformat(), f"{d.amount:g}", d.source, until.isoformat(), d.text) for d in out)
    text = buf.getvalue()
    changed = not target.exists() or target.read_text(encoding="utf-8") != text
    if changed:
        new = target.with_suffix(".tmp")
        new.write_text(text, encoding="utf-8")
        new.replace(target)
    return [f"{target}: {'written' if changed else 'unchanged'}, {len(out):,} dividends of {len({d.symbol for d in out}):,} companies, "
            f"known up to {until}"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m finlib.sources.actions", description=__doc__.split("\n", 1)[1].strip(),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folder", type=Path, default=INPUT, help="default %(default)s")
    try:
        lines = build(p.parse_args(argv).folder)
    except (XbrlError, OSError) as exc:
        print(f"nothing was written: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return 0

if __name__ == "__main__":
    sys.exit(main())
