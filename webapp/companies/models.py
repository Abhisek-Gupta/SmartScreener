"""Listed companies, their old names and codes, and corporate actions. Design: docs/database_design.md."""

from __future__ import annotations

from django.db import models
from django.db.models import Q


class InputFile(models.Model):
    """A list loaded from ``input/``, with what it changed. The same file is never loaded twice."""
    KINDS = [("company_list", "Company list"), ("company_change", "Old names and symbols"), ("name_change", "Name changes"),
             ("symbol_change", "Symbol changes"), ("corporate_action", "Corporate actions"),
             ("dividend", "Dividends"), ("industry", "Industries")]
    EXCHANGES = [("nse", "NSE"), ("bse", "BSE"), ("both", "NSE and BSE"), ("manual", "Entered by hand")]

    kind = models.CharField(max_length=20, choices=KINDS)
    exchange = models.CharField(max_length=10, choices=EXCHANGES)
    name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    as_of = models.DateField(help_text="Date the list is valid for")
    rows_read = models.IntegerField(default=0)
    rows_added = models.IntegerField(default=0)
    rows_changed = models.IntegerField(default=0)
    rows_ignored = models.IntegerField(default=0, help_text="Funds, rights, companies no longer listed, repeated rows")
    problems = models.JSONField(default=list, help_text="Rows that need a look, with the reason")
    loaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "input_file"
        constraints = [models.UniqueConstraint(fields=["kind", "exchange", "sha256"], name="input_file_once")]

    def __str__(self) -> str:
        return self.name


class Industry(models.Model):
    """One name of NSE's four-level classification: 1 macro-economic sector, 2 sector, 3 industry, 4 basic industry.
    The names are those of the file (``input/industries.csv``), which BSE gave; a level's name has one parent."""
    LEVELS = [(1, "Macro-economic sector"), (2, "Sector"), (3, "Industry"), (4, "Basic industry")]

    name = models.CharField(max_length=120)
    level = models.PositiveSmallIntegerField(choices=LEVELS)
    parent = models.ForeignKey("self", models.PROTECT, null=True, blank=True, related_name="children")

    class Meta:
        db_table = "industry"
        ordering = ["level", "name"]
        constraints = [models.UniqueConstraint(fields=["level", "name", "parent"], nulls_distinct=False, name="industry_once"),
                       models.CheckConstraint(condition=Q(level=1, parent__isnull=True) | Q(level__gt=1, parent__isnull=False),
                                              name="industry_parent_level")]

    def __str__(self) -> str:
        return self.name

    def path(self) -> list["Industry"]:
        """From the macro-economic sector down to this one."""
        out, node = [], self
        while node:
            out.append(node)
            node = node.parent
        return out[::-1]


class Company(models.Model):
    """A listed company with its present codes. Never deleted: past portfolios and filings need it."""
    TYPES = [("unknown", "Not known yet"), ("non_financial", "Non-financial"), ("bank", "Bank"), ("nbfc", "NBFC"), ("insurer", "Insurer")]
    STATUS = [("active", "Listed"), ("not_listed", "No longer in the lists")]

    name = models.CharField(max_length=255, db_index=True)
    nse_symbol = models.CharField(max_length=40, null=True, blank=True)
    bse_code = models.CharField(max_length=10, null=True, blank=True, unique=True)
    bse_id = models.CharField(max_length=40, null=True, blank=True, help_text="BSE's own short name; not always the NSE symbol")
    isin = models.CharField(max_length=12, null=True, blank=True, unique=True)
    cin = models.CharField(max_length=21, null=True, blank=True, unique=True, help_text="Learned from filings")
    face_value = models.FloatField(null=True, blank=True, help_text="₹")
    nse_series = models.CharField(max_length=5, null=True, blank=True)
    bse_group = models.CharField(max_length=5, null=True, blank=True)
    nse_listed_on = models.DateField(null=True, blank=True)
    company_type = models.CharField(max_length=20, choices=TYPES, default="unknown")
    status = models.CharField(max_length=12, choices=STATUS, default="active")
    industry = models.ForeignKey(Industry, models.SET_NULL, null=True, blank=True, related_name="companies",
                                 help_text="The deepest level given; the levels above it are its parents")
    industry_source = models.CharField(max_length=5, blank=True, help_text="bse, or owner: set by hand and never replaced by a file")
    industry_as_of = models.DateField(null=True, blank=True)
    first_seen_on = models.DateField()
    last_seen_on = models.DateField()

    class Meta:
        db_table = "company"
        verbose_name_plural = "companies"
        constraints = [
            # Symbols are used again, so a company that is gone may keep one that another has now.
            models.UniqueConstraint(fields=["nse_symbol"], condition=Q(status="active"), name="company_symbol_unique"),
            models.CheckConstraint(condition=Q(nse_symbol__isnull=False) | Q(bse_code__isnull=False), name="company_has_code"),
        ]

    def __str__(self) -> str:
        """How logs, commands and job pages name it: NSE symbol, else BSE short name with the code."""
        if self.nse_symbol:
            return self.nse_symbol
        if self.bse_id and self.bse_code:
            return f"{self.bse_id} ({self.bse_code})"           # with the code: a short name can be another's NSE symbol
        return self.bse_code or self.name


class CompanyChange(models.Model):
    """One change of a name or code, so that old filings still find the company."""
    KINDS = [("name", "Name"), ("nse_symbol", "NSE symbol"), ("bse_code", "BSE code"), ("isin", "ISIN"), ("cin", "CIN"),
             ("industry", "Industry")]
    SOURCES = [("file", "File of the exchange"), ("list_update", "Seen between two lists"), ("filing", "Filing"), ("manual", "Entered by hand")]

    company = models.ForeignKey(Company, models.CASCADE, related_name="changes")
    kind = models.CharField(max_length=12, choices=KINDS)
    old_value = models.CharField(max_length=255)
    new_value = models.CharField(max_length=255, blank=True, help_text="Empty: no longer on that exchange")
    effective_on = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=12, choices=SOURCES)
    input_file = models.ForeignKey(InputFile, models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "company_change"
        constraints = [models.UniqueConstraint(fields=["company", "kind", "old_value", "new_value", "effective_on"],
                                               nulls_distinct=False, name="company_change_once")]
        indexes = [models.Index(fields=["kind", "old_value"], name="company_change_old")]

    def __str__(self) -> str:
        return f"{self.old_value} → {self.new_value or 'none'}"


class CorporateAction(models.Model):
    """A bonus, split, rights issue, buyback, demerger, merger or dividend."""
    KINDS = [(k, k.replace("_", " ").capitalize()) for k in (
        "bonus", "split", "consolidation", "rights", "buyback", "demerger", "merger", "capital_reduction", "dividend", "other")]

    company = models.ForeignKey(Company, models.CASCADE, related_name="actions")
    exchange = models.CharField(max_length=10, choices=InputFile.EXCHANGES)
    kind = models.CharField(max_length=20, choices=KINDS)
    ex_date = models.DateField()
    record_date = models.DateField(null=True, blank=True)
    purpose = models.TextField(help_text="Text of the exchange, unchanged")
    factor = models.FloatField(null=True, blank=True, help_text="Shares after ÷ before")
    amount = models.FloatField(null=True, blank=True, help_text="₹ per share")
    needs_review = models.BooleanField(default=False, help_text="Not used until the admin has looked at it")
    input_file = models.ForeignKey(InputFile, models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "corporate_action"
        constraints = [
            models.UniqueConstraint(fields=["company", "exchange", "ex_date", "purpose"], name="corporate_action_once"),
            models.CheckConstraint(condition=Q(factor__isnull=True) | Q(factor__gt=0), name="corporate_action_factor"),
        ]
        indexes = [models.Index(fields=["company", "ex_date"], name="corporate_action_date")]

    def __str__(self) -> str:
        return f"{self.company} {self.ex_date} {self.purpose}"


class Watchlist(models.Model):
    """Companies the user follows, by name; with the extra columns and the sort of its table. Not the ``Watchlist/`` folder of
    downloaded filings."""
    name = models.CharField(max_length=100, unique=True)
    companies = models.ManyToManyField(Company, through="WatchlistCompany", related_name="watchlists")
    columns = models.JSONField(default=list, blank=True, help_text="Columns shown besides the fixed ones")
    sort = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "watchlist"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class WatchlistCompany(models.Model):
    watchlist = models.ForeignKey(Watchlist, models.CASCADE)
    company = models.ForeignKey(Company, models.CASCADE)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "watchlist_company"
        constraints = [models.UniqueConstraint(fields=["watchlist", "company"], name="watchlist_company_once")]
