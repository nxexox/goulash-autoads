from django.db import models


class Cluster(models.Model):
    """A group of queries with one search intent; becomes one ad group in Direct."""

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="clusters")
    name = models.CharField(max_length=255)
    intent = models.CharField(max_length=255, blank=True)
    priority = models.FloatField(default=0)
    forecast = models.JSONField(default=dict, blank=True)
    is_selected = models.BooleanField(default=False, help_text="Fits the budget; otherwise kept in reserve")
    keywords = models.JSONField(default=list, blank=True, help_text="Final phrases after deduplication, for Direct")
    landing_url = models.URLField(max_length=2048, blank=True)

    def __str__(self):
        return self.name


class Query(models.Model):
    class Label(models.TextChoices):
        RELEVANT = "relevant", "Подходит"
        PARTIAL = "partial", "Частично"
        IRRELEVANT = "irrelevant", "Не подходит"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="queries")
    cluster = models.ForeignKey(Cluster, on_delete=models.SET_NULL, null=True, blank=True, related_name="queries")
    phrase = models.CharField(max_length=512)
    frequency = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=16, help_text="seed, wordstat, association, user, search_report")
    label = models.CharField(max_length=10, choices=Label, blank=True)
    reason = models.TextField(blank=True)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "phrase"], name="uniq_query_phrase")]
        verbose_name_plural = "queries"

    def __str__(self):
        return self.phrase


class NegativeKeyword(models.Model):
    class Source(models.TextChoices):
        RULE = "rule", "Общий список"
        LLM = "llm", "Отсев запросов"
        USER = "user", "Пользователь"
        LOOP = "loop", "Контур после запуска"

    business = models.ForeignKey("businesses.Business", on_delete=models.CASCADE, related_name="negative_keywords")
    phrase = models.CharField(max_length=255)
    source = models.CharField(max_length=8, choices=Source)
    reason = models.TextField(blank=True)
    category = models.CharField(max_length=12, blank=True, help_text="semantics.CATEGORIES key; empty for the owner's")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["business", "phrase"], name="uniq_negative_phrase")]

    def __str__(self):
        return self.phrase
