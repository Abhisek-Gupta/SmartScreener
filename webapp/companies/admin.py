from django.contrib import admin

from webapp.companies.models import Company, CompanyChange, CorporateAction, InputFile, Watchlist


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "nse_symbol", "bse_code", "bse_id", "isin", "company_type", "status")
    list_filter = ("status", "company_type")
    search_fields = ("name", "nse_symbol", "bse_code", "bse_id", "isin", "cin")


@admin.register(CorporateAction)
class CorporateActionAdmin(admin.ModelAdmin):
    list_display = ("company", "exchange", "kind", "ex_date", "factor", "needs_review")
    list_filter = ("needs_review", "kind", "exchange")
    search_fields = ("company__name", "company__nse_symbol", "company__bse_code")


admin.site.register(InputFile, list_display=("name", "kind", "exchange", "as_of", "rows_read", "rows_added", "rows_changed", "loaded_at"))
admin.site.register(CompanyChange, list_display=("company", "kind", "old_value", "new_value", "effective_on", "source"))
admin.site.register(Watchlist, list_display=("name", "changed_at"))
