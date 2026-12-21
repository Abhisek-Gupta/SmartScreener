"""Stored results and the admin's jobs. Design: docs/database_design.md.

finlib calculates, these tables keep the result. A copy has one user, its admin (#47), so no row belongs to a user.
"""

from __future__ import annotations

from django.db import models
from django.db.models import Q

from webapp.companies.models import Company
from webapp.filings.models import BASES, Filing


class BatchRun(models.Model):
    """One job over many companies or files, started from the portal, the command line or the schedule."""
    KINDS = [("load_lists", "Load lists"), ("load_actions", "Corporate actions"), ("fetch", "Download filings"), ("industries", "Industries"), ("import", "Import filings"),
             ("calculate", "Calculate ratios"), ("value", "Value companies"), ("prices", "Fetch prices"), ("update", "Update"), ("backup", "Backup"), ("restore", "Restore")]
    FROM = [("command", "Command line"), ("portal", "Portal"), ("schedule", "Schedule")]
    STATUS = [("queued", "Waiting"), ("running", "Running"), ("finished", "Finished"), ("stopped", "Stopped")]

    kind = models.CharField(max_length=12, choices=KINDS)
    scope = models.JSONField(default=dict, help_text="Which companies or filings")
    force = models.BooleanField(default=False, help_text="Also what has not changed")
    status = models.CharField(max_length=10, choices=STATUS, default="queued")
    total = models.IntegerField(default=0)
    done = models.IntegerField(default=0)
    skipped = models.IntegerField(default=0)
    failed = models.IntegerField(default=0)
    started_from = models.CharField(max_length=10, choices=FROM, default="command")
    parent = models.ForeignKey("self", models.CASCADE, null=True, blank=True, related_name="steps", help_text="The update job this is a step of")
    message = models.TextField(blank=True, help_text="Why it stopped, or the summary")
    log = models.TextField(blank=True, help_text="What the job printed")
    cancel = models.BooleanField(default=False, help_text="Asked to stop: a waiting job does not start, a running one stops after the current item")
    queued_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "batch_run"

    def save(self, *args, **kwargs):
        """``cancel`` is only ever set by a query (:func:`webapp.analysis.jobs.cancel`), so that a running job cannot undo it by saving."""
        if self.pk and not self._state.adding and "update_fields" not in kwargs:
            kwargs["update_fields"] = [f.name for f in self._meta.concrete_fields if not f.primary_key and f.name != "cancel"]
        super().save(*args, **kwargs)


class BatchItem(models.Model):
    """What the job did with one company or filing."""
    STATUS = [("waiting", "Waiting"), ("done", "Done"), ("skipped", "Unchanged"), ("failed", "Failed")]

    batch_run = models.ForeignKey(BatchRun, models.CASCADE, related_name="items")
    company = models.ForeignKey(Company, models.CASCADE, null=True, blank=True, related_name="+")
    filing = models.ForeignKey(Filing, models.CASCADE, null=True, blank=True, related_name="+")
    status = models.CharField(max_length=10, choices=STATUS, default="waiting")
    message = models.TextField(blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "batch_item"
        indexes = [models.Index(fields=["batch_run", "status"], name="batch_item_status")]


class Calculation(models.Model):
    """The stored result for one company. Made again only if its inputs changed."""
    company = models.ForeignKey(Company, models.CASCADE, related_name="calculations")
    basis = models.CharField(max_length=12, choices=BASES)
    is_main = models.BooleanField(default=False, help_text="The basis to show and screen")
    input_hash = models.CharField(max_length=64, help_text="Fingerprint of everything that went in")
    rules_version = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=[("ok", "Calculated"), ("failed", "Failed")])
    message = models.TextField(blank=True)
    is_outdated = models.BooleanField(default=False, db_index=True)
    failed_checks = models.IntegerField(default=0, help_text="Accounting checks not passed in the filings used")
    first_year = models.SmallIntegerField(null=True)
    last_year = models.SmallIntegerField(null=True)
    warnings = models.JSONField(default=list)
    batch_run = models.ForeignKey(BatchRun, models.SET_NULL, null=True, blank=True, related_name="+")
    calculated_at = models.DateTimeField()

    class Meta:
        db_table = "calculation"
        constraints = [
            models.UniqueConstraint(fields=["company", "basis"], name="calculation_once"),
            models.UniqueConstraint(fields=["company"], condition=Q(is_main=True), name="calculation_one_main"),
        ]


class AnnualResult(models.Model):
    """Merged figures and ratios of one company and year. The ratios are the columns of ``finlib.sources.batch.ratio_table``."""
    calculation = models.ForeignKey(Calculation, models.CASCADE, related_name="years")
    fiscal_year = models.SmallIntegerField(db_index=True)
    year_end = models.DateField(null=True)
    is_latest = models.BooleanField(default=False)
    figures = models.JSONField(default=dict, help_text="Merged statements: field → value, filing, flags")
    # Main totals, ₹ crore
    net_revenue = models.FloatField(null=True)
    ebitda = models.FloatField(null=True)
    ebit = models.FloatField(null=True)
    pat = models.FloatField(null=True)
    equity = models.FloatField(null=True)
    total_debt = models.FloatField(null=True)
    cash_like = models.FloatField(null=True)
    cfo = models.FloatField(null=True)
    capex = models.FloatField(null=True)
    # Growth
    revenue_growth = models.FloatField(null=True)
    ebitda_growth = models.FloatField(null=True)
    pat_growth = models.FloatField(null=True)
    eps_growth = models.FloatField(null=True)
    # Margins
    gross_margin = models.FloatField(null=True)
    ebitda_margin = models.FloatField(null=True)
    ebit_margin = models.FloatField(null=True)
    pat_margin = models.FloatField(null=True)
    # Returns
    roe = models.FloatField(null=True)
    roce = models.FloatField(null=True)
    operating_roce = models.FloatField(null=True)
    roa = models.FloatField(null=True)
    # Debt and liquidity
    debt_to_equity = models.FloatField(null=True)
    net_debt_to_ebitda = models.FloatField(null=True)
    interest_coverage = models.FloatField(null=True)
    current_ratio = models.FloatField(null=True)
    quick_ratio = models.FloatField(null=True)
    # Efficiency
    asset_turnover = models.FloatField(null=True)
    receivable_days = models.FloatField(null=True)
    inventory_days = models.FloatField(null=True)
    payable_days = models.FloatField(null=True)
    cash_conversion_cycle = models.FloatField(null=True)
    # Cash
    cfo_to_pat = models.FloatField(null=True)
    fcf = models.FloatField(null=True)
    fcf_margin = models.FloatField(null=True)
    capex_to_sales = models.FloatField(null=True)
    capex_to_depreciation = models.FloatField(null=True)
    # Per share
    shares_cr = models.FloatField(null=True)
    eps = models.FloatField(null=True)
    bvps = models.FloatField(null=True)
    dps = models.FloatField(null=True)
    payout_ratio = models.FloatField(null=True)
    # Type ratios (banks, NBFCs, insurers; finlib/type_ratios.py)
    net_interest_income = models.FloatField(null=True)
    net_interest_margin = models.FloatField(null=True)
    cost_to_income = models.FloatField(null=True)
    credit_cost = models.FloatField(null=True)
    loans_to_assets = models.FloatField(null=True)
    loan_to_deposit = models.FloatField(null=True)
    gross_npa_ratio = models.FloatField(null=True)
    net_npa_ratio = models.FloatField(null=True)
    cet1_ratio = models.FloatField(null=True)
    net_retention = models.FloatField(null=True)
    claims_ratio = models.FloatField(null=True)
    insurance_expense_ratio = models.FloatField(null=True)
    combined_ratio = models.FloatField(null=True)
    investment_yield = models.FloatField(null=True)
    solvency_ratio = models.FloatField(null=True)
    # Leases
    lease_liabilities = models.FloatField(null=True)
    lease_to_equity = models.FloatField(null=True)
    lease_cost = models.FloatField(null=True)
    fcf_after_leases = models.FloatField(null=True)
    fcf_after_leases_margin = models.FloatField(null=True)
    # As reported, for display
    reported_profit_after_tax = models.FloatField(null=True)
    reported_pat_owners = models.FloatField(null=True)
    profit_discontinued = models.FloatField(null=True)
    reported_eps_basic = models.FloatField(null=True)
    reported_eps_diluted = models.FloatField(null=True)
    # Marks: read the year with care
    shares_adjusted = models.BooleanField(default=False)
    growth_break = models.BooleanField(default=False)
    cash_includes_discontinued = models.BooleanField(default=False)
    owners_from_eps = models.BooleanField(default=False)
    owners_assumed = models.BooleanField(default=False)
    growth_unchecked = models.BooleanField(default=False)
    expense_split_changed = models.BooleanField(default=False)

    class Meta:
        db_table = "annual_result"
        constraints = [
            models.UniqueConstraint(fields=["calculation", "fiscal_year"], name="annual_result_once"),
            models.UniqueConstraint(fields=["calculation"], condition=Q(is_latest=True), name="annual_result_one_latest"),
        ]


class CompanySummary(models.Model):
    """Figures over several years, so that a screen needs no arithmetic."""
    calculation = models.OneToOneField(Calculation, models.CASCADE, related_name="summary")
    years_available = models.SmallIntegerField()
    revenue_cagr_3y = models.FloatField(null=True)
    revenue_cagr_5y = models.FloatField(null=True)
    ebitda_cagr_3y = models.FloatField(null=True)
    ebitda_cagr_5y = models.FloatField(null=True)
    pat_cagr_3y = models.FloatField(null=True)
    pat_cagr_5y = models.FloatField(null=True)
    eps_cagr_3y = models.FloatField(null=True)
    eps_cagr_5y = models.FloatField(null=True)
    cfo_cagr_3y = models.FloatField(null=True)
    cfo_cagr_5y = models.FloatField(null=True)
    fcf_cagr_3y = models.FloatField(null=True)
    fcf_cagr_5y = models.FloatField(null=True)
    cagr_notes = models.JSONField(default=dict)
    roe_avg_3y = models.FloatField(null=True)
    roe_avg_5y = models.FloatField(null=True)
    roce_avg_3y = models.FloatField(null=True)
    roce_avg_5y = models.FloatField(null=True)
    ebitda_margin_avg_3y = models.FloatField(null=True)
    ebitda_margin_avg_5y = models.FloatField(null=True)
    fcf_after_leases_margin_avg_3y = models.FloatField(null=True)
    fcf_after_leases_margin_avg_5y = models.FloatField(null=True)
    negative_fcf_years_5y = models.SmallIntegerField(null=True)
    loss_years_5y = models.SmallIntegerField(null=True)

    class Meta:
        db_table = "company_summary"


class Assumption(models.Model):
    """One valuation setting of the copy, for all companies or for one."""
    company = models.ForeignKey(Company, models.CASCADE, null=True, blank=True, related_name="assumptions", help_text="Empty: all companies")
    setting = models.CharField(max_length=40, help_text="Name from finlib/valuation/settings.py")
    value = models.CharField(max_length=500, help_text="As entered: 7%, margin5")
    as_of = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=300, blank=True)
    note = models.CharField(max_length=300, blank=True)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "assumption"
        constraints = [models.UniqueConstraint(fields=["company", "setting"], nulls_distinct=False, name="assumption_once")]


class MethodChoice(models.Model):
    """The valuation method of the default value for a company type, or for an industry (and what is below it): the owner's choice,
    over the program's default (``finlib.valuation.methods.DEFAULT_BY_TYPE``). The deepest industry level wins, then the type."""
    company_type = models.CharField(max_length=20, blank=True, help_text="A company type; empty if the choice is for an industry")
    industry = models.ForeignKey("companies.Industry", models.CASCADE, null=True, blank=True, related_name="method_choices")
    method = models.CharField(max_length=20, help_text="Key of a method in finlib/valuation/methods")
    note = models.CharField(max_length=300, blank=True)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "method_choice"
        constraints = [
            models.UniqueConstraint(fields=["company_type", "industry"], nulls_distinct=False, name="method_choice_once"),
            models.CheckConstraint(condition=(models.Q(industry__isnull=True) & ~models.Q(company_type="")) |
                                             (models.Q(industry__isnull=False) & models.Q(company_type="")), name="method_choice_type_or_industry")]


class PriceQuote(models.Model):
    """The latest price of a company; overwritten by each newer one. For comparison only: filings are the source of company data."""
    company = models.OneToOneField(Company, models.CASCADE, related_name="quote")
    exchange = models.CharField(max_length=10, choices=[("nse", "NSE"), ("bse", "BSE")])
    ticker = models.CharField(max_length=50, help_text="Name of the share at the source")
    price = models.FloatField(help_text="₹")
    change_pct = models.FloatField(null=True)
    volume = models.BigIntegerField(null=True)
    shares_cr = models.FloatField(null=True, help_text="As the source counts them; only to check ours")
    market_cap_cr = models.FloatField(null=True, help_text="As the source gives it; only to check ours")
    as_of = models.DateField(help_text="Day of the price")
    source = models.CharField(max_length=100)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "price_quote"


class ValuationRun(models.Model):
    """A DCF of one company, of two kinds.

    ``default``: the value with the settings of the copy, one per company (``is_current``), replaced in place when an
    input changes; only the columns that screens use and the notes are kept. ``saved``: a full run made on request with
    chosen settings, with its whole record; kept only when the admin saves it, and never changed.
    """
    STATUS = [(s, s.capitalize()) for s in ("usable", "weak", "not meaningful", "incomplete")]
    KINDS = [("default", "Default, for screens"), ("saved", "Saved on request")]

    company = models.ForeignKey(Company, models.PROTECT, related_name="valuations")
    calculation = models.ForeignKey(Calculation, models.SET_NULL, null=True, blank=True, related_name="valuations")
    batch_run = models.ForeignKey(BatchRun, models.SET_NULL, null=True, blank=True, related_name="+")
    name = models.CharField(max_length=200, blank=True)
    kind = models.CharField(max_length=8, choices=KINDS, default="saved")
    is_current = models.BooleanField(default=False, help_text="The default value that pages and screens show")
    run_at = models.DateTimeField()
    basis = models.CharField(max_length=12, choices=BASES)
    fiscal_year = models.SmallIntegerField()
    status = models.CharField(max_length=20, choices=STATUS)
    settings_hash = models.CharField(max_length=64, help_text="Fingerprint of the settings and the price")
    input_hash = models.CharField(max_length=64, help_text="Of the calculation used; different from its present one: outdated")
    code_version = models.CharField(max_length=64)
    price = models.FloatField(null=True)
    price_date = models.DateField(null=True)
    # ₹ per share; empty if the result is not meaningful
    value_low = models.FloatField(null=True)
    value_base = models.FloatField(null=True)
    value_high = models.FloatField(null=True)
    upside = models.FloatField(null=True, help_text="Value ÷ price − 1")
    implied_growth = models.FloatField(null=True, help_text="Growth at which the value equals the price")
    wacc = models.FloatField(null=True)
    market_cap_cr = models.FloatField(null=True)
    enterprise_value_cr = models.FloatField(null=True)
    pe = models.FloatField(null=True)
    pb = models.FloatField(null=True)
    ps = models.FloatField(null=True)
    ev_ebitda = models.FloatField(null=True)
    ev_ebitda_after_leases = models.FloatField(null=True)
    fcf_yield = models.FloatField(null=True, help_text="On enterprise value")
    record = models.JSONField(default=dict, blank=True,
                              help_text="Saved runs: the full record of finlib/valuation/store.py. Default values: status, notes and settings")

    class Meta:
        db_table = "valuation_run"
        constraints = [models.UniqueConstraint(fields=["company"], condition=Q(is_current=True), name="valuation_run_one_current")]
        indexes = [models.Index(fields=["company", "run_at"], name="valuation_run_time")]


class SavedScreen(models.Model):
    """A screen kept by name: the query as typed, the basis, the extra columns and the sort (webapp/analysis/screen.py)."""
    BASES = [("main", "Consolidated, else standalone"), ("consolidated", "Consolidated only"), ("standalone", "Standalone only")]
    name = models.CharField(max_length=100, unique=True)
    query = models.TextField(blank=True)
    basis = models.CharField(max_length=12, choices=BASES, default="main")
    columns = models.JSONField(default=list, blank=True, help_text="Columns shown besides the fixed ones and the query's")
    sort = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "saved_screen"
        ordering = ["name"]

    def __str__(self):
        return self.name


class ScheduledJob(models.Model):
    """A job the worker starts by itself at a time of day, on chosen weekdays. A new copy has one: prices after the close (D5, migration
    0009; otherwise Q5, none). Each is carried out by a
    daily django-q schedule (``django_q_schedule``, kept in step by :mod:`webapp.analysis.schedules`) that skips the other days."""
    KINDS = [("update", "Update everything"), ("prices", "Fetch prices"), ("value", "Value companies"), ("backup", "Backup")]
    DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    kind = models.CharField(max_length=12, choices=KINDS)
    request = models.JSONField(default=dict, help_text="The job's options, as the Jobs page's form gives them")
    at = models.TimeField(help_text="Local time of day")
    weekdays = models.JSONField(default=list, help_text="0 Monday … 6 Sunday")
    enabled = models.BooleanField(default=True)
    last_run = models.ForeignKey(BatchRun, models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "scheduled_job"
        ordering = ["at", "pk"]

    def days(self) -> str:
        if sorted(self.weekdays) == list(range(7)):
            return "every day"
        if sorted(self.weekdays) == list(range(5)):
            return "Mon–Fri"
        return ", ".join(self.DAYS[d] for d in sorted(self.weekdays))
