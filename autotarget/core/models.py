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
