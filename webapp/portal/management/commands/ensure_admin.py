"""``python manage.py ensure_admin``: the copy's account from ADMIN_PASSWORD, on the first start only. Run by the web container."""

import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Make the admin account from ADMIN_USER (default admin) and ADMIN_PASSWORD if there is no account yet; else do nothing."

    def handle(self, *args, **options):
        User = get_user_model()
        if User.objects.exists():
            return
        password = os.environ.get("ADMIN_PASSWORD", "")
        if not password:
            self.stdout.write("No account yet: set it on the first-start page (/setup/), or ADMIN_PASSWORD in .env")
            return
        user = User.objects.create_superuser(os.environ.get("ADMIN_USER", "admin"), password=password)
        self.stdout.write(f"Account {user.username} made from ADMIN_PASSWORD; change it on the site or with: manage.py changepassword {user.username}")
