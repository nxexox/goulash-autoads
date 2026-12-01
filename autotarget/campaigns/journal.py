"""Change log: every change to the owner's advertising, with who did it and why (reason code + numbers)."""

import re
from functools import cache

from autotarget.businesses.models import Business

from .models import ChangeLog

COUNTED = re.compile(r"\{(\w+)\|([^}]+)\}")  # {count|площадка} → «5 площадок»: the noun agrees with the number


@cache
def _morph():
    import pymorphy3

    return pymorphy3.MorphAnalyzer()


def counted(n: int, phrase: str) -> str:
    """«1 площадку», «3 новых запроса», «5 площадок», «2 слова-исключения» — by the dictionary, not by hand; the counted
    thing is always the object of the sentence («отключили», «добавили»), so one is accusative."""
    morph = _morph()

    def agree(word: str) -> str:
        if word in ("и", "или", "(", ")"):
            return word
        parsed = morph.parse(word)[0]
        if n % 10 == 1 and n % 100 != 11:  # «отключили 1 площадку»: the object of the sentence, accusative
            form = parsed.inflect({"sing", "accs"})
        else:
            form = parsed.make_agree_with_number(n)
        return form.word if form else word

    words = [("-".join(agree(part) for part in w.split("-"))) for w in phrase.split()]
    return f"{n} {' '.join(words)}"


REASONS = {
    "owner_created": "Вы создали рекламу в Директе",
    "owner_launched": "Вы запустили рекламу: объявления ушли на модерацию",
    "owner_paused": "Вы поставили рекламу на паузу",
    "owner_resumed": "Вы продолжили показ рекламы",
    "owner_budget": "Вы изменили бюджет: {before} ₽ → {after} ₽, срок до {end_label}",
    "owner_period": "Вы изменили срок рекламы: до {end_label}, бюджет {after} ₽",
    "owner_settings": "Вы изменили настройки: {what}",
    "owner_advertiser": "Передали в Директ данные рекламодателя для маркировки: {name}",
    "owner_ads": "Вы изменили {count|объявление} — они снова на проверке у Яндекса",
    "period_ended": "Показы закончились: истёк срок рекламы",
    "budget_spent": "Показы остановились: бюджет на период израсходован",
    "no_money": "Показы остановились: на счёте в Директе закончились деньги",
    "suspended_in_direct": "Реклама остановлена в самом Яндекс Директе, не через сервис",
    "sim_stopped": "Симуляцию остановили вручную: дальше кампания не считалась",
    "budget_guard": "Остановили рекламу: потрачено {spent} ₽ из {limit} ₽, иначе лимит мог быть превышен",
    "loop_negatives": "Исключили нецелевые запросы, например «{examples}»: на них ушло {cost} ₽ без заявок",
    "loop_negatives_v2": "Добавили {count|слово-исключение} — по ним искали не ваши услуги: {details}. "
    "На показы по таким запросам в Директе ушло {cost} ₽",
    "loop_sites": "Отключили {count|площадка} без заявок, например {examples}: на них в Директе ушло {cost} ₽",
    "loop_sites_v2": "Отключили {count|площадка} (сайты и приложения), на них в Директе ушло {cost} ₽: {details}",
    "loop_review": "Ежедневная проверка: разобрали {queries|новый запрос} — {junk} не про вас (на рекламу по ним в Директе "  # noqa: E501
    "ушло {junk_cost} ₽), {good} подходят; проверили {sites|площадка}. {result}",
    "loop_network_off": "Выключили рекламную сеть Яндекса до {until}: сегодня на ней ушло {spent} ₽ без заявок, "
    "{share}% из них ({junk} ₽) — на площадках, где кликают подозрительно часто, похоже на случайные нажатия. "
    "Поиск работает как обычно",
    "loop_network_on": "Снова включили рекламную сеть Яндекса: площадки со случайными нажатиями уже отключены "
    "({count|площадка}). Если мусор вернётся, сеть выключится снова — уже на неделю",
    "site_quiet": "За {days} дня реклама дала {clicks|переход} и ни одной заявки — проверяем сайт и цель Метрики: "
    "чаще всего дело в них, а не в объявлениях",
    "site_problems": "Проверили сайт: {summary}. Подробно — в «Сайт и заявки» на странице кампании",
    "site_clicks": "Переключили стратегию на переходы: Метрика не срабатывает на страницах объявлений, и "
    "«больше заявок» училась бы на пустоте. Когда Метрика заработает, вернём стратегию на заявки",
    "site_requests": "Метрика снова срабатывает на страницах объявлений — вернули стратегию «больше заявок»",
    "loop_keywords": "Добавили {count|запрос}, по которым к вам приходят: {examples}",
    "loop_group_paused": "Остановили услугу «{name}»: за неделю потратили {cost} ₽ в Директе и получили "
    "{conversions|заявка} — "
    "заявка по ней выходит {cpa}, в среднем по кампании {campaign_cpa} ₽. Её деньги пойдут на услуги, где "
    "заявки дешевле",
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
    if entry.after.get("end"):
        params["end_label"] = ".".join(reversed(entry.after["end"].split("-")))
    code = entry.reason_code
    if code == "owner_budget" and entry.before.get("budget") == entry.after.get("budget"):
        code = "owner_period"  # only the dates changed
    template = REASONS.get(code, "")

    def number(match):
        try:
            return counted(int(params.get(match.group(1)) or 0), match.group(2))
        except (TypeError, ValueError):
            return match.group(0)

    template = COUNTED.sub(number, template)
    try:
        return template.format(**params) if template else entry.action
    except (KeyError, IndexError):
        return entry.action
