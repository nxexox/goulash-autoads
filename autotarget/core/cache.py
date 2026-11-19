"""Cache for paid or quota-limited API answers (Wordstat, dictionaries). Values must be JSON-serializable."""

import hashlib
import json
from collections.abc import Callable
from datetime import timedelta

from django.utils import timezone

from .models import ApiCache


def cached[T](kind: str, key: object, ttl: timedelta, compute: Callable[[], T]) -> T:
    digest = hashlib.sha256(json.dumps([kind, key], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    hit = ApiCache.objects.filter(key=digest, expires_at__gt=timezone.now()).first()
    if hit is not None:
        return hit.value
    value = compute()
    ApiCache.objects.update_or_create(
        key=digest, defaults={"kind": kind, "value": value, "expires_at": timezone.now() + ttl}
    )
    return value
