"""«Сайт и заявки»: what on the owner's site keeps requests from coming or from being counted.

Facts come from a real browser (`integrations.browser`) and from Metrika's statistics; the rules here are plain
functions over them, so they are tested without a browser. Three levels, each with what to do about it:
- block — the ad's page does not open: no «Создать» for that service until another page is chosen;
- tracking — requests will not be counted (no Metrika on the page, a dead or a false goal): the strategy goes for
  clicks and the daily loop takes no «by requests» decisions;
- advice — the site may lose requests (contacts out of sight on a phone, a hidden form, a slow page); text only.
`unknown` — the page could not be checked (a captcha for robots): said so, never treated as broken.
"""

from dataclasses import asdict, dataclass, field
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from autotarget import prompts
from autotarget.integrations.browser import PageProbe
from autotarget.integrations.llm import LlmClient, Usage

ADVICE_PROMPT = "site_advice_v1"
MIN_VISITS = 100  # a month of visits before a goal with no reaches is called dead
FALSE_GOAL_SHARE = 0.5  # a goal reached in half the visits or more counts visits, not requests
SLOW_MS = 6_000
LOST_SHARE = 0.5  # Metrika saw fewer ad visits than this share of our clicks: the counter loses them
LOST_MIN_CLICKS = 30
REQUEST_GOAL_TYPES = {"phone", "messenger", "email", "form", "contact_data_sent", "url", "action", "payment_system"}
FORM_GOALS = {"form", "contact_data_sent", "contact_data"}


@dataclass
class Finding:
    level: str  # block | tracking | advice | unknown
    code: str
    title: str
    fix: str = ""
    services: list[str] = field(default_factory=list)
    url: str = ""
    by_llm: bool = False  # an opinion, marked «проверьте»


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    tracking_broken: bool | None = None  # None — could not tell (no page opened)
    false_goals: list[int] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)  # services whose page does not open

    def summary(self) -> dict:
        return {"tracking_broken": self.tracking_broken, "false_goals": self.false_goals, "blocked": self.blocked}

    def as_dict(self) -> dict:
        return {"findings": [asdict(f) for f in self.findings], **self.summary()}


@dataclass
class Page:
    url: str
    services: list[str]
    probe: PageProbe


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def evaluate(
    pages: list[Page],
    counter: dict | None,
    goal: dict | None,
    stats: tuple[int, dict[int, int]] | None,
    *,
    vk: bool = False,
    clicks_visits: tuple[int, int] | None = None,
) -> Report:
    """`counter` — the site's Metrika counter with its goals; `goal` — the one chosen as «заявка»; `stats` — the
    counter's visits and reaches per goal over a month."""
    report = Report()
    opened = [p for p in pages if p.probe.opened]
    for p in pages:
        probe = p.probe
        if probe.bot_wall:
            report.findings.append(
                Finding(
                    "unknown",
                    "bot_wall",
                    "Страницу не удалось проверить: сайт показал нашему роботу проверку «я не робот»",
                    "Откройте страницу сами и убедитесь, что она видна без капчи — иначе её не пропустит и "
                    "модерация Яндекса",
                    p.services,
                    p.url,
                )
            )
        elif not probe.opened:
            why = probe.error or f"ошибка {probe.status}"
            report.findings.append(
                Finding(
                    "block",
                    "page_down",
                    f"Страница не открывается: {why}",
                    "Укажите другую страницу или ведите объявления на главную",
                    p.services,
                    p.url,
                )
            )
            report.blocked += p.services
        elif probe.final_url and _host(probe.final_url) != _host(p.url):
            report.findings.append(
                Finding(
                    "advice",
                    "redirect",
                    f"Страница перенаправляет на другой сайт: {_host(probe.final_url)}",
                    "Проверьте, что это ваш сайт: Яндекс может отклонить объявление, если адрес и сайт не совпадают",
                    p.services,
                    p.url,
                )
            )

    if not vk:
        _tracking(report, opened, counter, goal, stats)
        if clicks_visits and clicks_visits[0] >= LOST_MIN_CLICKS and clicks_visits[1] < LOST_SHARE * clicks_visits[0]:
            report.findings.append(
                Finding(
                    "tracking",
                    "lost_visits",
                    f"За неделю реклама дала {clicks_visits[0]} переходов, а Метрика увидела с рекламы только "
                    f"{clicks_visits[1]} визитов — часть людей не доходит до сайта или счётчик их не замечает",
                    "Проверьте скорость сайта на телефоне и что код Метрики стоит на всех страницах",
                )
            )
    sells = (goal or {}).get("action") == "purchase"  # an online shop: the request is a paid order, not a call
    for p in opened:
        _advice(report, p, ask_contacts=not sells)
    report.findings = _merged(report.findings)
    return report


def _merged(findings: list[Finding]) -> list[Finding]:
    """The same problem on several pages is one line with all their services."""
    out: dict[tuple, Finding] = {}
    for f in findings:
        key = (f.level, f.code, f.title)
        if key in out:
            out[key].services += [s for s in f.services if s not in out[key].services]
        else:
            out[key] = Finding(**{**f.__dict__, "services": list(f.services)})
    return list(out.values())


def _tracking(report: Report, opened: list[Page], counter: dict | None, goal: dict | None, stats) -> None:
    if counter is None:
        report.findings.append(
            Finding(
                "tracking",
                "no_counter",
                "Для сайта нет счётчика Яндекс Метрики — заявки не посчитать",
                "Подключите Метрику в блоке «Учёт заявок»: создадим счётчик и цели за пару минут",
            )
        )
        report.tracking_broken = True
        return
    expected = int(goal["counter_id"]) if goal else int(counter["id"])
    if opened:
        silent = [p for p in opened if expected not in p.probe.metrika_hits]
        report.tracking_broken = len(silent) == len(opened)
        for p in silent:
            others = [c for c in p.probe.metrika_hits if c != expected]
            if others:
                title = (
                    f"На странице работает другой счётчик Метрики ({', '.join(map(str, others))}), "
                    f"а заявки считаются в счётчике {expected}"
                )
                fix = "Выберите цель из счётчика, который стоит на сайте, или поставьте на сайт код нужного"
            elif p.probe.consent_gated:
                title = (
                    "Метрика включается только после согласия на cookie — кто не нажал «Принять», не посчитается, "
                    "и заявки от них тоже"
                )
                fix = (
                    "Обычно соглашаются не все, поэтому заявок в отчётах будет меньше, чем на самом деле. Решите с "
                    "разработчиком, можно ли включать Метрику сразу"
                )
            elif expected in p.probe.html_counters:
                title = "Код Метрики на странице есть, но счётчик не отправил данные"
                fix = "Проверьте, не блокирует ли его баннер про cookie или ошибка в коде сайта"
            elif (stats and stats[0] > 0) or any(
                expected in q.probe.metrika_hits or expected in q.probe.html_counters for q in opened if q is not p
            ):
                title = (
                    f"На этой странице нет кода Метрики — счётчик {expected} стоит на других страницах сайта, "
                    "а сюда его не добавили. Заявки с неё не посчитаются"
                )
                fix = "Добавьте код счётчика в общий шаблон сайта, чтобы он был на всех страницах"
            else:
                title = "На странице нет кода Яндекс Метрики — заявки с неё не посчитаются"
                fix = "Поставьте код счётчика на все страницы сайта — инструкция в блоке «Учёт заявок»"
            report.findings.append(Finding("tracking", "no_hit", title, fix, p.services, p.url))

    if stats:
        visits, reaches = stats
        names = {int(g["id"]): g["name"] for g in counter.get("goals") or []}
        for goal_id, n in reaches.items():
            if visits >= MIN_VISITS and n >= FALSE_GOAL_SHARE * visits:
                report.false_goals.append(goal_id)
        if goal and visits >= MIN_VISITS:
            n = reaches.get(int(goal["goal_id"]), 0)
            name = names.get(int(goal["goal_id"]), goal.get("name", ""))
            if n == 0:
                report.findings.append(
                    Finding(
                        "tracking",
                        "dead_goal",
                        f"Цель «{name}» за месяц не сработала ни разу при {visits} визитах — возможно, она настроена "
                        "не на ту кнопку или форму",
                        "Проверьте цель в Метрике или выберите другую на шаге «Реклама и бюджет»",
                    )
                )
            elif int(goal["goal_id"]) in report.false_goals:
                report.findings.append(
                    Finding(
                        "tracking",
                        "false_goal",
                        f"Цель «{name}» срабатывает в {round(100 * n / visits)} % визитов — так считаются посетители, "
                        "а не заявки",
                        "Выберите цель, которая срабатывает на звонке, сообщении или отправке формы",
                    )
                )
    if goal and opened:
        _goal_on_page(report, opened, counter, goal)


def _goal_on_page(report: Report, opened: list[Page], counter: dict, goal: dict) -> None:
    """The chosen goal needs something on the page to fire on."""
    kind = next((g["type"] for g in counter.get("goals") or [] if int(g["id"]) == int(goal["goal_id"])), "")
    views = [p.probe.mobile for p in opened if p.probe.mobile] + [p.probe.desktop for p in opened if p.probe.desktop]
    missing = {
        "phone": ("кликабельного номера телефона", not any(v.phones for v in views)),
        "messenger": ("ссылок на мессенджеры", not any(v.messengers for v in views)),
    }.get(kind)
    if kind in FORM_GOALS:
        missing = ("формы заявки", not any(v.forms for v in views))
    if missing and missing[1]:
        report.findings.append(
            Finding(
                "tracking",
                "goal_no_target",
                f"Цель «{goal.get('name', '')}» не сработает: на страницах объявлений нет {missing[0]}",
                "Добавьте его на страницу или выберите цель под то, как с вами связываются",
            )
        )


def _advice(report: Report, page: Page, ask_contacts: bool = True) -> None:
    m, d, services, url = page.probe.mobile, page.probe.desktop, page.services, page.url
    if m is None:
        return
    contacts = [x for x in m.phones + m.messengers + m.forms if x["visible"]]
    any_contacts = contacts or (d and [x for x in d.phones + d.messengers + d.forms if x["visible"]])
    add = lambda code, title, fix: report.findings.append(Finding("advice", code, title, fix, services, url))  # noqa: E731
    if not ask_contacts:
        pass
    elif not any_contacts:
        add(
            "no_contacts",
            "На странице не видно ни телефона, ни мессенджера, ни формы заявки",
            "Добавьте на видное место кнопку звонка или мессенджера — иначе человеку с рекламы некуда обратиться",
        )
    elif not contacts:
        add(
            "no_contacts_mobile",
            "На телефоне не видно, как с вами связаться: контакты есть только в версии для компьютера",
            "Покажите кнопку звонка или мессенджера и в мобильной версии — большинство переходов с телефонов",
        )
    elif min(x["top"] for x in contacts) > m.viewport_height:
        add(
            "contacts_below",
            "На телефоне контакты видны только после прокрутки",
            "Добавьте кнопку звонка или мессенджера в шапку или закрепите её внизу экрана",
        )
    if m.plain_phones and not m.phones:
        add(
            "phone_not_link",
            "Номер телефона написан текстом — на телефоне по нему нельзя нажать, чтобы позвонить",
            "Сделайте номер ссылкой вида tel:+7…, тогда и цель «Звонок» в Метрике будет срабатывать",
        )
    if m.forms and not any(f["visible"] for f in m.forms):
        add(
            "form_hidden",
            "Форма заявки на странице есть, но посетитель её не видит",
            "Проверьте, что форма открывается по кнопке и работает на телефоне",
        )
    if m.load_ms > SLOW_MS:
        add(
            "slow",
            f"Страница загружается {m.load_ms / 1000:.0f} с — часть людей уйдёт, не дождавшись",
            "Сожмите картинки и уберите тяжёлые виджеты; хороший ориентир — до 3 секунд",
        )
    if not m.viewport_meta or m.overflow:
        add(
            "not_mobile",
            "Страница не приспособлена для телефона: её приходится двигать или увеличивать",
            "Включите мобильную версию в конструкторе сайта или попросите разработчика",
        )


def evaluate_vk(status: dict | None, services: list[str], url: str) -> Report:
    """A VK community instead of a site: open to everyone, not blocked, a way to write. No Metrika there."""
    report = Report()
    add = lambda level, code, title, fix: report.findings.append(Finding(level, code, title, fix, services, url))  # noqa: E731
    if status is None:
        add("unknown", "vk_unknown", "Сообщество ВКонтакте не удалось проверить",
            "Откройте его сами, не входя в ВК: так его увидит человек с рекламы")  # fmt: skip
    elif status["deactivated"]:
        add("block", "vk_blocked", "Сообщество ВКонтакте заблокировано или удалено",
            "Укажите другую страницу для рекламы")  # fmt: skip
        report.blocked += services
    elif status["closed"]:
        add("block", "vk_closed", "Сообщество ВКонтакте закрытое — человек с рекламы не увидит, что внутри",
            "Сделайте его открытым: Управление → Настройки → Тип группы → Открытая")  # fmt: skip
        report.blocked += services
    elif status.get("can_message") == 0 and not status["contacts"]:
        add("advice", "vk_no_contact", "В сообществе выключены сообщения и не указаны контакты — написать вам нельзя",
            "Включите сообщения сообщества или добавьте телефон в блок «Контакты»")  # fmt: skip
    return report


class _Tip(BaseModel):
    title: str = Field(description="что мешает, одно предложение")
    fix: str = Field(description="что сделать, одно предложение")


class _Tips(BaseModel):
    tips: list[_Tip] = Field(default_factory=list, max_length=3)


def advise(report: Report, pages: list[Page], brief: str, llm: LlmClient, model: str) -> list[Usage]:
    """Up to three opinions about the first screen a visitor sees, on top of the measured facts; marked «проверьте»."""
    page = next((p for p in pages if p.probe.opened and p.probe.mobile), None)
    if page is None:
        return []
    known = "\n".join(f"- {f.title}" for f in report.findings) or "- нет"
    result = llm.complete_json(
        model,
        [
            {"role": "system", "content": prompts.load(ADVICE_PROMPT)},
            {
                "role": "user",
                "content": f"{brief}\n\nСтраница: {page.url}\nЗаголовок: {page.probe.mobile.title}\n\n"
                f"Текст страницы на телефоне (начало):\n{page.probe.mobile.text[:1200]}\n\n"
                f"Уже найдено, не повторяй:\n{known}",
            },
        ],
        _Tips,
    )
    for tip in result.data.tips[:3]:
        if tip.title.strip():
            report.findings.append(
                Finding("advice", "llm", tip.title.strip(), tip.fix.strip(), page.services, page.url, by_llm=True)
            )
    return [result.usage]
