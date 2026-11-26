"""What the «История» panel shows: profile versions and ad copy versions, newest first, and how to roll back."""

from dataclasses import dataclass
from datetime import datetime

from django.db import transaction

from autotarget.campaigns.models import AdDraftVersion

from . import profile_form
from .models import Business, Profile


@dataclass
class Entry:
    id: int
    when: datetime
    who: str  # «Сервис» / «Вы»
    title: str
    details: list[str]
    current: bool = False


def profile_entries(business: Business) -> list[Entry]:
    versions = list(business.profiles.all())  # newest first
    entries = []
    for i, v in enumerate(versions):
        previous = versions[i + 1] if i + 1 < len(versions) else None
        if v.restored_from:
            who, title = "Вы", f"Вы вернули версию от {_when(versions, v.restored_from)}"
        elif v.edited_by_user:
            who, title = "Вы", "Вы изменили описание"
        else:
            who, title = (
                "Сервис",
                "Сервис составил описание по сайту" if previous is None else "Сервис составил описание заново",
            )
        details = profile_form.describe_changes(previous.data, v.data) if previous else []
        entries.append(Entry(v.pk, v.created_at, who, title, details, current=i == 0))
    return entries


def _when(versions: list[Profile], number: int) -> str:
    found = next((v for v in versions if v.version == number), None)
    return f"{found.created_at:%d.%m %H:%M}" if found else f"№ {number}"


def restore_profile(business: Business, version_id: int) -> Profile | None:
    """A NEW version with the old data; the history only grows. Marks queries and ads stale if the rollback changed
    what they are built from."""
    old = business.profiles.filter(pk=version_id).first()
    latest = business.profiles.first()
    if old is None or latest is None or old.pk == latest.pk:
        return None
    with transaction.atomic():
        new = Profile.objects.create(
            business=business,
            version=latest.version + 1,
            data=old.data,
            edited_by_user=True,
            restored_from=old.version,
        )
        business.name = (old.data.get("name") or business.name)[:255]
        fields = ["name", "updated_at"]
        if business.stage != Business.Stage.PROFILE and profile_form.affects_generation(latest.data, old.data):
            business.stale = "queries"
            fields.append("stale")
        business.save(update_fields=fields)
    return new


def ad_entries(business: Business) -> list[Entry]:
    versions = list(AdDraftVersion.objects.filter(business=business)[:60])
    latest_by_group: dict[str, int] = {}
    for v in versions:
        latest_by_group.setdefault(v.group_name, v.pk)
    entries = []
    for v in versions:
        title = v.get_source_display()
        who = "Вы" if v.source in ("user", "rollback") else "Сервис"
        entries.append(
            Entry(
                v.pk,
                v.created_at,
                who,
                title,
                [f"Услуга: {v.group_name}", *([f"Заголовок: {v.titles[0]}"] if v.titles else [])],
                current=latest_by_group[v.group_name] == v.pk,
            )
        )
    return entries
