"""Configuration checks run by Django on every start (`manage.py check`, runserver, migrate).

Missing secrets in production are errors; missing integration keys are warnings so the UI still starts locally.
"""

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.checks import Error, Warning, register

INTEGRATIONS = {
    "Вход через Яндекс": ["YANDEX_OAUTH_CLIENT_ID", "YANDEX_OAUTH_CLIENT_SECRET"],
    "Подключение Директа и Метрики": ["DIRECT_OAUTH_CLIENT_ID", "DIRECT_OAUTH_CLIENT_SECRET"],
    "LLM и Wordstat (AI Studio)": ["AI_STUDIO_API_KEY", "AI_STUDIO_FOLDER_ID"],
}


@register()
def check_config(app_configs, **kwargs):
    problems = []
    if not settings.DEBUG and not settings.SECRET_KEY:
        problems.append(Error("DJANGO_SECRET_KEY is empty", id="autotarget.E001"))
    try:
        Fernet(settings.TOKEN_ENCRYPTION_KEY)
    except (ValueError, TypeError):
        problems.append(
            Error(
                "TOKEN_ENCRYPTION_KEY is missing or invalid",
                hint="Generate one: see TOKEN_ENCRYPTION_KEY in .env.example",
                id="autotarget.E002",
            )
        )
    for feature, names in INTEGRATIONS.items():
        missing = [n for n in names if not getattr(settings, n)]
        if missing:
            problems.append(Warning(f"{feature}: not configured ({', '.join(missing)})", id="autotarget.W001"))
    return problems
