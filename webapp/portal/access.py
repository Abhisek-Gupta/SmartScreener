"""Who may change what. In a normal copy every page needs the owner's login. In demo mode (``DJANGO_DEMO=1``) visitors read
without a password: they browse, screen and try valuations, and nothing they do is stored; the owner logs in for the rest."""

from __future__ import annotations

from django.conf import settings

# Pages only the owner opens, also in demo mode: what changes the input, the database or the copy, and what holds its secrets
# (a backup holds the password hash).
OWNER_ONLY = ("/user/", "/jobs/", "/data/", "/settings/", "/backups/", "/warnings/", "/admin/", "/accounts/password/")


def is_owner(request) -> bool:
    """Whether this request may change anything: the owner, logged in."""
    return request.user.is_authenticated


def context(request) -> dict:
    return {"owner": is_owner(request), "demo": settings.DEMO}
