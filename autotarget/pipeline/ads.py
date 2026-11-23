"""Step 7: ad copy per group, then rule checks, then an LLM judge; failed checks go back to the writer with the
reasons (at most two rewrites). Also business-wide sitelinks and callouts.

Rules are deterministic and catch what moderation rejects or what would mislead a client (a price that is not
in the profile). The judge catches what rules cannot: vague copy and facts the profile does not support.
"""

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from autotarget import prompts
from autotarget.integrations.llm import LlmClient, LlmError, Usage

ADS_PROMPT = "ads_v1"
JUDGE_PROMPT = "ad_judge_v1"
EXTRAS_PROMPT = "extras_v1"
TITLE_MAX, TEXT_MAX, WORD_MAX = 56, 81, 22
SITELINK_TITLE_MAX, SITELINK_DESC_MAX, CALLOUT_MAX = 30, 60, 25
MAX_TITLES, MAX_TEXTS = 7, 3  # Direct ResponsiveAd limits
MIN_SCORE = 4
REWRITES = 2

SUPERLATIVES = re.compile(r"\b(лучш\w*|самы[йяеx]\w*|№\s?1|номер один|лидер\w*|дешевле всех|идеальн\w*)\b", re.I)
PHONE = re.compile(r"(\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}")
URL = re.compile(r"https?://|www\.|\.ru\b|\.com\b", re.I)
PRICE = re.compile(r"(\d[\d\s]*)\s?(?:₽|руб)", re.I)
LABEL = re.compile(r"^(заголовок|текст|уточнение|title|text)\s*\d*\s*[:.)—–-]\s*", re.I)
# calls to action of every kind of business: with salon verbs only, «Попробуйте бесплатно» of an online service
# failed the check and was rewritten into «Напишите в мессенджеры» (docs/EVAL.md §5)
CTA = re.compile(
    r"\b(запиш|записать|позвон|напиш|приход|приезж|закаж|заказ|узна|оставь|звони|бронир|забронир|вызов|подключ|"
    r"попроб|зарегистр|начн|оформ|выбер|получ|запрос|рассчит|присоедин)\w*",
    re.I,
)


class AdCopy(BaseModel):
    titles: list[str] = Field(description="Заголовки до 56 символов")
    texts: list[str] = Field(description="Тексты до 81 символа")


class AdScore(BaseModel):
    score: int = Field(ge=1, le=5)
    issues: list[str]


class Sitelink(BaseModel):
    title: str
    description: str
    url: str


class Extras(BaseModel):
    sitelinks: list[Sitelink] = Field(description="До 4 быстрых ссылок на страницы из списка")
    callouts: list[str] = Field(
        description="Ровно 4 непустых уточнения, каждое до 25 символов: «Стерильные инструменты», «Работаем с 9 до 21»"
    )


@dataclass
class AdResult:
    titles: list[str]
    texts: list[str]
    score: int
    issues: list[str] = field(default_factory=list)
    usage: list[Usage] = field(default_factory=list)
    rules_ok: bool = False


def _rank(result: AdResult) -> tuple:
    return (result.rules_ok, result.score, len(result.titles))


def write_ad(service: dict, profile: dict, llm: LlmClient, writer: str, judge: str) -> AdResult:
    brief = business_brief(profile)
    task = f"Услуга: {service['name']}" + (
        f", цена: {service['price']}" if service.get("price") else ", цена не указана"
    )
    messages = [
        {"role": "system", "content": prompts.load(ADS_PROMPT)},
        {"role": "user", "content": f"{brief}\n\n{task}"},
    ]
    usages, best = [], None
    for _attempt in range(REWRITES + 1):
        try:
            copy = llm.complete_json(writer, messages, AdCopy, temperature=0.7)
        except LlmError:  # an answer off the schema now and then: one bad attempt must not fail the whole step
            continue
        usages.append(copy.usage)
        titles, texts, problems = check(copy.data, service, profile)
        score, judge_issues = 0, []
        if titles and texts:
            try:
                verdict = llm.complete_json(
                    judge,
                    [
                        {"role": "system", "content": prompts.load(JUDGE_PROMPT)},
                        {
                            "role": "user",
                            "content": f"{brief}\n\n{task}\n\nЗаголовки:\n"
                            + "\n".join(titles)
                            + "\n\nТексты:\n"
                            + "\n".join(texts),
                        },
                    ],
                    AdScore,
                )
                usages.append(verdict.usage)
                score, judge_issues = verdict.data.score, verdict.data.issues
            except LlmError:  # no verdict: the rules alone decide this attempt
                usages.append(Usage(0, 0))
                score = MIN_SCORE if not problems else 0
        candidate = AdResult(titles, texts, score, problems + judge_issues)
        candidate.rules_ok = not problems
        # a copy that breaks no rule beats a higher-scored one that does; then the judge; then more variety
        if best is None or _rank(candidate) > _rank(best):
            best = candidate
        if not problems and score >= MIN_SCORE:
            break
        messages = messages + [
            {"role": "assistant", "content": copy.data.model_dump_json()},
            {"role": "user", "content": "Исправь объявление. Замечания:\n- " + "\n- ".join(problems + judge_issues)},
        ]
    if best is None:
        best = AdResult([], [], 0)
    if not best.titles or not best.texts:  # never leave a group without an ad
        best.titles, best.texts = fallback(service, profile)
    best.usage = usages
    return best


def check(copy: AdCopy, service: dict, profile: dict) -> tuple[list[str], list[str], list[str]]:
    """Keeps lines that pass every rule; returns the kept titles, texts and what was wrong with the rest."""
    allowed_prices = {_digits(p) for p in PRICE.findall(service.get("price") or "")}
    problems: list[str] = []

    def ok(line: str, limit: int) -> bool:
        reason = _violation(line, limit, allowed_prices)
        if reason:
            problems.append(f"«{line}»: {reason}")
        return not reason

    titles = list(dict.fromkeys(t for t in map(clean, copy.titles) if ok(t, TITLE_MAX)))[:MAX_TITLES]
    texts = list(dict.fromkeys(t for t in map(clean, copy.texts) if ok(t, TEXT_MAX)))[:MAX_TEXTS]
    if texts and not any(CTA.search(t) for t in texts):
        problems.append("ни в одном тексте нет призыва к действию")
    return titles, texts, problems


def write_extras(profile: dict, pages: list[tuple[str, str]], llm: LlmClient, model: str) -> tuple[Extras, Usage]:
    listing = "\n".join(f"- {url} — {title}" for url, title in pages[:30])
    result = llm.complete_json(
        model,
        [
            {"role": "system", "content": prompts.load(EXTRAS_PROMPT)},
            {"role": "user", "content": f"{business_brief(profile)}\n\nСтраницы сайта:\n{listing}"},
        ],
        Extras,
    )
    known = {url for url, _ in pages}
    sitelinks = [
        Sitelink(
            title=s.title.strip()[:SITELINK_TITLE_MAX].strip("!? "),
            url=s.url,
            description=s.description.strip()[:SITELINK_DESC_MAX],
        )
        for s in result.data.sitelinks
        if s.url in known and s.title.strip()
    ]
    callouts = [
        c for c in map(clean, result.data.callouts) if c and len(c) <= CALLOUT_MAX and not SUPERLATIVES.search(c)
    ]
    callouts = list(dict.fromkeys(callouts + _contact_callouts(profile)))[:4]
    return Extras(sitelinks=_unique_by(sitelinks, "url")[:4], callouts=callouts), result.usage


def clean(line: str) -> str:
    """Models sometimes add Markdown or start a line with stray punctuation; Direct would show it verbatim."""
    line = line.replace("\u2011", "-").replace("\u2010", "-").replace("\u00a0", " ")  # non-breaking variants
    line = re.sub(r"[*_#`|]+", "", line)
    line = re.sub(r"\s+", " ", line).strip()
    line = LABEL.sub("", line).lstrip(".,;:—–- ").strip()
    return line[:1].upper() + line[1:]


def _contact_callouts(profile: dict) -> list[str]:
    """Facts that are true by construction: they come from the site's links, not from the model."""
    contacts = profile.get("contacts") or {}
    messengers = " ".join(contacts.get("messengers") or [])
    return [
        text
        for text, present in [
            ("Онлайн-запись", contacts.get("booking")),
            ("Пишите в Telegram", "t.me/" in messengers or "telegram" in messengers),
            ("Пишите в WhatsApp", "wa.me/" in messengers or "whatsapp" in messengers),
        ]
        if present
    ]


def fallback(service: dict, profile: dict) -> tuple[list[str], list[str]]:
    name = service["name"][:1].upper() + service["name"][1:]
    title = f"{name} {service['price']}" if service.get("price") else name
    city = (profile.get("city") or {}).get("text", "")
    # «в {city}» needs the locative case («в Казань» is wrong); a dash works for any city
    return [title[:TITLE_MAX], f"{name} — {city}"[:TITLE_MAX] if city else name[:TITLE_MAX]], [
        f"{profile.get('name', '')}. Оставьте заявку — ответим и всё расскажем."[:TEXT_MAX]
    ]


def business_brief(profile: dict) -> str:
    def facts(key):
        return "; ".join(f["text"] for f in profile.get(key) or [] if f.get("text"))

    def fact(key):
        return (profile.get(key) or {}).get("text", "")

    contacts = profile.get("contacts") or {}
    ways = [
        name
        for name, present in [
            ("онлайн-запись", contacts.get("booking")),
            ("телефон", contacts.get("phones")),
            ("мессенджеры", contacts.get("messengers")),
        ]
        if present
    ]
    return (
        f"Бизнес: {profile.get('name')}. {fact('activity')}\nГород: {fact('city')}. Адрес: {fact('address')}. "
        f"Как обслуживают: {fact('service_area')}\nПреимущества: {facts('advantages') or 'не указаны'}\n"
        f"Способы связи: {', '.join(ways) or 'не указаны'}"
    )


def owner_violation(line: str, limit: int) -> str:
    """Rules for the owner's own edits: same as for generated copy, but any price is allowed."""
    return _violation(line, limit, {_digits(p) for p in PRICE.findall(line)}, generated=False)


def _violation(line: str, limit: int, allowed_prices: set[str], *, generated: bool = True) -> str:
    if not line:
        return "пустая строка"
    if line.endswith(":") or (generated and len(line.split()) < 2):  # a model's label, not ad copy
        return "это не текст объявления, а подпись или одно слово"
    if len(line) > limit:
        return f"длиннее {limit} символов ({len(line)})"
    if any(len(w) > WORD_MAX for w in line.split()):
        return f"слово длиннее {WORD_MAX} символов"
    if SUPERLATIVES.search(line):
        return "превосходная степень — модерация потребует документы"
    if line.count("!") > 1:
        return "больше одного «!»"
    if any(len(w) > 3 and w.isupper() and w.isalpha() for w in line.split()):
        return "слово заглавными буквами"
    if PHONE.search(line) or URL.search(line):
        return "телефон или адрес сайта в тексте"
    prices = {_digits(p) for p in PRICE.findall(line)}
    if prices - allowed_prices:
        return "цены нет в описании этой услуги"
    return ""


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _unique_by(items: list, attr: str) -> list:
    seen, result = set(), []
    for item in items:
        if getattr(item, attr) not in seen:
            seen.add(getattr(item, attr))
            result.append(item)
    return result
