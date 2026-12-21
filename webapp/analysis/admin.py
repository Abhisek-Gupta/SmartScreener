from django.contrib import admin

from webapp.analysis.models import Assumption, BatchItem, BatchRun, Calculation, PriceQuote, ValuationRun


@admin.register(BatchRun)
class BatchRunAdmin(admin.ModelAdmin):
    list_display = ("pk", "kind", "started_from", "status", "started_at", "total", "done", "skipped", "failed", "message")
    list_filter = ("kind", "status", "started_from")


admin.site.register(BatchItem, list_display=("batch_run", "company", "filing", "status", "message"), list_filter=("status",),
                    raw_id_fields=("batch_run", "company", "filing"))
admin.site.register(Calculation, list_display=("company", "basis", "is_main", "status", "failed_checks", "first_year", "last_year", "calculated_at"),
                    list_filter=("status", "basis", "is_main"), search_fields=("company__name", "company__nse_symbol"), raw_id_fields=("company",))
admin.site.register(ValuationRun, list_display=("company", "kind", "name", "status", "price", "value_base", "upside", "run_at"),
                    list_filter=("kind", "status"), search_fields=("company__name", "company__nse_symbol"), raw_id_fields=("company", "calculation"))
admin.site.register(Assumption, list_display=("setting", "company", "value", "as_of", "source"), raw_id_fields=("company",))
admin.site.register(PriceQuote, list_display=("company", "exchange", "ticker", "price", "as_of"), raw_id_fields=("company",))
