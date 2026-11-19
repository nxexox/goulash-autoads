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
