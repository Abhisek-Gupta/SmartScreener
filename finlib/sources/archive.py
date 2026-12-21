"""The layout of the filings archive (``archives/``): what the import reads and what any downloader must write.

This module only *names things*; it takes nothing from any exchange. The program imports what is in the archive and never
downloads. A downloader is the owner's private pipeline, or anyone's own: [docs/archive_format.md](../../docs/archive_format.md) is the
contract and [docs/building_a_downloader.md](../../docs/building_a_downloader.md) says how such a downloader can be made.

    archives/
      <Security Id>_<BSE code>/                one folder a company (renamed when the Security Id changes)
        <standalone|consolidated>_<quarter code>_<exchange's file name>.gz
      manifest.csv                             optional, written by a downloader: what it holds and what it found missing

A filing is known by ``(basis, filing_id)``: the exchange's file name without extension, compression and the inline-page suffix, so the
``.xml`` and the ``.html`` of one filing are the same filing.
"""

from __future__ import annotations

import gzip
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("finlib.archive")

STORED_RE = re.compile(r"^(standalone|consolidated)_([A-Z]{2}\d{4}-\d{4})_(.+?)(?:\.gz)?$")
INLINE_SUFFIX_RE = re.compile(r"_IF[A-Za-z]+$")      # _IFNBFC, _IFLI, _IFGI, ...: the inline page of an integrated filing
FOLDER_RE = re.compile(r"^.+_(\d{6})$")
INCOMPLETE = ".incomplete"                           # in a company's folder while a download of it has not ended without an error
NOT_COMPANIES = {"uploaded"}                         # folders of Watchlist/ that are no company's: the portal's uploads


@dataclass(frozen=True)
class ArchiveCompany:
    """What names a company's folder."""
    scrip_code: str
    security_id: str


def filing_id(name: str) -> str:
    """The exchange's name of a filing without extension, compression and the inline suffix."""
    stem = name[:-3] if name.endswith(".gz") else name
    stem = stem.rsplit(".", 1)[0]
    return INLINE_SUFFIX_RE.sub("", stem)


def folder_name(company: ArchiveCompany) -> str:
    sid = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", company.security_id.strip())
    return f"{sid}_{company.scrip_code}" if sid else company.scrip_code


def company_folder(root: Path, company: ArchiveCompany) -> Path:
    """``<Security Id>_<code>``; a folder of the same code under an older Security Id is renamed to it."""
    folder = root / folder_name(company)
    if not folder.exists() and root.is_dir():
        for old in root.glob(f"*_{company.scrip_code}"):
            if old.is_dir() and old.name != folder.name:
                old.rename(folder)
                log.info("%s: folder %s renamed to %s", company.scrip_code, old.name, folder.name)
                break
    return folder


def held(folder: Path) -> dict[tuple[str, str], Path]:
    """The filings in a company's folder, by basis and filing id (empty and half-written files are not filings)."""
    out = {}
    if folder.is_dir():
        for f in folder.iterdir():
            if f.is_file() and not f.name.endswith(".part") and f.stat().st_size > 0 and (m := STORED_RE.match(f.name)):
                out[m.group(1), filing_id(m.group(3))] = f
    return out


def store(content: bytes, dest: Path) -> None:
    """``content`` compressed into ``dest``, written whole or not at all (a reader never sees a half file)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(gzip.compress(content, mtime=0))
    os.replace(tmp, dest)
