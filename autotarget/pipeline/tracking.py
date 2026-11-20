"""Metrika for a site without a counter or goals: create the counter and goals for the ways clients contact the
business (from the profile), so the strategy has a result to learn from and the owner sees requests."""

from dataclasses import dataclass
from urllib.parse import urlparse

from autotarget.integrations.metrika import MetrikaClient

# goal type and condition per way of contact; formats checked on a live account (20.11.2026)
PHONE = ("Звонок с сайта", "phone", [])
EMAIL = ("Письмо с сайта", "email", [])
MESSENGER = ("Переход в мессенджер", "messenger", [{"type": "messenger", "url": "all_messengers"}])


@dataclass(frozen=True)
class Tracking:
    counter_id: int
    code: str
    created_counter: bool
    created_goals: list[str]


def ensure(site_url: str, name: str, contacts: dict, metrika: MetrikaClient) -> Tracking:
    host = urlparse(site_url).netloc.lower().removeprefix("www.")
    counter = next((c for c in metrika.counters() if c.site.lower().removeprefix("www.") == host), None)
    created_counter = counter is None
    if counter is None:
        counter, code = metrika.create_counter(name or host, host)
    else:
        code = metrika.counter_code(counter.id)
    existing = {(g.type, g.name) for g in metrika.goals(counter.id)}
    existing_types = {t for t, _ in existing}
    created = []
    for goal_name, goal_type, conditions in wanted_goals(contacts):
        if goal_type not in existing_types and (goal_type, goal_name) not in existing:
            metrika.create_goal(counter.id, goal_name, goal_type, conditions)
            created.append(goal_name)
    return Tracking(counter.id, code, created_counter, created)


def wanted_goals(contacts: dict) -> list[tuple[str, str, list]]:
    goals = []
    for booking in contacts.get("booking") or []:
        host = urlparse(booking).netloc
        if host:
            goals.append(("Переход в онлайн-запись", "url", [{"type": "contain", "url": host}]))
            break
    if contacts.get("messengers"):
        goals.append(MESSENGER)
    if contacts.get("phones"):
        goals.append(PHONE)
    if contacts.get("emails"):
        goals.append(EMAIL)
    return goals or [PHONE, MESSENGER]
