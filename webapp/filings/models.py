"""Filings, what was read from them, and the corrections of the copy's admin. Design: docs/database_design.md."""

from __future__ import annotations

import gzip
import hashlib
import zlib
from pathlib import Path

from django.conf import settings
from django.db import models
from django.db.models import Q

from webapp.companies.models import Company

BASES = [("consolidated", "Consolidated"), ("standalone", "Standalone")]


def filing_path(filing: Filing, name: str) -> str:
    """Named by the fingerprint of the original, not of the compressed file."""
    return f"filings/{filing.sha256[:2]}/{filing.sha256}.xml.gz"


class Filing(models.Model):
    """One uploaded XBRL file and how its import went."""
    STATUS = [("pending", "Waiting"), ("imported", "Imported"), ("unmatched", "Company not found"), ("refused", "Refused"), ("failed", "Error")]
    KINDS = [("annual_report", "Annual report"), ("results", "Year-end results")]

    company = models.ForeignKey(Company, models.PROTECT, null=True, blank=True, related_name="filings")
    file = models.FileField(upload_to=filing_path, max_length=255, blank=True,
                            help_text="The copy in the media folder, of a filing not in the archive (an upload, a file put in Watchlist/)")
    archive_name = models.CharField(max_length=255, blank=True,
                                    help_text="The file in archives/ (decision #57), relative to it; then there is no copy in the media folder")
    name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=STATUS, default="pending")
    message = models.TextField(blank=True)
    basis = models.CharField(max_length=12, choices=BASES, blank=True)
    kind = models.CharField(max_length=20, choices=KINDS, blank=True)
    period_end = models.DateField(null=True, blank=True)
    published_on = models.DateField(null=True, blank=True, help_text="When the market could know it")
    taxonomy = models.CharField(max_length=255, blank=True)
    company_type = models.CharField(max_length=20, blank=True, help_text="Template it was filed in: bank, nbfc, insurer; empty for the ordinary one")
    warnings = models.JSONField(default=list)
    identifiers = models.JSONField(default=dict)
    import_version = models.CharField(max_length=64, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    imported_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "filing"
        constraints = [models.UniqueConstraint(fields=["sha256"], name="filing_once")]
        indexes = [models.Index(fields=["company", "basis", "status"], name="filing_company")]

    def __str__(self) -> str:
        return self.name

    def archived(self) -> Path | None:
        """The filing's file in the archive; found again by its name if its company's folder was renamed since."""
        if not self.archive_name:
            return None
        root = Path(settings.ARCHIVE_DIR)
        path = root / self.archive_name
        if not path.exists():
            path = next(root.glob(f"*/{Path(self.archive_name).name}"), path)
        return path

    def original(self) -> bytes:
        """The file as it was filed: from the archive, else from the media folder. An error if the stored copy is damaged."""
        if path := self.archived():
            where = f"{path} in the archive"
            packed = path.read_bytes()                      # missing: FileNotFoundError, an OSError too
            compressed = path.name.lower().endswith(".gz")
        else:
            where = f"{self.file.name} in the media folder"
            with self.file.open("rb") as fh:
                packed = fh.read()
            compressed = True
        try:
            content = gzip.decompress(packed) if compressed else packed
        except (OSError, EOFError, zlib.error) as exc:
            raise OSError(f"{where} is damaged: {exc}") from exc
        if hashlib.sha256(content).hexdigest() != self.sha256:
            raise OSError(f"{where} is damaged: its content does not fit its name")
        return content


class Statement(models.Model):
    STATEMENTS = [("pl", "Profit and loss"), ("bs", "Balance sheet"), ("cf", "Cash flow")]

    filing = models.ForeignKey(Filing, models.CASCADE, related_name="statements")
    statement = models.CharField(max_length=2, choices=STATEMENTS)
    years = models.JSONField(help_text="Fiscal years, newest first")
    step = models.FloatField(help_text="Smallest amount reported, ₹ crore")

    class Meta:
        db_table = "statement"
        constraints = [models.UniqueConstraint(fields=["filing", "statement"], name="statement_once")]


class LineItem(models.Model):
    """One figure of one year, as filed. Never changed."""
    statement = models.ForeignKey(Statement, models.CASCADE, related_name="items")
    field = models.CharField(max_length=60)
    fiscal_year = models.SmallIntegerField()
    value = models.FloatField(help_text="₹ crore; per-share figures in ₹")
    source_ref = models.CharField(max_length=500, blank=True, help_text="XBRL concept and context")
    flags = models.JSONField(default=list)

    class Meta:
        db_table = "line_item"
        constraints = [models.UniqueConstraint(fields=["statement", "field", "fiscal_year"], name="line_item_once")]


class ValidationCheck(models.Model):
    """One accounting check of a filing."""
    filing = models.ForeignKey(Filing, models.CASCADE, related_name="checks")
    name = models.CharField(max_length=200)
    fiscal_year = models.SmallIntegerField()
    expected = models.FloatField(null=True)
    actual = models.FloatField(null=True)
    tolerance = models.FloatField()
    severity = models.CharField(max_length=10, choices=[("error", "Error"), ("warning", "Warning")])
    passed = models.BooleanField(null=True, help_text="Empty: not possible, inputs missing")
    detail = models.TextField(blank=True)

    class Meta:
        db_table = "validation_check"
        constraints = [models.UniqueConstraint(fields=["filing", "name", "fiscal_year"], name="validation_check_once")]


class Correction(models.Model):
    """A figure the admin replaced. The filed value stays in its LineItem."""
    company = models.ForeignKey(Company, models.CASCADE, related_name="corrections")
    basis = models.CharField(max_length=12, choices=BASES)
    field = models.CharField(max_length=60)
    fiscal_year = models.SmallIntegerField()
    value = models.FloatField(help_text="₹ crore; per-share figures in ₹")
    note = models.CharField(max_length=300, help_text="Where the value is from")
    created_at = models.DateTimeField(auto_now_add=True)
    removed_at = models.DateTimeField(null=True, blank=True, help_text="Filled instead of deleting the row")

    class Meta:
        db_table = "correction"
        constraints = [
            models.UniqueConstraint(fields=["company", "basis", "field", "fiscal_year"], condition=Q(removed_at__isnull=True),
                                    name="correction_one_valid"),
            models.CheckConstraint(condition=~Q(note=""), name="correction_has_note"),
        ]
