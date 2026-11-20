"""Change log: every change to the owner's advertising, with who did it and why (reason code + numbers)."""

from autotarget.businesses.models import Business

from .models import ChangeLog

REASONS = {
    "owner_created": "Вы создали рекламу в Директе",
    "owner_launched": "Вы запустили рекламу: объявления ушли на модерацию",
    "owner_paused": "Вы поставили рекламу на паузу",
    "owner_resumed": "Вы продолжили показ рекламы",
    "owner_budget": "Вы изменили бюджет: {before} ₽ → {after} ₽",
    "budget_guard": "Остановили рекламу: потрачено {spent} ₽ из {limit} ₽, иначе лимит мог быть превышен",
    "loop_negatives": "Исключили нецелевые запросы, например «{examples}»: на них ушло {cost} ₽ без обращений",
    "loop_sites": "Отключили {count} сайтов и приложений без обращений, например {examples}: на них ушло {cost} ₽",
    "loop_keywords": "Добавили {count} запросов, по которым к вам приходят: {examples}",
}


def log_change(
    business: Business,
    action: str,
    *,
    reason_code: str,
    actor: str,
    before: dict | None = None,
    after: dict | None = None,
    reason_params: dict | None = None,
) -> ChangeLog:
    return ChangeLog.objects.create(
        business=business,
        action=action,
        reason_code=reason_code,
        actor=actor,
        before=before or {},
        after=after or {},
        reason_params=reason_params or {},
    )


def explain(entry: ChangeLog) -> str:
    params = {**entry.before, **entry.after, **entry.reason_params}
    params.setdefault("before", entry.before.get("budget", ""))
    params.setdefault("after", entry.after.get("budget", ""))
    try:
        return REASONS[entry.reason_code].format(**params)
    except (KeyError, IndexError):
        return entry.action
