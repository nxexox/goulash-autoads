from django.db import models


class AdDraft(models.Model):
    cluster = models.ForeignKey("semantics.Cluster", on_delete=models.CASCADE, related_name="ad_drafts")
    titles = models.JSONField(default=list)
    texts = models.JSONField(default=list)
    sitelinks = models.JSONField(default=list, blank=True)
    callouts = models.JSONField(default=list, blank=True)
    image_source_ids = models.JSONField(default=list, blank=True)
    judge_score = models.FloatField(null=True, blank=True)
    is_enabled = models.BooleanField(default=True)
    edited_by_user = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.cluster}: {self.titles[0] if self.titles else '—'}"


class AdDraftVersion(models.Model):
    """History of an ad's copy: written by the service, rewritten, edited or rolled back by the owner. Keyed by group
    name, not by draft: a recompute replaces drafts, the history of the group stays. Only ever appended to."""

    class Source(models.TextChoices):
        GENERATED = "generated", "Сервис написал объявление"
        REWRITE = "rewrite", "Сервис переписал объявление"
        USER = "user", "Вы изменили текст"
        ROLLBACK = "rollback", "Вы вернули прежнюю версию"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="ad_versions")
    group_name = models.CharField(max_length=255)
    titles = models.JSONField(default=list)
    texts = models.JSONField(default=list)
    source = models.CharField(max_length=10, choices=Source)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.group_name} ({self.source})"


class Plan(models.Model):
    """Immutable snapshot of exactly what goes to Direct, plus its plain-language description."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        CREATED = "created", "Создано в Директе"
        LAUNCHED = "launched", "Запущено"
        SUPERSEDED = "superseded", "Заменено новой версией"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="plans")
    version = models.PositiveIntegerField()
    snapshot = models.JSONField()
    summary = models.TextField()
    budget_limit = models.DecimalField(max_digits=14, decimal_places=2)
    period_start = models.DateField()
    period_end = models.DateField()
    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "version"], name="uniq_plan_version")]
        ordering = ["-version"]

    def __str__(self):
        return f"{self.business} v{self.version}"


class PlatformObject(models.Model):
    """Maps our object (by stable local key) to its id in Direct; lets the executor find what already exists."""

    class Kind(models.TextChoices):
        CAMPAIGN = "campaign"
        AD_GROUP = "ad_group"
        KEYWORD = "keyword"
        AD = "ad"
        SITELINKS = "sitelinks"
        CALLOUT = "callout"
        IMAGE = "image"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="platform_objects")
    kind = models.CharField(max_length=10, choices=Kind)
    local_key = models.CharField(max_length=1024)  # an image key holds its URL: VK photo URLs run ~300
    platform_id = models.CharField(max_length=64)
    last_state = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "kind", "local_key"], name="uniq_platform_object")]

    def __str__(self):
        return f"{self.kind} {self.platform_id}"


class Operation(models.Model):
    """One write to Direct by the executor; the idempotency key prevents duplicates after a crash or retry."""

    class Status(models.TextChoices):
        PENDING = "pending"
        DONE = "done"
        PARTIAL = "partial"
        FAILED = "failed"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="operations")
    idempotency_key = models.CharField(max_length=128, unique=True)
    service = models.CharField(max_length=32)
    method = models.CharField(max_length=32)
    request = models.JSONField()
    response = models.JSONField(default=dict, blank=True)
    units_spent = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=8, choices=Status, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.service}.{self.method} {self.status}"


class ChangeLog(models.Model):
    """What changed, before/after, why (reason code + numbers for the template), who, and how to revert."""

    class Actor(models.TextChoices):
        SYSTEM = "system", "Сервис"
        USER = "user", "Владелец"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="changes")
    platform_object = models.ForeignKey(PlatformObject, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=64)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason_code = models.CharField(max_length=64)
    reason_params = models.JSONField(default=dict, blank=True)
    actor = models.CharField(max_length=6, choices=Actor)
    reverted_by = models.OneToOneField("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="reverts")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.action} ({self.reason_code})"


class Regeneration(models.Model):
    """A rewrite the owner asked for by button (ad, sitelinks and callouts, profile): limited per ad account in a
    rolling 24-hour window, so a curious owner cannot spend the LLM budget (settings.REGENERATIONS_PER_DAY)."""

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="regenerations")
    ad_account = models.ForeignKey("accounts.AdAccount", on_delete=models.SET_NULL, null=True, blank=True)

    class Status(models.TextChoices):
        RUNNING = "running"
        DONE = "done"
        FAILED = "failed"

    kind = models.CharField(max_length=16)  # ad | extras | profile | images
    # what is being rewritten: «ad:<draft id>», «extras», «images:<cluster id>»
    target = models.CharField(max_length=32, blank=True)
    status = models.CharField(max_length=8, choices=Status, default=Status.DONE)
    note = models.CharField(max_length=200, blank=True)  # the owner's wish for new pictures (≤ 150)
    error = models.TextField(blank=True)  # why it failed, shown to the owner
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self):
        return f"{self.kind} ({self.created_at:%d.%m %H:%M})"
