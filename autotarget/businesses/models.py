from django.conf import settings
from django.db import models


class Business(models.Model):
    class Stage(models.TextChoices):
        COLLECTING = "collecting", "Изучаем сайт"
        PROFILE = "profile", "Проверка профиля"
        SEMANTICS = "semantics", "Подбор запросов"
        PARAMETERS = "parameters", "Параметры рекламы"
        ADS = "ads", "Готовим объявления"
        PREVIEW = "preview", "Предпросмотр"
        CREATING = "creating", "Создаём в Директе"
        CREATED = "created", "Создано в Директе"
        LAUNCHED = "launched", "Запущено"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="businesses")
    ad_account = models.ForeignKey(
        "accounts.AdAccount", on_delete=models.SET_NULL, null=True, blank=True, related_name="businesses"
    )

    class Mode(models.TextChoices):
        AUTO = "auto", "Простой"
        EXPERT = "expert", "Эксперт"

    site_url = models.URLField()
    name = models.CharField(max_length=255, blank=True)
    mode = models.CharField(max_length=8, choices=Mode, default=Mode.AUTO)
    brief = models.JSONField(
        default=dict, blank=True, help_text="Quick mode answers: city, budget, result; the service chooses the rest"
    )
    stage = models.CharField(max_length=16, choices=Stage, default=Stage.COLLECTING)
    is_demo = models.BooleanField(default=False, help_text="Statistics are demo data and marked so in the UI")
    stale = models.CharField(
        max_length=8,
        blank=True,
        choices=[
            ("queries", "Запросы и объявления"),
            ("ads", "Объявления"),
            ("recheck", "Пересчёт под новые места"),
            ("region", "Можно подобрать местные запросы"),
        ],
        help_text="The owner changed what the generated queries/ads depend on; nothing is recomputed until «Обновить»",
    )
    ad_settings = models.JSONField(
        default=dict, blank=True, help_text="Owner's choices: regions, placements, schedule, goal, budget, period"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "businesses"

    def __str__(self):
        return self.name or self.site_url


class Profile(models.Model):
    """Versioned business profile: facts with sources; facts without a source are flagged as assumptions."""

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="profiles")
    version = models.PositiveIntegerField()
    data = models.JSONField()
    edited_by_user = models.BooleanField(default=False)
    restored_from = models.PositiveIntegerField(null=True, blank=True, help_text="Version this one was rolled back to")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "version"], name="uniq_profile_version")]
        ordering = ["-version"]

    def __str__(self):
        return f"{self.business} v{self.version}"


class Source(models.Model):
    class Kind(models.TextChoices):
        PAGE = "page", "Страница сайта"
        SEARCH = "search", "Поиск в интернете"
        PHOTO = "photo", "Фото"

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="sources")
    kind = models.CharField(max_length=8, choices=Kind)
    url = models.URLField(max_length=2048)
    content = models.TextField(blank=True)
    meta = models.JSONField(default=dict, blank=True)
    fetched_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.url


class StepRun(models.Model):
    """One run of a pipeline step. `inputs_hash` lets a step skip work when its inputs did not change."""

    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        RUNNING = "running", "Выполняется"
        DONE = "done", "Готово"
        FAILED = "failed", "Ошибка"

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="step_runs")
    step = models.CharField(max_length=32)
    inputs_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=8, choices=Status, default=Status.QUEUED)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    cost = models.JSONField(default=dict, blank=True, help_text="tokens, requests, rubles")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["business", "step", "-started_at"])]

    def __str__(self):
        return f"{self.step} {self.status}"
