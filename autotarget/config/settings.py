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
    "whitenoise.middleware.WhiteNoiseMiddleware",  # serves /static/ under gunicorn, no separate web server needed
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
                "autotarget.core.context_processors.asset_version",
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
MEDIA_URL = "/media/"  # photos the owners upload for ads; served by Django (small, public: they go to ads anyway)
MEDIA_ROOT = Path(env.str("MEDIA_ROOT", default=str(BASE_DIR / "media")))
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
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
VK_SERVICE_TOKEN = env.str("VK_SERVICE_TOKEN", default="")
# Chromium for the site check; empty — Playwright's own (development). In Docker: /usr/bin/chromium
BROWSER_EXECUTABLE = env.str("BROWSER_EXECUTABLE", default="")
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
# the business profile: Qwen covered 73% of the key site facts against 61% for Pro, 3x cheaper (eval/runs/profile_blind)
LLM_MODEL_PROFILE = env.str("LLM_MODEL_PROFILE", default="qwen3.6-35b-a3b")
PROFILE_GAPFILL = env.bool("PROFILE_GAPFILL", default=True)  # second profile pass «what is missing»: docs/EVAL.md §6.2
# ads «v12» (docs/EVAL.md §5.3): Pro writes the ad and rewrites marked lines, Qwen checks facts and language
LLM_MODEL_ADS = env.str("LLM_MODEL_ADS", default="yandexgpt-5.1")
LLM_MODEL_ADS_FALLBACK = env.str("LLM_MODEL_ADS_FALLBACK", default="qwen3.6-35b-a3b")  # when Pro gave nothing usable
LLM_MODEL_AD_CHECK = env.str("LLM_MODEL_AD_CHECK", default="qwen3.6-35b-a3b")
LLM_MODEL_IMAGE_SCENE = env.str("LLM_MODEL_IMAGE_SCENE", default="qwen3.6-35b-a3b")  # describes the picture
LLM_MODEL_IMAGE = env.str("LLM_MODEL_IMAGE", default="aliceai-image-art-3.0")  # draws it, 2.23 ₽ a picture
IMAGES_PER_GROUP = env.int("IMAGES_PER_GROUP", default=1)  # drawn for a group with no photos; 0 — off
SPEND_LOG = env.bool("SPEND_LOG", default=True)  # every paid AI Studio call into Spend (the «Расходы» page)
REGENERATIONS_PER_DAY = env.int("REGENERATIONS_PER_DAY", default=20)  # rewrites by button per ad account, 24 h window
STATS_CRON = env.str("STATS_CRON", default="5 * * * *")  # statistics + budget guard; "*/10 * * * *" for a live test
GUARD_FLOOR_RUB = env.int("GUARD_FLOOR_RUB", default=30)  # minimum reserve the budget guard keeps for the next hour
SIM_PROCESSES = env.int(
    "SIM_PROCESSES", default=2
)  # side runs of a simulation in parallel processes; 0 — in turn, inline
WORDSTAT_URL = env.str("WORDSTAT_URL", default="https://searchapi.api.cloud.yandex.net/v2/wordstat")

if not DEBUG:
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = BASE_URL.startswith("https://")
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
