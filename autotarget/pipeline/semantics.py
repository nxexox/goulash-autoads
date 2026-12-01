"""Steps 3–6: seed phrases → Wordstat tails → rule prefilter → LLM judge (label + service) → negative words →
per-service forecast → selection under the owner's budget.

Clusters are the services from the confirmed profile: one ad group per service keeps ads and prices specific.
"""

import math
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import cache, lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from autotarget import prompts
from autotarget.core.cache import cached
from autotarget.integrations.direct import Forecast, Live4Client
from autotarget.integrations.llm import LlmClient, LlmError, Usage
from autotarget.integrations.wordstat import WordstatClient

SEEDS_PROMPT = "seeds_v1"
JUDGE_PROMPT = "judge_v3"  # v1 → v2: F1 0.87 → 0.93 on the gold set; v3 adds the reason class (docs/EVAL.md)
MAX_SEEDS = 20
MAX_CANDIDATES = 800  # most frequent tails after the prefilter; keeps the judge under ~10 ₽ on Flash
JUDGE_BATCH = 100
JUDGE_PARALLEL = 4  # batches in flight; Flash answers a batch in ~25 s
MIN_COUNT = 10  # monthly shows; rarer tails are covered by broader phrases and autotargeting
MIN_LEARN_CLICKS = 30  # per period: fewer clicks than this and the strategy has nothing to learn from
MIN_GROUP_CLICKS = 10  # monthly; a group with fewer clicks never gathers enough data to learn from
MAX_WORDS = 7  # Direct limit for a keyword
FORECAST_PHRASES = 100  # Live 4 limit
WORDSTAT_TTL = timedelta(days=30)

# information-seeking words: nobody who types them is about to book a service
JUNK_WORDS = {
    "фото",
    "фотки",
    "картинки",
    "видео",
    "идеи",
    "идея",
    "своими",
    "руками",
    "самостоятельно",
    "скачать",
    "бесплатно",
    "бесплатный",
    "вакансии",
    "вакансия",
    "работа",
    "википедия",
    "википедии",
    "реферат",
    "что",
    "такое",
    "как",
    "рисунок",
    "раскраска",
    "аниме",
    "мем",
    "мемы",
    "приснился",
    "сонник",
    "игра",
    "игры",
}
WORD = re.compile(r"[a-zа-яё0-9]+", re.I)


class SeedItem(BaseModel):
    phrase: str
    service: int = Field(description="Номер услуги из списка, начиная с 1")


class Seeds(BaseModel):
    seeds: list[SeedItem]


def _all_required(schema: dict, _model) -> None:
    """AI Studio accepts a JSON schema only when every field is required; parsing still tolerates a missing one."""
    schema["required"] = list(schema["properties"])
    for prop in schema["properties"].values():
        prop.pop("default", None)


class Verdict(BaseModel):
    model_config = ConfigDict(json_schema_extra=_all_required)

    n: int
    l: Literal["r", "p", "i"]  # noqa: E741 — short keys keep the answer small
    s: int
    c: str = ""  # why not show (for «i»): a code from CATEGORIES


class Verdicts(BaseModel):
    items: list[Verdict]


@dataclass(frozen=True)
class Candidate:
    phrase: str
    count: int
    seed: str


@dataclass(frozen=True)
class Judged:
    phrase: str
    count: int
    label: str  # relevant / partial / irrelevant
    service: str | None
    reason: str = ""
    category: str = ""  # why a rejected phrase is junk, CATEGORIES key


@dataclass(frozen=True)
class GroupForecast:
    service: str
    phrases: int
    shows: int
    clicks: int
    budget: Decimal  # monthly, lowest positions
    budget_max: Decimal

    @property
    def clicks_per_ruble(self) -> float:
        return self.clicks / float(self.budget) if self.budget else 0.0


LABELS = {"r": "relevant", "p": "partial", "i": "irrelevant"}
# why a phrase (and the negative words taken from it) is junk — shown to the owner as groups of negative words
CATEGORIES = {
    "info": "Ищут информацию, картинки, советы",
    "diy": "Хотят сделать сами",
    "job": "Работа и обучение профессии",
    "goods": "Товары, которых у вас нет",
    "meaning": "Другой смысл слов",
    "absent": "Услуги, которых у вас нет",
    "geo": "Другие города и регионы",
    "brand": "Конкуренты и чужие бренды",
    "adult": "Взрослый контент",
    "free": "Ищут бесплатно",
    "other": "Другое",
}
PREFILTER_CATEGORY = {"ищут информацию, а не услугу": "info", "модель отказалась оценивать": "adult"}
MISSING = Verdict(n=0, l="i", s=0)  # sentinel: the model skipped the phrase


def services_of(profile: dict) -> list[str]:
    return [s["name"] for s in profile.get("services", []) if s.get("name")]


def generate_seeds(profile: dict, llm: LlmClient, model: str) -> tuple[list[tuple[str, str]], Usage]:
    services = services_of(profile)
    numbered = "\n".join(f"{i}. {name}" for i, name in enumerate(services, 1))
    messages = [
        {"role": "system", "content": prompts.load(SEEDS_PROMPT)},
        {
            "role": "user",
            "content": f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"
            f"\n\nУслуги:\n{numbered}",
        },
    ]
    result = llm.complete_json(model, messages, Seeds)
    seeds, seen = [], set()
    for item in result.data.seeds:
        phrase = normalize(item.phrase)
        if phrase and phrase not in seen and 1 <= item.service <= len(services):
            seen.add(phrase)
            seeds.append((phrase, services[item.service - 1]))
    return seeds[:MAX_SEEDS], result.usage


def expand(seeds: list[tuple[str, str]], regions: list[int], wordstat: WordstatClient) -> list[Candidate]:
    """All tails of every seed in the region; the same phrase from two seeds keeps its first seed.
    Wordstat "associations" drift off topic (а seed «укладки» brings «понятно»), so only those sharing a word
    with the seed are kept."""
    found: dict[str, Candidate] = {}
    for original, _service in seeds:
        for seed in broader(original):  # a niche seed nobody types gets shortened until people search it
            top = cached(
                "wordstat", [seed, sorted(regions)], WORDSTAT_TTL, lambda s=seed: _top_requests(wordstat, s, regions)
            )
            if top["results"]:
                break
        seed_words = words_of(seed)
        related = [a for a in top["associations"] if words_of(a["phrase"]) & seed_words]
        for item in top["results"] + related:
            phrase = normalize(item["phrase"])
            if phrase and phrase not in found:
                found[phrase] = Candidate(phrase, int(item["count"]), seed)
    return sorted(found.values(), key=lambda c: -c.count)


def broader(seed: str) -> list[str]:
    """«прием донатов на стрим telegram» → … → «прием донатов»: drop words from the end, keep at least two."""
    words = seed.split()
    return [" ".join(words[:n]) for n in range(len(words), 1, -1)] or [seed]


def prefilter(candidates: list[Candidate]) -> tuple[list[Candidate], list[Judged]]:
    """Cheap rules before the LLM: too rare, too long, information-seeking."""
    kept, rejected = [], []
    for c in candidates:
        words = words_of(c.phrase)
        reason = (
            "редкий запрос"
            if c.count < MIN_COUNT
            else "слишком длинный"
            if len(words) > MAX_WORDS
            else "ищут информацию, а не услугу"
            if words & JUNK_WORDS
            else ""
        )
        if reason:
            rejected.append(Judged(c.phrase, c.count, "irrelevant", None, reason, PREFILTER_CATEGORY.get(reason, "")))
        else:
            kept.append(c)
    return kept[:MAX_CANDIDATES], rejected


def judge(candidates: list[Candidate], profile: dict, llm: LlmClient, model: str) -> tuple[list[Judged], Usage]:
    services = services_of(profile)
    context = _profile_brief(profile, services)
    batches = [candidates[i : i + JUDGE_BATCH] for i in range(0, len(candidates), JUDGE_BATCH)]

    def ask(batch: list[Candidate]) -> tuple[dict[str, Verdict | None], list[Usage]]:
        """Verdicts by phrase. The model refuses a whole batch over one sensitive phrase («не могу обсуждать эту
        тему») — the same answer every time — so a refused batch is split until the phrase is isolated."""
        listing = "\n".join(f"{i}. {c.phrase}" for i, c in enumerate(batch, 1))
        try:
            result = llm.complete_json(
                model,
                [
                    {"role": "system", "content": prompts.load(JUDGE_PROMPT)},
                    {"role": "user", "content": f"{context}\n\nЗапросы:\n{listing}"},
                ],
                Verdicts,
            )
        except LlmError:
            if len(batch) == 1:
                return {batch[0].phrase: None}, []
            half = len(batch) // 2
            left, right = ask(batch[:half]), ask(batch[half:])
            return {**left[0], **right[0]}, left[1] + right[1]
        verdicts = {v.n: v for v in result.data.items}
        return {c.phrase: verdicts.get(i, MISSING) for i, c in enumerate(batch, 1)}, [result.usage]

    with ThreadPoolExecutor(JUDGE_PARALLEL) as pool:
        answers = list(pool.map(ask, batches))

    judged, usages = [], []
    for batch, (verdicts, used) in zip(batches, answers, strict=True):
        usages.extend(used)
        for c in batch:
            v = verdicts.get(c.phrase, MISSING)
            if v is None:  # the model refused this very phrase: sensitive topics are not ours to advertise on
                judged.append(Judged(c.phrase, c.count, "irrelevant", None, "модель отказалась оценивать", "adult"))
                continue
            if v is MISSING:  # a skipped answer is not a reason to spend money on the phrase
                judged.append(Judged(c.phrase, c.count, "irrelevant", None, "нет оценки"))
                continue
            service = services[v.s - 1] if 1 <= v.s <= len(services) else None
            label = LABELS[v.l] if service or v.l == "i" else "irrelevant"
            category = (v.c if v.c in CATEGORIES else "other") if label == "irrelevant" else ""
            judged.append(Judged(c.phrase, c.count, label, service, category=category))
    return judged, _sum(usages)


MIN_NEGATIVE_PHRASES = 2
# words that make a query more commercial, or pure grammar: never negative, whatever the sample says
NEVER_NEGATIVE = {
    "цена", "цены", "стоимость", "сколько", "стоит", "прайс", "недорого", "дешево", "купить", "заказать", "заказ",
    "записаться", "запись", "рядом", "ключ", "под", "для", "через", "как", "что", "где", "кто", "это", "или", "при",
    "без", "все", "его", "она", "они", "можно", "нужно", "лучше", "срочно", "круглосуточно", "дом", "дому",
    "услуги", "услуга", "мастер", "компания", "фирма", "студия", "салон", "сервис", "центр", "онлайн", "интернет",
    "москва", "москве", "спб", "отзывы", "адрес", "телефон", "сайт", "официальный", "район", "метро", "улица",
}  # fmt: skip


def negative_words(
    judged: list[Judged],
    profile: dict | None = None,
    *,
    limit: int = 100,
    min_count: int = MIN_COUNT,
    min_phrases: int = MIN_NEGATIVE_PHRASES,
) -> list[str]:
    """Words of rejected phrases that should block future queries too. Direct excludes every form of a negative
    word, so a word is skipped if any form of it (same stem) appears in a phrase we keep. On new queries the plain
    «seen only in rejected phrases» rule killed 6% of good ones («стоимость», «под ключ», «кухонь»); so a word must
    also occur in at least two rejected phrases, must not be commercial or grammatical, and must not be a word of
    the business's own services (held-out: 6.4% → 0.9% good queries killed, docs/EVAL.md)."""
    own = set()
    for text in services_of(profile or {}) + [((profile or {}).get("activity") or {}).get("text", "")]:
        own |= {_stem(w) for w in words_of(text or "")} | {_lemma(w) for w in words_of(text or "")}
    good_words = [w for j in judged if j.label != "irrelevant" for w in words_of(j.phrase)]
    # the crude stem alone missed «стрим» against «стрима» (стр / стри) and the daily loop blocked the business's
    # main queries in the simulator; Direct excludes every form, so the lemma protects too
    good_stems = {_stem(w) for w in good_words} | {_lemma(w) for w in good_words}
    phrases: dict[str, set] = defaultdict(set)
    waste: Counter[str] = Counter()
    for j in judged:
        if j.label != "irrelevant" or j.reason == "редкий запрос":
            continue
        for w in words_of(j.phrase):
            stem, lemma = _stem(w), _lemma(w)
            if (
                stem in good_stems
                or stem in own
                or lemma in good_stems
                or lemma in own
                or w in NEVER_NEGATIVE
                or len(w) < 3
                or w.isdigit()
            ):
                continue
            phrases[w].add(j.phrase)
            waste[w] += j.count
    return [w for w, count in waste.most_common() if len(phrases[w]) >= min_phrases and count >= min_count][:limit]


def explain_negatives(words: list[str], judged: list[Judged], examples: int = 2) -> dict[str, tuple[str, list[str]]]:
    """Per negative word: the category of the junk it blocks (by traffic) and the most frequent phrases with it."""
    result = {}
    for word in words:
        hits = sorted(
            (j for j in judged if j.label == "irrelevant" and word in words_of(j.phrase)), key=lambda j: -j.count
        )
        weight: Counter[str] = Counter()
        for j in hits:
            weight[j.category or "other"] += max(j.count, 1)
        category = weight.most_common(1)[0][0] if weight else "other"
        result[word] = (category, [j.phrase for j in hits[:examples]])
    return result


def groups(judged: list[Judged], negatives: list[str]) -> dict[str, list[Judged]]:
    """Relevant phrases by service. A phrase containing a negative word (any form) is dropped: Direct would
    never show it and rejects such a keyword together with the negative word."""
    blocked = {_stem(w) for w in negatives} | {_lemma(w) for w in negatives}
    by_service: dict[str, list[Judged]] = defaultdict(list)
    for j in judged:
        forms = {_stem(w) for w in words_of(j.phrase)} | {_lemma(w) for w in words_of(j.phrase)}
        if j.label == "relevant" and j.service and not forms & blocked:
            by_service[j.service].append(j)
    return {s: sorted(items, key=lambda j: -j.count) for s, items in by_service.items()}


def forecast_groups(by_service: dict[str, list[Judged]], regions: list[int], live4: Live4Client) -> list[GroupForecast]:
    """Phrases of a group already exclude negative words (see groups), so they go to the forecast as is."""
    result = []
    for service, items in by_service.items():
        f: Forecast = live4.forecast([j.phrase for j in items[:FORECAST_PHRASES]], regions)
        result.append(GroupForecast(service, len(items), f.shows, f.clicks, f.budget_min, f.budget_max))
    return result


@dataclass(frozen=True)
class Selection:
    selected: list[str]
    reserve: dict[str, str]  # service -> why it is not advertised
    recommended: Decimal  # budget that covers every viable group for the period
    allocation: dict[str, Decimal] = field(default_factory=dict)  # selected service -> its share of the budget
    clicks: dict[str, int] = field(default_factory=dict)  # selected service -> clicks that share buys


def select(
    forecasts: list[GroupForecast],
    budget: Decimal,
    days: int,
    excluded: set[str] = frozenset(),
    included: set[str] = frozenset(),
    priorities: dict[str, str] | None = None,
) -> Selection:
    """Groups with the cheapest clicks first while the budget covers them. A group that would get less than a
    third of its demand, or has too few clicks to learn from, stays in reserve with the reason. The best viable
    group is always taken, however small the budget: the owner's limit is the owner's choice, an empty campaign
    is not (the screen says how few clicks it buys). Each selected group gets its share of the budget, the shares
    sum to at most the budget. Groups the owner added (`included`) go first and are taken whatever their demand."""
    scale = Decimal(days) / Decimal(30)
    # the owner's «важнее» services get money first, «меньше» — what is left
    rank = {"high": 0, "low": 2}
    priorities = priorities or {}
    ranked = sorted(
        forecasts,
        key=lambda g: (g.service not in included, rank.get(priorities.get(g.service, ""), 1), -g.clicks_per_ruble),
    )
    selected, reserve, left, recommended = [], {}, budget, Decimal(0)
    allocation, clicks = {}, {}
    for g in ranked:
        need = g.budget * scale
        if g.service in excluded:
            reserve[g.service] = "выключено вами"
        elif g.clicks < MIN_GROUP_CLICKS and g.service not in included:
            reserve[g.service] = "мало запросов"
        elif left >= need / 3 or not any(x not in included for x in selected) or (g.service in included and left > 0):
            # the best viable group is ours to take even when the owner added others: adding one must not drop it
            selected.append(g.service)
            reserve.pop(g.service, None)
            allocation[g.service] = min(left, need).quantize(Decimal("1"))
            clicks[g.service] = int(float(allocation[g.service]) * g.clicks_per_ruble)
            left -= min(left, need)
            recommended += need
        else:
            reserve[g.service] = "не хватает бюджета"
            recommended += need
    return Selection(selected, reserve, recommended.quantize(Decimal("1"), rounding="ROUND_UP"), allocation, clicks)


def normalize(phrase: str) -> str:
    return " ".join(WORD.findall(phrase.lower().replace("ё", "е")))


def words_of(phrase: str) -> set[str]:
    return set(WORD.findall(phrase.lower()))


def round_budget(value: Decimal) -> Decimal:
    """Budget suggestions in round numbers people choose: 1 000 ₽ steps up to 50 000, then 5 000."""
    step = 1000 if value <= 50_000 else 5000
    return Decimal(math.ceil(float(value) / step) * step)


@cache
def _morph():
    import pymorphy3

    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=50_000)
def _lemma(word: str) -> str:
    """The dictionary form, «=» marks it so it never equals a crude stem by accident."""
    return "=" + _morph().parse(word.lower().replace("ё", "е"))[0].normal_form.replace("ё", "е")


def _stem(word: str) -> str:
    """Crude Russian stem: forms share the beginning (укладка/укладку, какой/какую). Short words keep 3 letters."""
    return word[: max(3, min(5, len(word) - 2))]


def _top_requests(wordstat: WordstatClient, seed: str, regions: list[int]) -> dict:
    top = wordstat.top_requests(seed, regions)
    return {"results": [asdict(r) for r in top.results], "associations": [asdict(a) for a in top.associations]}


def _profile_brief(profile: dict, services: list[str]) -> str:
    def texts(key):
        return "; ".join(f["text"] for f in profile.get(key) or [] if f.get("text"))

    numbered = "\n".join(f"{i}. {name}" for i, name in enumerate(services, 1))
    city = (profile.get("city") or {}).get("text", "")
    return (
        f"Бизнес: {profile.get('name')}, город: {city}.\nЧем занимается: "
        f"{(profile.get('activity') or {}).get('text', '')}\nУслуги:\n{numbered}\n"
        f"Чего бизнес не делает: {texts('not_offered') or 'не указано'}\n"
        f"Где работает: {(profile.get('service_area') or {}).get('text') or 'не указано'}"
    )


def _sum(usages: list[Usage]) -> Usage:
    return Usage(sum(u.input_tokens for u in usages), sum(u.output_tokens for u in usages))


MAX_KEYWORDS_PER_GROUP = 200  # Direct limit (Clients.get KEYWORDS_TOTAL_PER_ADGROUP)


def final_keywords(by_service: dict[str, list[str]], direct) -> dict[str, list[str]]:
    """Direct's deduplication across the whole campaign: merges duplicates and adds cross-negatives so groups do
    not compete for the same query («маникюр» gets «-покрытием» when «маникюр с покрытием» is its own phrase)."""
    owner = {}
    for service, phrases in by_service.items():
        for phrase in phrases[:MAX_KEYWORDS_PER_GROUP]:
            owner.setdefault(phrase, service)
    if not owner:
        return {}
    result = direct.call(
        "keywordsresearch", "deduplicate", {"Keywords": [{"Keyword": p} for p in owner]}, version="v501"
    ).result
    final: dict[str, list[str]] = {service: [] for service in by_service}
    for item in result.get("Add", []):
        keyword = item["Keyword"]
        service = owner.get(keyword.split(" -")[0].strip())
        if service:
            final[service].append(keyword)
    return final
