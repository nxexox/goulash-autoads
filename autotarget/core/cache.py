"""Cache for paid or quota-limited API answers (Wordstat, dictionaries). Values must be JSON-serializable."""

import hashlib
import json
from collections.abc import Callable
from datetime import timedelta

from django.utils import timezone

from .models import ApiCache


def _digest(kind: str, key: object) -> str:
    return hashlib.sha256(json.dumps([kind, key], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def peek(kind: str, key: object):
    """The cached value if there is a fresh one, else None — never calls the API (for views)."""
    hit = ApiCache.objects.filter(key=_digest(kind, key), expires_at__gt=timezone.now()).first()
    return hit.value if hit else None


def cached[T](kind: str, key: object, ttl: timedelta, compute: Callable[[], T]) -> T:
    digest = _digest(kind, key)
    hit = ApiCache.objects.filter(key=digest, expires_at__gt=timezone.now()).first()
    if hit is not None:
        return hit.value
    value = compute()
    ApiCache.objects.update_or_create(
        key=digest, defaults={"kind": kind, "value": value, "expires_at": timezone.now() + ttl}
    )
    return value
