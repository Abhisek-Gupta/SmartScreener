"""The head of the companies page, first start and the health check. The tabs: watchlist_views and screen_views."""

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.db import connection, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render

from webapp.analysis.jobs import running
from webapp.analysis.models import Calculation, ValuationRun
from webapp.companies.models import Company
from webapp.filings.models import Filing
from webapp.portal.forms import AdminForm
from webapp.portal.middleware import has_admin


@login_not_required
def health(request):
    """For the container's health check: the site answers and reaches its database."""
    connection.ensure_connection()
    return HttpResponse("ok", content_type="text/plain")


def companies_head() -> dict:
    """The line of counts and the job running now, over both tabs of the companies page."""
    return {"counts": {"listed companies": Company.objects.filter(status="active").count(),
                       "with filings": Filing.objects.filter(status="imported").values("company").distinct().count(),
                       "with ratios": Calculation.objects.filter(status="ok", is_main=True).count(),
                       "default values": ValuationRun.objects.filter(kind="default", is_current=True).count()},
            "running": running(), "no_companies": not Company.objects.exists()}


@login_not_required
def setup(request):
    """First start: the one account. The lists came with the copy (manage.py default_lists); later ones go on the Data page."""
    if not has_admin():
        if settings.DEMO:                       # a visitor of a demo must not become its owner
            return render(request, "portal/demo_refused.html", {"no_admin": True}, status=403)
        return _first_admin(request)
    return redirect("data" if request.user.is_authenticated else "login")


def _first_admin(request):
    form = AdminForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            User = get_user_model()
            if User.objects.select_for_update().exists():       # someone was quicker
                return redirect("login")
            user = User.objects.create_superuser(form.cleaned_data["username"], password=form.cleaned_data["password1"])
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, f"Account {user.username} made.")
        return redirect("home")
    return render(request, "portal/first_admin.html", {"form": form})



def user_page(request):
    """The owner's page: everything that changes the copy, its data or its account."""
    return render(request, "portal/user.html", {"running": running()})
