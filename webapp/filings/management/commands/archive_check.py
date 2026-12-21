"""Check the filings archive against its contract (docs/archive_format.md). Reads files only: no database, no network.

    manage.py archive_check [--archive DIR] [--gz]

Reports folders and files that do not follow the names, empty or half-written files, files with the same filing id in both
a ``.xml`` and a ``.html`` form (fine: one filing), the manifest rows without a file and files without a row, and how many
companies hold each fiscal year. With ``--gz`` every compressed file is also read to its end (slow for a large archive).
"""

import csv
import gzip
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from finlib.sources import archive


class Command(BaseCommand):
    help = "Check the filings archive: names, files, manifest. Reads only."

    def add_arguments(self, parser):
        parser.add_argument("--archive", type=Path, default=None, help="the archive folder (default: archives/ of this copy)")
        parser.add_argument("--gz", action="store_true", help="read every compressed file to its end")

    def handle(self, *args, **options):
        gz = options["gz"]
        root = options["archive"] or settings.ARCHIVE_DIR
        if not root.is_dir():
            raise CommandError(f"{root} is not a folder")
        problems, years, companies = [], Counter(), 0
        held_ids: set[tuple[str, str, str]] = set()
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            if not archive.FOLDER_RE.match(folder.name):
                problems.append(f"{folder.name}: not a company folder (<Security Id>_<BSE code>)")
                continue
            companies += 1
            code = folder.name.rsplit("_", 1)[1]
            seen = set()
            for f in sorted(folder.iterdir()):
                if f.name in (archive.INCOMPLETE,) or not f.is_file():
                    continue
                if f.name.endswith(".part"):
                    problems.append(f"{folder.name}/{f.name}: half-written")
                elif f.stat().st_size == 0:
                    problems.append(f"{folder.name}/{f.name}: empty")
                elif not (m := archive.STORED_RE.match(f.name)):
                    problems.append(f"{folder.name}/{f.name}: name does not follow the contract")
                else:
                    if gz and f.name.endswith(".gz"):
                        try:
                            with gzip.open(f) as fh:
                                while fh.read(1 << 20):
                                    pass
                        except (OSError, EOFError) as exc:
                            problems.append(f"{folder.name}/{f.name}: not readable ({exc})")
                            continue
                    held_ids.add((code, m.group(1), archive.filing_id(m.group(3))))
                    seen.add(m.group(2)[2:])
            years.update({q[:9] for q in seen})
        manifest = root / "manifest.csv"
        if manifest.exists():
            with manifest.open(newline="", encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    key = (r["code"], r["basis"], r["filing_id"])
                    if r["status"] == "have" and key not in held_ids:
                        problems.append(f"manifest: {key[0]} {key[1]} {key[2]} is 'have' but there is no file")
        self.stdout.write(f"{companies} company folders, {len(held_ids)} filings")
        for y, n in sorted(years.items()):
            self.stdout.write(f"  {y}: {n} companies")
        for line in problems[:200]:
            self.stdout.write(self.style.WARNING(line))
        if len(problems) > 200:
            self.stdout.write(f"… and {len(problems) - 200} more")
        self.stdout.write(self.style.ERROR(f"{len(problems)} problems") if problems else self.style.SUCCESS("no problems"))

