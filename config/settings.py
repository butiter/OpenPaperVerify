"""OpenPaperVerify. Local mode deliberately has no live mail or identity credentials."""
import os
import secrets
from ipaddress import ip_network
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured


BASE_DIR = Path(__file__).resolve().parent.parent
MODE = os.environ.get("OPV_ENV", "development")
if MODE not in ("development", "production"):
    raise ImproperlyConfigured("OPV_ENV must be development or production.")
LIVE = MODE == "production"
DEBUG = not LIVE


def configured(name, fallback=""):
    if not LIVE:
        return fallback
    value = os.environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Set {name} in the deployment environment.")
    return value


ORIGIN = configured("OPV_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
origin = urlsplit(ORIGIN)
if LIVE and (origin.scheme != "https" or not origin.hostname or origin.username is not None
             or origin.password is not None or origin.path or origin.query or origin.fragment):
    raise ImproperlyConfigured("OPV_ORIGIN must be an HTTPS origin without a path or credentials.")
ALLOWED_HOSTS = [origin.hostname] if LIVE else ["localhost", "127.0.0.1", "testserver"]
OWNER_EMAIL = configured("OPV_OWNER").lower()
SECRET_KEY = configured("OPV_SECRET", os.getenv("OPV_DEV_SECRET") or secrets.token_urlsafe(48))
MFA_KEY = configured("OPV_MFA_KEY", os.getenv("OPV_DEV_MFA_KEY") or secrets.token_urlsafe(48))
if LIVE and (min(len(SECRET_KEY), len(MFA_KEY)) < 50 or SECRET_KEY == MFA_KEY):
    raise ImproperlyConfigured("Provide two distinct secrets of at least 50 characters.")
ORCID_CLIENT_ID = configured("OPV_ORCID_ID")
ORCID_SECRET = configured("OPV_ORCID_SECRET")
MAIL_KEY = configured("OPV_MAIL_KEY")
SITE_CONTACT = configured("OPV_CONTACT", "contact@example.org")
EDITOR_CONTACT = configured("OPV_EDITOR_CONTACT", "editor@example.org")
DEFAULT_FROM_EMAIL = configured("OPV_FROM_EMAIL", "OpenPaperVerify <accounts@example.org>")
REPORT_FROM_EMAIL = configured("OPV_REPORT_FROM_EMAIL", "OpenPaperVerify <reports@example.org>")
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
TRUSTED_PROXIES = tuple(ip_network(value) for value in os.getenv("OPV_TRUSTED_PROXIES", "").split()) if LIVE else ()

INSTALLED_APPS = [
    "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions",
    "django.contrib.messages", "django.contrib.staticfiles", "journal",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"] if LIVE else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "journal.security.Headers",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "config.context.site",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
if LIVE:
    DATABASES = {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": configured("OPV_DB_NAME"),
                              "USER": configured("OPV_DB_USER"), "HOST": configured("OPV_DB_HOST"),
                              "PORT": os.getenv("OPV_DB_PORT", ""),
                              "PASSWORD": os.getenv("OPV_DB_PASSWORD", ""),
                              "CONN_MAX_AGE": 60,
                              "CONN_HEALTH_CHECKS": True,
                              "OPTIONS": {"options": "-c statement_timeout=12000 -c lock_timeout=4000"}}}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "local.sqlite3",
                              "OPTIONS": {"timeout": 10}}}

AUTH_USER_MODEL = "journal.Researcher"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
     "OPTIONS": {"user_attributes": ["email", "name"]}},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_RESET_TIMEOUT = 3600
LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "collected"
STATICFILES_DIRS = [BASE_DIR / "static"]
if LIVE:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
    }
    if os.getenv("OPV_PROXY_HTTPS") == "1":
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 86400
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "__Host-opv-session" if LIVE else "opv-local"
CSRF_COOKIE_NAME = "__Host-opv-csrf" if LIVE else "opv-local-csrf"
SESSION_COOKIE_AGE = 7 * 86400
SESSION_COOKIE_HTTPONLY = CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SECURE_REFERRER_POLICY = "same-origin"
DATA_UPLOAD_MAX_MEMORY_SIZE = 180000
# Up to 20 contribution forms (11 controls each) plus the shared evidence and signatures.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 260
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "account"
