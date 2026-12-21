"""``input/industries.csv``: the industry of each company, in NSE's four levels (Milestone 8, phase 1; docs/inputs.md §3.3).

One row a company, sorted by BSE code. The file is what the database loads; the program never downloads it (the owner's private
pipeline does), and a user uploads one. An upload is **merged** into the file in use, not put in its place:

- a row with ``source`` *owner* (set by hand) is never replaced by a row of another source;
- a row without levels never wipes a row that has them;
- of two rows of the same source, the one with the later ``as_of`` stays (the upload's, if they are equal).
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path

from finlib.sources.companies import INPUT

INDUSTRIES = INPUT / "industries.csv"
LEVELS = ("macro_sector", "sector", "industry", "basic_industry")
COLUMNS = ("bse_code", "isin", "bse_id", *LEVELS, "source", "as_of")
SOURCES = ("bse", "owner")
SEPARATOR = " > "


class IndustryFileError(ValueError):
    """The file cannot be used; the message says why."""


def key(row: dict[str, str]) -> str:
    return row.get("bse_code") or row.get("isin") or ""


def has_levels(row: dict[str, str] | None) -> bool:
    return bool(row) and any(row[level] for level in LEVELS)


def path_of(row: dict[str, str]) -> str:
    """``Industrials > Capital Goods > …``: the levels given, from the top."""
    return SEPARATOR.join(row[level] for level in LEVELS if row[level])


def parse(text: str) -> dict[str, dict[str, str]]:
    """The rows of a file's text by key; an error for a file that cannot be industries."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    names = {(c or "").strip().lower() for c in reader.fieldnames or []}
    if missing := [c for c in ("bse_code", "isin", *LEVELS) if c not in names]:
        raise IndustryFileError(f"the columns {', '.join(missing)} are missing")
    rows: dict[str, dict[str, str]] = {}
    for n, raw in enumerate(reader, 2):
        row = {c: (raw.get(c) or "").strip() for c in COLUMNS}
        row["source"] = row["source"].lower() or "bse"
        if not key(row):
            raise IndustryFileError(f"line {n}: neither a BSE code nor an ISIN")
        if row["source"] not in SOURCES:
            raise IndustryFileError(f"line {n}: source '{row['source']}' is neither bse nor owner")
        given = [bool(row[level]) for level in LEVELS]
        if given != sorted(given, reverse=True):
            raise IndustryFileError(f"line {n}: a level is given below one that is empty")
        rows[key(row)] = row
    check_tree(rows.values())
    return rows


def check_tree(rows) -> None:
    """Each name of a level has one parent: the levels form a tree, as NSE's classification does."""
    parents: dict[tuple[int, str], tuple[str, ...]] = {}
    for row in rows:
        for i in range(1, len(LEVELS)):
            if row[LEVELS[i]]:
                above = tuple(row[x] for x in LEVELS[:i])
                if parents.setdefault((i, row[LEVELS[i]]), above) != above:
                    raise IndustryFileError(f"'{row[LEVELS[i]]}' ({LEVELS[i]}) is under two different parents: "
                                            f"{SEPARATOR.join(parents[i, row[LEVELS[i]]])} and {SEPARATOR.join(above)}")


def read(path: Path) -> dict[str, dict[str, str]]:
    return parse(path.read_text(encoding="utf-8")) if path.exists() else {}


def write(path: Path, rows: dict[str, dict[str, str]]) -> None:
    """The whole file, sorted by BSE code (companies without one last, by ISIN); written whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    order = sorted(rows.values(), key=lambda r: (not r["bse_code"], int(r["bse_code"]) if r["bse_code"].isdigit() else 0, key(r)))
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows({c: r.get(c, "") for c in COLUMNS} for r in order)
    os.replace(tmp, path)


def merge(existing: dict[str, dict[str, str]], new: dict[str, dict[str, str]]) -> tuple[dict[str, dict[str, str]], dict[str, int]]:
    """``new`` into ``existing`` by the rules above. Returns the rows and how many were added, changed, kept (not replaced)."""
    out, count = dict(existing), {"added": 0, "changed": 0, "kept": 0}
    for k, row in new.items():
        old = out.get(k)
        if old is None:
            out[k] = row
            count["added"] += 1
        elif old == row:
            continue
        elif ((old["source"] == "owner" and row["source"] != "owner") or (has_levels(old) and not has_levels(row))
              or (old["source"] == row["source"] and row["as_of"] < old["as_of"])):
            count["kept"] += 1
        else:
            out[k] = row
            count["changed"] += 1
    check_tree(out.values())
    return out, count
