"""Load the company lists of ``input/`` into the company tables. Rules: docs/database_design.md §3.

The exchanges' files are first merged into the program's own ``companies.csv`` and ``company_changes.csv``
(:mod:`finlib.sources.listing`); those are loaded. A company is found by its ISIN on NSE and by its code on BSE; the ISIN
joins the two exchanges. A symbol never does, because different companies use the same one. Everything happens in one
transaction, and the merged files are written only once it has worked: a file that looks wrong changes nothing.
A read-only ``input/`` (a read-only mount) is no error: the lists are loaded and the files stay as they are.
"""

from __future__ import annotations

import errno
import hashlib
from collections.abc import Callable
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from django.db import transaction
from django.db.models import CharField, F, Max, Value
from django.db.models.functions import Cast, Concat

from finlib.sources import industries as industry_file
from finlib.sources import listing
from finlib.sources.companies import ACTIONS, ALIASES, DIVIDENDS, INPUT, normal_name, read_action_rows, read_dividend_rows
from finlib.sources.listing import ListingError as ListError
from finlib.sources.listing import read_rows
from webapp.companies import industries
from webapp.companies.models import Company, CompanyChange, CorporateAction, InputFile

MAX_MISSING = listing.MAX_MISSING          # more companies gone at once: the list is probably incomplete
CODE, OWN = listing.CODE, listing.OWN
__all__ = ["ListError", "load_lists"]


@dataclass
class Source:
    """One file of this run; ``companies.csv`` is two, one for each exchange."""
    kind: str
    exchange: str
    path: Path
    rows: list[dict]
    sha256: str
    as_of: date
    known: bool
    count: Counter = field(default_factory=Counter)
    problems: list[str] = field(default_factory=list)
    record: InputFile | None = None


# --------------------------------------------------------------------------- reading

def _need(source: Source, *columns: str) -> None:
    missing = [c for c in columns if not source.rows or c not in source.rows[0]]
    if missing:
        raise ListError(f"{source.path.name}: no column {', '.join(missing)}")


def _source(kind: str, exchange: str, path: Path, rows: list[dict], sha: str, day: date) -> Source:
    known = InputFile.objects.filter(kind=kind, exchange=exchange, sha256=sha).first()
    source = Source(kind, exchange, path, rows, sha, known.as_of if known else day, bool(known), record=known)
    if kind == "company_list" and not known:
        before = InputFile.objects.filter(kind=kind, exchange=exchange).aggregate(d=Max("as_of"))["d"]
        if before and day < before:
            raise ListError(f"{path.name}: the {exchange.upper()} list is of {day}, but one of {before} is already loaded")
    return source


def _by_hand(kind: str, path: Path) -> Source:
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = read_rows(path)
    # Dividends: the day their exchange files end, which the valuation needs (dividends after it are not known).
    day = max((date.fromisoformat(r["known_until"]) for r in rows if r.get("known_until")), default=date.today()) if kind == "dividend" else date.today()
    return _source(kind, "manual", path, rows, sha, day)


# --------------------------------------------------------------------------- matching

class Loader:
    def __init__(self, sources: list[Source]):
        self.sources = sources
        self.companies: list[Company] = list(Company.objects.order_by("pk"))
        self.changed: dict[int, Company] = {}
        self.found: list[tuple[Company, str, str, str, Source]] = []    # changes seen between two lists
        self.gone: list[tuple[Company, Source]] = []
        self.matched: dict[str, set[int]] = {}                          # exchange → id() of the companies in its new list
        self.renames = sorted((date.fromisoformat(r["effective_on"]), r["old"], r["new"])
                              for s in sources if s.kind == "company_change" for r in s.rows if r["kind"] == "nse_symbol")

    def symbol_now(self, symbol: str, since: date) -> str:
        """The present symbol of the company that had ``symbol`` just after ``since``."""
        for day, old, new in self.renames:
            if day > since and old == symbol:
                symbol, since = new, day
        return symbol

    def set(self, c: Company, source: Source, **values) -> bool:
        """True if anything but the date of the list is new."""
        changed = False
        for name, value in values.items():
            old = getattr(c, name)
            if old == value:
                continue
            if c.pk and old and (name in ("nse_symbol", "bse_code", "isin") or name == "name" and normal_name(old) != normal_name(value)):
                self.found.append((c, name, old, value or "", source))
            setattr(c, name, value)
            changed |= name != "last_seen_on"
        if changed and c.pk:
            self.changed[id(c)] = c
        return changed

    def add(self, source: Source, row: dict) -> Company:
        c = Company(first_seen_on=source.as_of, last_seen_on=source.as_of, **row)
        self.companies.append(c)
        source.count["added"] += 1
        return c

    def apply(self, source: Source) -> None:
        rows, nse, code = source.rows, source.exchange == "nse", CODE[source.exchange]
        before = [c for c in self.companies if c.pk and c.status == "active" and getattr(c, code)]
        by_isin = {c.isin: c for c in self.companies if c.isin}
        by_code = {}
        for c in self.companies:
            if c.pk and getattr(c, code) and (c.status == "active" or not nse):     # BSE codes are not used again, symbols are
                by_code[self.symbol_now(c.nse_symbol, c.last_seen_on - timedelta(days=30)) if nse else c.bse_code] = c
        codes = {r[code] for r in rows}
        used: set[int] = set()
        pairs: list[tuple[dict, Company | None]] = []

        def take(row: dict, c: Company | None) -> bool:
            if c is None or id(c) in used:
                return False
            used.add(id(c))
            pairs.append((row, c))
            return True

        def same_isin(row: dict) -> Company | None:
            c = by_isin.get(row["isin"])
            if c and not nse and c.bse_code and c.bse_code != row["bse_code"] and c.bse_code in codes:
                source.problems.append(f"{row['bse_code']} {row['bse_id']}: its ISIN belongs to {c.bse_code}; not loaded")
            return c

        def same_code(row: dict) -> Company | None:
            c = by_code.get(row[code])
            # A split keeps the issuer's part of the ISIN. Another issuer with the same symbol is another company.
            if c and nse and c.isin and row["isin"] and c.isin[:7] != row["isin"][:7]:
                if c.isin not in {r["isin"] for r in rows}:
                    source.problems.append(f"{row[code]}: the ISIN was {c.isin}, now {row['isin']} of another issuer; taken for a new company")
                return None
            return c

        first, second = (same_isin, same_code) if nse else (same_code, same_isin)
        left = [r for r in rows if not take(r, first(r))]
        for r in left:
            if not take(r, c := second(r)):
                if c is None or nse:
                    pairs.append((r, None))
                else:
                    source.count["ignored"] += 1

        gone = [c for c in before if id(c) not in used]
        if len(gone) > MAX_MISSING * len(before):
            raise ListError(f"{source.path.name}: {len(gone)} of {len(before)} companies are missing; the file is probably incomplete")

        for row, c in pairs:
            if c is None:
                used.add(id(self.add(source, row)))
                continue
            if not nse and c.nse_symbol and c.status == "active":
                # NSE describes a company that is on both exchanges.
                for name in ("isin", "face_value"):
                    if row[name] and getattr(c, name) and row[name] != getattr(c, name):
                        source.problems.append(f"{row['bse_code']} {row['bse_id']}: {name} {row[name]}, on NSE {getattr(c, name)}")
                row = {k: v for k, v in row.items() if k in OWN["bse"]}
            elif not row["isin"]:
                row = {k: v for k, v in row.items() if k != "isin"}
            owner = by_isin.get(row.get("isin"))
            if owner is not None and owner is not c:
                source.problems.append(f"{row[code]}: the ISIN {row['isin']} is already that of {owner}; kept {c.isin}")
                row = {k: v for k, v in row.items() if k != "isin"}
            if c.status == "not_listed":                                # back again: codes of the other exchange are old
                other = "bse" if nse else "nse"
                if id(c) not in self.matched.get(other, set()):
                    self.set(c, source, **dict.fromkeys(OWN[other]))
                self.set(c, source, status="active")
            if self.set(c, source, last_seen_on=max(c.last_seen_on, source.as_of), **row) and c.pk:
                source.count["changed"] += 1
        self.matched[source.exchange] = used
        self.gone += [(c, source) for c in gone]

    def drop_gone(self) -> None:
        """A company that left one exchange stays with the other. One that left both keeps its last codes."""
        lost = Counter(id(c) for c, _ in self.gone)
        for c, source in self.gone:
            if lost[id(c)] < bool(c.nse_symbol) + bool(c.bse_code):
                self.set(c, source, **dict.fromkeys(OWN[source.exchange]))
            elif c.status == "active":
                self.set(c, source, status="not_listed")
                source.count["no longer listed"] += 1

    def save(self) -> None:
        old = [c for c in self.companies if c.pk]
        changed = list(self.changed.values())
        # Free all codes first: two companies may have exchanged a symbol.
        Company.objects.filter(pk__in=[c.pk for c in changed]).update(
            isin=None, nse_symbol=Concat(Value("~"), Cast(F("pk"), CharField())), bse_code=None)
        fields = [f.name for f in Company._meta.concrete_fields if not f.primary_key]
        Company.objects.bulk_update(changed, fields, batch_size=500)
        seen: dict[date, list[int]] = {}
        for c in old:
            if id(c) not in self.changed:
                seen.setdefault(c.last_seen_on, []).append(c.pk)
        for day, keys in seen.items():
            Company.objects.filter(pk__in=keys).exclude(last_seen_on=day).update(last_seen_on=day)
        Company.objects.bulk_create([c for c in self.companies if not c.pk], batch_size=1000)

    # ----------------------------------------------------------------------- old names and codes

    def history(self) -> None:
        known = set(CompanyChange.objects.values_list("kind", "old_value", "new_value", "effective_on"))
        present = {c.nse_symbol: c for s in ("not_listed", "active") for c in self.companies if c.status == s and c.nse_symbol}
        codes = {c.bse_code: c for c in self.companies if c.bse_code}
        new: list[CompanyChange] = []
        done = set()
        for s in self.sources:
            if s.kind != "company_change":
                continue
            for r in s.rows:
                day = date.fromisoformat(r["effective_on"])
                if r["kind"] == "nse_symbol":
                    c = present.get(self.symbol_now(r["new"], day))
                elif r["exchange"] == "nse":
                    c = present.get(self.symbol_now(r["code"], day))
                else:
                    c = codes.get(r["code"])
                key = (r["kind"], r["old"], r["new"], day)
                # A change already stored belongs to the company that had the symbol at that time.
                if c is None or r["old"] == r["new"] or key in known or (id(c), *key) in done:
                    s.count["ignored"] += 1
                    continue
                done.add((id(c), *key))
                new.append(CompanyChange(company=c, kind=r["kind"], old_value=r["old"], new_value=r["new"], effective_on=day,
                                         source="file", input_file=s.record))
                s.count["added"] += 1
        told = {(n.company_id, n.kind, normal_name(n.new_value)) for n in new}
        told |= {(k, kind, normal_name(v)) for k, kind, v in CompanyChange.objects.filter(
            company__in=[c.pk for c, *_ in self.found]).values_list("company_id", "kind", "new_value")}
        new += [CompanyChange(company=c, kind=kind, old_value=old, new_value=value, source="list_update", input_file=s.record)
                for c, kind, old, value, s in self.found if (c.pk, kind, normal_name(value)) not in told]
        CompanyChange.objects.bulk_create(new, batch_size=1000, ignore_conflicts=True)

    def by_hand(self, aliases: Source | None, actions: Source | None, dividends: Source | None = None) -> None:
        """``company_aliases.csv`` adds old symbols; ``corporate_actions.csv`` (made by ``finlib.sources.actions``) replaces what it stated before."""
        if aliases and not aliases.known:
            _need(aliases, "symbol", "isin")
            by_isin = {c.isin: c for c in self.companies if c.isin}
            for r in aliases.rows:
                c = by_isin.get(r["isin"])
                if c is None:
                    aliases.problems.append(f"{r['symbol']}: no company has the ISIN {r['isin']}")
                elif c.nse_symbol == r["symbol"] or c.changes.filter(kind="nse_symbol", old_value=r["symbol"]).exists():
                    aliases.count["ignored"] += 1                       # the exchange's file has it, with a date
                else:
                    CompanyChange.objects.create(company=c, kind="nse_symbol", old_value=r["symbol"], new_value=c.nse_symbol or "",
                                                 source="manual", input_file=aliases.record)
                    aliases.count["added"] += 1
        if actions and not _in_use(actions):
            CorporateAction.objects.filter(input_file__isnull=False).exclude(kind="dividend").delete()
            present = {code: c for c in self.companies if c.status == "active" for code in (c.bse_code, c.nse_symbol) if code}
            kinds, new = {k for k, _ in CorporateAction.KINDS}, []
            for a in read_action_rows(actions.path):
                if a.symbol not in present:
                    actions.problems.append(f"{a.symbol}: no listed company has this symbol or BSE code")
                    continue
                exchange = a.source.split("+")[0]                       # NSE first if both report it
                new.append(CorporateAction(
                    company=present[a.symbol], exchange=exchange if exchange in CODE else "manual", kind=a.kind if a.kind in kinds else "other",
                    ex_date=a.ex_date, factor=a.factor, needs_review=a.factor is None, input_file=actions.record,
                    purpose=a.text or f"{a.factor:g} shares for each one before (entered by hand)"))
            CorporateAction.objects.bulk_create(new, batch_size=1000)
            actions.count["added"] += len(new)
            actions.count["to review"] = sum(a.needs_review for a in new)
        if dividends and not _in_use(dividends):
            # D12: ``dividends.csv`` (made by ``finlib.sources.actions``) replaces the dividends loaded before.
            CorporateAction.objects.filter(kind="dividend", input_file__isnull=False).delete()
            present = {code: c for c in self.companies if c.status == "active" for code in (c.bse_code, c.nse_symbol) if code}
            new = []
            for d in read_dividend_rows(dividends.path):
                if d.symbol not in present:
                    dividends.count["ignored"] += 1
                    continue
                exchange = d.source.split("+")[0]
                new.append(CorporateAction(company=present[d.symbol], exchange=exchange if exchange in CODE else "manual", kind="dividend",
                                           ex_date=d.ex_date, amount=d.amount, input_file=dividends.record,
                                           purpose=d.text or f"dividend of ₹{d.amount:g} a share"))
            CorporateAction.objects.bulk_create(new, batch_size=1000, ignore_conflicts=True)
            dividends.count["added"] += len(new)


def _in_use(source: Source) -> bool:
    """The actions in the database are those of this file. An earlier state of the file can come back."""
    return source.known and CorporateAction.objects.filter(input_file=source.record).exists()


@transaction.atomic
def load_lists(folder: Path = INPUT, as_of: date | None = None, note: Callable[[str], None] | None = None) -> list[Source]:
    """Merge the newest exchange files into the program's lists, load those, then write them. Returns the files loaded;
    ``known`` ones were loaded before. ``note`` gets what the merge did."""
    merged = listing.merge(folder, as_of)
    for line in merged.summary():
        if note:
            note(line)
    text, changes = merged.companies_csv(), merged.changes_csv()
    sha, changes_sha = hashlib.sha256(text.encode()).hexdigest(), hashlib.sha256(changes.encode()).hexdigest()
    sources = [_source("company_list", x, folder / listing.COMPANIES.name, merged.side(x), sha, merged.as_of[x])
               for x in listing.EXCHANGES if merged.as_of[x]]
    sources.append(_source("company_change", "both", folder / listing.CHANGES.name, merged.changes, changes_sha,
                           max(d for d in merged.as_of.values() if d)))
    for s in sources:
        if s.kind == "company_list" and not s.known:
            s.problems = list(merged.problems[s.exchange])
            s.count = Counter({k: n for k, n in merged.count[s.exchange].items() if k in ("read", "ignored")})
    hand = [_by_hand(kind, folder / p.name) if (folder / p.name).exists() else None
            for kind, p in (("symbol_change", ALIASES), ("corporate_action", ACTIONS), ("dividend", DIVIDENDS))]
    every = sources + [s for s in hand if s]
    for s in every:
        s.known = s.known and (s.kind not in ("corporate_action", "dividend") or not s.rows or _in_use(s))
    if not all(s.known for s in every):
        _load(sources, hand, every)
    try:
        lines = merged.write()
    except OSError as exc:
        if exc.errno != errno.EROFS:                # no permission, a full disk: still an error, and nothing is loaded
            raise
        lines = [f"{folder} is read-only: the merged lists are loaded, but {listing.COMPANIES.name} and "
                 f"{listing.CHANGES.name} there are not written"]
    for line in lines:
        if note:
            note(line)
    if (folder / industry_file.INDUSTRIES.name).exists():
        try:
            line = industries.summary(industries.load(folder / industry_file.INDUSTRIES.name))
        except industry_file.IndustryFileError as exc:
            line = f"{industry_file.INDUSTRIES.name} not loaded: {exc}"
        if note:
            note(line)
    return every


def _load(sources: list[Source], hand: list[Source | None], every: list[Source]) -> None:
    for s in every:
        if not s.known and not s.record:
            s.record = InputFile.objects.create(kind=s.kind, exchange=s.exchange, name=s.path.name, sha256=s.sha256, as_of=s.as_of)
    loader = Loader(sources)
    for s in sources:                                                   # NSE first
        if s.kind == "company_list" and not s.known:
            loader.apply(s)
    loader.drop_gone()
    loader.save()
    loader.history()
    loader.by_hand(*hand)
    for s in every:
        if not s.known:
            InputFile.objects.filter(pk=s.record.pk).update(
                rows_read=s.count["read"] or len(s.rows), rows_added=s.count["added"], rows_changed=s.count["changed"], rows_ignored=s.count["ignored"], problems=s.problems)
