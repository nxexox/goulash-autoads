from django.db import models


class Goal(models.Model):
    """A Metrika goal chosen for the strategy; value is what one conversion is worth to the business."""

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="goals")
    counter_id = models.BigIntegerField()
    goal_id = models.BigIntegerField()
    name = models.CharField(max_length=255)
    goal_type = models.CharField(max_length=32)
    is_primary = models.BooleanField(default=False)
    value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "goal_id"], name="uniq_business_goal")]

    def __str__(self):
        return self.name


class StatsDaily(models.Model):
    """Daily numbers from Direct Reports API; never recomputed, so they match the Direct account."""

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="stats")
    date = models.DateField()
    campaign_id = models.BigIntegerField()
    ad_group_id = models.BigIntegerField(null=True, blank=True)
    network_type = models.CharField(max_length=16, blank=True, help_text="SEARCH / AD_NETWORK")
    impressions = models.PositiveIntegerField(default=0)
    clicks = models.PositiveIntegerField(default=0)
    cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    conversions = models.JSONField(default=dict, blank=True, help_text="{goal_id: count}")
    is_partial = models.BooleanField(default=False, help_text="Today: data is still incomplete")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["business", "date", "campaign_id", "ad_group_id", "network_type"],
                name="uniq_stats_row",
                nulls_distinct=False,  # campaign-level rows have no ad group
            )
        ]

    def __str__(self):
        return f"{self.date} {self.campaign_id}"


class Sale(models.Model):
    """A confirmed sale (owner's mark or a purchase goal); kept apart from conversions on purpose."""

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="sales")
    date = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.date} {self.amount or ''}"


class SimRun(models.Model):
    """One simulator run shown in the cabinet: live progress, a stop button, and the result for «Как отработает»."""

    class Status(models.TextChoices):
        RUNNING = "running", "Идёт"
        DONE = "done", "Завершена"
        STOPPED = "stopped", "Остановлена"
        FAILED = "failed", "Ошибка"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="sim_runs")
    source = models.ForeignKey(
        "businesses.Business", on_delete=models.SET_NULL, null=True, blank=True, related_name="sim_sources"
    )  # the real campaign this one copies
    base = models.ForeignKey(
        "businesses.Business", on_delete=models.SET_NULL, null=True, blank=True, related_name="sim_bases"
    )  # the settings this version ran with, frozen: «Изменить» copies it, «В Директ» moves it to the real campaign
    note = models.CharField(max_length=500, blank=True)  # what changed against the version it was edited from
    variant = models.CharField(max_length=32, default="base")
    status = models.CharField(max_length=8, choices=Status, default=Status.RUNNING)
    days = models.PositiveIntegerField(default=15)
    pace = models.FloatField(default=0)  # real seconds per virtual hour; 0 — as fast as it computes
    progress = models.FloatField(default=0)  # 0..1
    virtual_now = models.DateTimeField(null=True, blank=True)
    stop_requested = models.BooleanField(default=False)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.business_id} {self.variant} {self.status}"

    def eta(self):
        from django.utils import timezone

        if self.status != self.Status.RUNNING or not self.progress:
            return None
        elapsed = timezone.now() - self.started_at
        return self.started_at + elapsed / self.progress
