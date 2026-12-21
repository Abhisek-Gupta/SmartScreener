from django.contrib import admin

from webapp.filings.models import Correction, Filing, ValidationCheck


@admin.register(Filing)
class FilingAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "basis", "kind", "period_end", "status", "imported_at")
    list_filter = ("status", "basis", "kind")
    search_fields = ("name", "company__name", "company__nse_symbol", "company__bse_code", "sha256")
    raw_id_fields = ("company",)


admin.site.register(ValidationCheck, list_display=("filing", "fiscal_year", "name", "expected", "actual", "passed", "severity"),
                    list_filter=("passed", "severity"), raw_id_fields=("filing",))
admin.site.register(Correction, list_display=("company", "basis", "field", "fiscal_year", "value", "note", "removed_at"), raw_id_fields=("company",))
