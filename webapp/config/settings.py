"""Django settings. Everything that differs between machines comes from the environment or ``.env``.

A copy has one user, its admin (#47). Every page needs a login, except the health check and the first-start page.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _read_env(path: Path) -> None:
    """``NAME=value`` lines. The real environment wins."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, eq, value = line.strip().partition("=")
            if eq and not name.startswith("#"):
                os.environ.setdefault(name.strip(), value.strip())


_read_env(BASE_DIR / ".env")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise ImproperlyConfigured(f"{name} is not set; run scripts/dev_db.sh start, which writes .env")
    return value


def words(name: str, default: str = "") -> list[str]:
    return [w.strip() for w in env(name, default).split(",") if w.strip()]


SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = words("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = words("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "django_htmx",
    "django_q",
    "webapp.accounts",
    "webapp.companies",
    "webapp.filings",
    "webapp.analysis",
    "webapp.portal",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "webapp.portal.middleware.first_start",            # no admin yet: only the first-start page
    # Every page needs a login unless its view says otherwise, so a new view cannot be left open by mistake.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
]

# Demo mode (DJANGO_DEMO=1): visitors browse without a password and change nothing; the owner logs in for the rest.
DEMO = env("DJANGO_DEMO", "0") == "1"
if DEMO:
    MIDDLEWARE[MIDDLEWARE.index("django.contrib.auth.middleware.LoginRequiredMiddleware")] = "webapp.portal.middleware.demo"

ROOT_URLCONF = "webapp.config.urls"
WSGI_APPLICATION = "webapp.config.wsgi.application"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "webapp" / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "webapp.portal.access.context",
    ]},
}]

DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": env("POSTGRES_DB", "smartscreener"),
    "USER": env("POSTGRES_USER", "smartscreener"),
    "PASSWORD": env("POSTGRES_PASSWORD"),
    "HOST": env("POSTGRES_HOST", "127.0.0.1"),
    "PORT": env("POSTGRES_PORT", "5432"),
    "CONN_HEALTH_CHECKS": True,
}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [{"NAME": f"django.contrib.auth.password_validation.{n}"} for n in (
    "UserAttributeSimilarityValidator", "MinimumLengthValidator", "CommonPasswordValidator", "NumericPasswordValidator")]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

# The original filings. Kept outside git and never changed.
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", str(BASE_DIR / "media")))
# The lists and settings files (input/ of the repository); the first-start and data pages write here.
INPUT_DIR = Path(env("DJANGO_INPUT_DIR", str(BASE_DIR / "input")))
# Backups of the database and the filings (manage.py backup). Next to compose.yml on a copy, mounted into the container.
BACKUP_DIR = Path(env("DJANGO_BACKUP_DIR", str(BASE_DIR / "backups")))
# Filings: the download's folder, and the Data page's uploads in its uploaded/ folder.
WATCHLIST_DIR = Path(env("DJANGO_WATCHLIST_DIR", str(BASE_DIR / "Watchlist")))       # filings put there by hand, and uploads
# The archive of BSE's filings (#57): written by the download, kept for good; the database refers to its files.
ARCHIVE_DIR = Path(env("DJANGO_ARCHIVE_DIR", str(BASE_DIR / "archives")))
# The lists that come with the image; copied into INPUT_DIR and loaded on the first start (manage.py default_lists).
DEFAULTS_DIR = Path(env("DJANGO_DEFAULTS_DIR")) if env("DJANGO_DEFAULTS_DIR", "") else None

LANGUAGE_CODE = "en"
TIME_ZONE = env("DJANGO_TIME_ZONE", "Asia/Kolkata")
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "webapp" / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage" if DEBUG
                    else "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
DATA_UPLOAD_MAX_NUMBER_FILES = 500

# Long jobs run in one worker (manage.py qcluster), queued in PostgreSQL. A download of all companies takes hours.
Q_CLUSTER = {"name": "smartscreener", "orm": "default", "workers": 1, "timeout": 24 * 3600, "retry": 24 * 3600 + 600,
             "max_attempts": 1, "ack_failures": True, "catch_up": False, "label": "Queue", "sync": env("DJANGO_Q_SYNC", "0") == "1"}

SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_HTTPONLY = True
# Set when the site is reached over https (a proxy, tailscale serve); plain http on 127.0.0.1 would lose the cookies.
if env("DJANGO_HTTPS", "0") == "1":
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {"django-q": {"level": "INFO"}},          # the worker says when it starts and what it ran
}
