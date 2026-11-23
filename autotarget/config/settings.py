"""All configuration comes from the environment (.env locally). See .env.example for the full list."""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parents[2]
env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

DEBUG = env.bool("DJANGO_DEBUG", default=False)
SECRET_KEY = env.str("DJANGO_SECRET_KEY", default="dev-insecure-key" if DEBUG else "")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
BASE_URL = env.str("BASE_URL", default="http://localhost:8000")
CSRF_TRUSTED_ORIGINS = [BASE_URL]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django_htmx",
    "procrastinate.contrib.django",
    "autotarget.core",
    "autotarget.accounts",
    "autotarget.businesses",
    "autotarget.semantics",
    "autotarget.campaigns",
    "autotarget.stats",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
]

ROOT_URLCONF = "autotarget.config.urls"
WSGI_APPLICATION = "autotarget.config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "autotarget" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "autotarget.accounts.context_processors.reconnect",
                "autotarget.accounts.context_processors.accounts_menu",
            ]
        },
    }
]

DATABASES = {"default": env.db("DATABASE_URL", default="postgres://autotarget:autotarget@localhost:5440/autotarget")}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "login"

LANGUAGE_CODE = "ru"
TIME_ZONE = "Europe/Moscow"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "autotarget" / "static"]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env.str("LOG_LEVEL", default="INFO")},
    "loggers": {"httpx": {"level": "WARNING"}},  # our clients log retries themselves
}

# --- integrations (validated by system checks in autotarget/core/checks.py) ---
TOKEN_ENCRYPTION_KEY = env.str("TOKEN_ENCRYPTION_KEY", default="")
# one Yandex OAuth app does both sign-in and ad-account access: direct:api, metrika:read, metrika:write,
# passport:business (login.yandex.ru/info returns id and login without login:* scopes)
YANDEX_OAUTH_CLIENT_ID = env.str("YANDEX_OAUTH_CLIENT_ID", default="")
YANDEX_OAUTH_CLIENT_SECRET = env.str("YANDEX_OAUTH_CLIENT_SECRET", default="")
DIRECT_API_URL = env.str("DIRECT_API_URL", default="https://api.direct.yandex.com/json")
DIRECT_REPORTS_URL = env.str("DIRECT_REPORTS_URL", default="https://api.direct.yandex.com/json/v5/reports")
DIRECT_LIVE4_URL = env.str("DIRECT_LIVE4_URL", default="https://api.direct.yandex.ru/live/v4/json/")
METRIKA_API_URL = env.str("METRIKA_API_URL", default="https://api-metrika.yandex.net/management/v1")
AI_STUDIO_API_KEY = env.str("AI_STUDIO_API_KEY", default="")
AI_STUDIO_FOLDER_ID = env.str("AI_STUDIO_FOLDER_ID", default="")
LLM_BASE_URL = env.str("LLM_BASE_URL", default="https://ai.api.cloud.yandex.net/v1")
LLM_MODEL_FAST = env.str("LLM_MODEL_FAST", default="aliceai-llm-flash")
LLM_MODEL_SMART = env.str("LLM_MODEL_SMART", default="yandexgpt-5.1")
STATS_CRON = env.str("STATS_CRON", default="5 * * * *")  # statistics + budget guard; "*/10 * * * *" for a live test
GUARD_FLOOR_RUB = env.int("GUARD_FLOOR_RUB", default=30)  # minimum reserve the budget guard keeps for the next hour
WORDSTAT_URL = env.str("WORDSTAT_URL", default="https://searchapi.api.cloud.yandex.net/v2/wordstat")

if not DEBUG:
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = BASE_URL.startswith("https://")
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
