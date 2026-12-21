"""Until the copy has its admin, every page leads to the first-start page. In demo mode, visitors may only read."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect, render

from webapp.portal.access import OWNER_ONLY, is_owner

OPEN = ("/setup/", "/healthz")
_has_admin = False                      # once there is one, the question is not asked again in this process


def has_admin() -> bool:
    global _has_admin
    _has_admin = _has_admin or get_user_model().objects.exists()
    return _has_admin


def first_start(get_response):
    def middleware(request):
        if not request.path.startswith((*OPEN, "/" + settings.STATIC_URL.lstrip("/"))) and not has_admin():
            return redirect("setup")
        return get_response(request)
    return middleware


READING = ("GET", "HEAD", "OPTIONS")
FREE = ("/accounts/login/", "/accounts/logout/", "/healthz")


def demo(get_response):
    """In place of the login on every page (DJANGO_DEMO=1): a visitor reads every page but the owner's, and sends nothing that
    would be stored; the owner, logged in, can do everything."""
    def middleware(request):
        path = request.path
        if is_owner(request) or path.startswith((*FREE, "/" + settings.STATIC_URL.lstrip("/"))):
            return get_response(request)
        if path.startswith(OWNER_ONLY):
            return redirect_to_login(request.get_full_path())
        if request.method not in READING:
            return render(request, "portal/demo_refused.html", status=403)
        return get_response(request)
    return middleware
