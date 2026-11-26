from django.db import models


class ApiCache(models.Model):
    """Cached answers of paid or quota-limited APIs (Wordstat, LLM), keyed by a hash of the request."""

    kind = models.CharField(max_length=32)
    key = models.CharField(max_length=64, unique=True)
    value = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f"{self.kind}:{self.key[:12]}"


class Spend(models.Model):
    """One paid call to AI Studio (LLM, web search, Wordstat, image), priced at the moment of the call.

    Attached to the business it was made for; kept when the business is deleted (business_name stays)."""

    class Kind(models.TextChoices):
        LLM = "llm", "Модель"
        SEARCH = "search", "Веб-поиск"
        WORDSTAT = "wordstat", "Wordstat"
        IMAGE = "image", "Картинка"

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey("accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    business = models.ForeignKey(
        "businesses.Business", null=True, blank=True, on_delete=models.SET_NULL, related_name="spends"
    )
    business_name = models.CharField(max_length=200, blank=True)
    step = models.CharField(max_length=32, blank=True)  # research, semantics, ads, images, rewrite, redraw, daily
    batch = models.CharField(max_length=32, blank=True, db_index=True)  # one run of a step: its calls together
    kind = models.CharField(max_length=16, choices=Kind.choices)
    model = models.CharField(max_length=64, blank=True)
    input_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    units = models.IntegerField(default=0)  # requests priced per piece: searches, Wordstat calls, images
    cost = models.DecimalField(max_digits=10, decimal_places=4)

    class Meta:
        indexes = [models.Index(fields=["business", "created_at"])]

    def __str__(self):
        return f"{self.kind} {self.model} {self.cost} ₽"
