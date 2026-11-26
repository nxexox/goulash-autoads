# ruff: noqa: E501 — an experiment script: long prompt strings read better unbroken
"""Round 13, «v11 cheap»: the industry scheme without paid ranking (docs/EVAL.md; research 25.11).

1. Qwen writes a pool in ONE call: 16 titles (several per angle) and 8 texts.
2. Code drops bad lines (length, numbers only from the facts, filler, superlatives, «!» in titles, a repeated word),
   LanguageTool drops lines with errors (local, free).
3. Diversity by meaning: Yandex embeddings (text-search-query), greedy MMR — relevance to the main query minus
   similarity to the lines already taken; near-duplicates (cosine > 0.92) never go together. The free probe
   (scripts/eval/ml_probe.py) showed embedding similarity tracks the graders' «distinct» (AUC 0.78).
4. One Qwen check (ad_check_v1, facts AND language) over the 8 best titles and 5 best texts; flagged lines are
   replaced by the next in MMR order. Kept: 5 titles, 3 texts.
Cost target: ~1 ₽ an ad (v9mix on the holdout: 3.9 ₽).
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from django.conf import settings
from pydantic import BaseModel

from autotarget.pipeline import ad_mix, ads

SPEND_CAP_RUB = 30.0  # 15 holdout tasks, ~1 ₽ each; the user approved ~20–30 ₽
TITLE_MAX, TEXT_MAX = 56, 81
KEEP_TITLES, KEEP_TEXTS = 5, 3
CHECK_TITLES, CHECK_TEXTS = 14, 8
NEAR_DUP = 0.92
_spent, _lock = [0.0], threading.Lock()
_emb_cache: dict[str, list[float]] = {}


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


PROMPT = """Ты опытный маркетолог и пишешь строки для поискового объявления Яндекса. Их увидят люди, которые только что
ввели один из главных запросов группы. Директ сам собирает показ из одного заголовка и одного текста, поэтому каждая
строка читается отдельно и должна быть понятна сама по себе.

Дай пул вариантов, из которого потом выберут лучшие:
- `titles` — 16 заголовков, каждый до 56 символов. По 3 варианта на каждый угол, углы:
  1) суть главного запроса естественной фразой + цена услуги, если она есть;
  2) услуга + город в правильном падеже («в Москве», «в Казани») или формат («онлайн», «с доставкой», «выезд на дом»),
     только если это верно для бизнеса;
  3) услуга + конкретное преимущество из фактов;
  4) услуга + другое преимущество или условие из фактов;
  5) короткий призыв с выгодой из фактов;
  и ещё 1 свободный вариант. Варианты одного угла — РАЗНЫЕ формулировки, а не перестановка слов.
- `texts` — 8 текстов, каждый до 81 символа (это 9–11 слов, две короткие фразы): факт и призыв в конце. Тексты должны
  говорить о разном: цена, условия, преимущества, формат работы.

Призыв выбирай по тому, как бизнес работает с клиентом:
- клиент приходит сам: «Запишитесь онлайн», «Запишитесь на приём / пробный урок / тренировку» — что подходит именно
  этой услуге; «Забронируйте» — только жильё;
- мастер выезжает к клиенту: «Вызовите мастера», «Оставьте заявку», «Позвоните»;
- онлайн-сервис: «Попробуйте», «Подключите», «Зарегистрируйтесь» — только если это следует из фактов;
- магазин с доставкой: «Закажите с доставкой», «Оформите заказ»;
- B2B: «Запросите расчёт», «Получите прайс», «Оставьте заявку».

Строго:
1. Только факты из раздела «Факты». Никаких других цифр, цен, сроков, скидок, гарантий, «опытных мастеров».
   Цена — только цена этой услуги, дословно. Факт передавай точно: «от 14 дней» ≠ «за 14 дней».
2. Факт «о бизнесе в целом» используй, только если он правда относится к этой услуге (лаборатория не относится к
   УЗИ, гарантия на ремонт не относится к прочистке). Сомневаешься — не используй.
3. Пиши как человек говорит: «Вызов сантехника на дом», а не «Сантехник вызов на дом». Без канцелярита и воды
   («комфортно», «удобно», «качественно», «профессионально», «с использованием», «осуществляем», «предоставляем»),
   без тавтологий, одно слово — не больше раза в строке.
4. Без превосходных степеней («лучший», «самый», «№1»), без «!» в заголовках, без КАПСА, телефонов, ссылок, улицы
   и номера дома (адрес покажет визитка), без Markdown и подписей строк.
5. Обращайся к тому, кто покупает (раздел «Клиенты»).
6. Слабое преимущество, которое подошло бы любому конкуренту («проверенные сотрудники», «индивидуальный подход»),
   хуже конкретного факта с цифрой или условием.

## Ответ
JSON: {"titles": ["…", …16 строк], "texts": ["…", …8 строк]}. Только строки объявления, без пояснений."""


class Pool(BaseModel):
    titles: list[str]
    texts: list[str]


def _embed(text: str) -> list[float]:
    if text not in _emb_cache:
        body = {"modelUri": f"emb://{settings.AI_STUDIO_FOLDER_ID}/text-search-query/latest", "text": text}
        headers = {"Authorization": f"Api-Key {settings.AI_STUDIO_API_KEY}"}
        for i in range(6):
            r = httpx.post(
                "https://llm.api.cloud.yandex.net/foundationModels/v1/textEmbedding",
                json=body,
                headers=headers,
                timeout=20,
            )
            if r.status_code != 429:
                break
            time.sleep(1 + i)
        r.raise_for_status()
        v = r.json()["embedding"]
        n = dot(v, v) ** 0.5 or 1
        _emb_cache[text] = [x / n for x in v]
    return _emb_cache[text]


def _embed_all(lines: list[str]) -> list[list[float]]:
    with ThreadPoolExecutor(4) as ex:
        return list(ex.map(_embed, lines))


def shorten(line: str, limit: int) -> str:
    """A too long text loses its middle sentences: the first (the fact) and the last (the call) stay."""
    parts = [x.strip() for x in line.replace("!", "!|").replace(".", ".|").split("|") if x.strip()]
    while len(" ".join(parts)) > limit and len(parts) > 2:
        parts.pop(-2)
    return " ".join(parts)


def line_problem(line: str, kind: str, allowed: set[str]) -> str:
    """'' — the line passes the code rules."""
    limit = TITLE_MAX if kind == "title" else TEXT_MAX
    if not line or len(line) > limit:
        return "длина"
    if ad_mix._numbers(line) - allowed:  # noqa: SLF001
        return "число не из фактов"
    if ad_mix.FILLER.search(line) or ads_v8_superlative(line):
        return "вода или превосходная степень"
    if kind == "title" and "!" in line:
        return "«!» в заголовке"
    if line.isupper() or any(s in line for s in ("http", "www.", "+7")):
        return "капс, ссылка или телефон"
    stems = ad_mix._stems(line)  # noqa: SLF001
    if len(stems) != len(set(stems)):
        return "повтор слова"
    return ""


def ads_v8_superlative(line: str) -> bool:
    from variants.ads_v8 import SUPERLATIVE

    return bool(SUPERLATIVE.search(line))


def mmr(
    lines: list[str], vecs: list[list[float]], query_vec: list[float], k: int, must: set[str] = frozenset()
) -> list[str]:
    """Greedy: the first line is the most relevant one that has the query's words; then relevance minus similarity
    to the taken lines; a near-duplicate of a taken line is never taken."""
    if not lines:
        return []
    rel = [dot(v, query_vec) for v in vecs]
    order: list[int] = []
    first = [i for i, line in enumerate(lines) if not must or must & set(ad_mix._stems(line))]  # noqa: SLF001
    order.append(max(first or range(len(lines)), key=lambda i: rel[i]))
    while len(order) < min(k, len(lines)):
        best, best_score = None, -9.0
        for i in range(len(lines)):
            if i in order:
                continue
            sim = max(dot(vecs[i], vecs[j]) for j in order)
            if sim > NEAR_DUP:
                continue
            score = 0.4 * rel[i] - 0.6 * sim
            if score > best_score:
                best, best_score = i, score
        if best is None:
            break
        order.append(best)
    return [lines[i] for i in order]


def write(task: dict, profile: dict, llm, writer: str, judge: str):
    from common import cost

    if _spent[0] >= SPEND_CAP_RUB:
        raise RuntimeError(f"spend cap {SPEND_CAP_RUB} ₽ reached")
    result = _write(task, profile, llm, writer, judge)
    with _lock:
        _spent[0] += sum(cost(writer, u) for u in result.usage)
    return result


def _write(task: dict, profile: dict, llm, writer: str, judge: str):
    service, queries = task["service"], task.get("queries") or []
    city = ((profile.get("city") or {}).get("text") or "").strip()
    usages = []
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": ad_mix.task_text(service, profile, queries)},
    ]
    pool = None
    for _ in range(3):
        try:
            r = llm.complete_json(writer, messages, Pool, temperature=0.7)
        except ads.LlmError:
            continue
        usages.append(r.usage)
        if pool is None or len(r.data.titles) + len(r.data.texts) > len(pool.titles) + len(pool.texts):
            pool = r.data
        if len(pool.titles) >= 8 and len(pool.texts) >= 4:
            break
    if pool is None or len(pool.titles) < 3 or len(pool.texts) < 2:
        res = ads.AdResult(*ads.fallback(service, profile), 0)
        res.usage = usages
        return res

    allowed = ad_mix._numbers(" ".join(ad_mix.facts(service, profile)))  # noqa: SLF001
    issues: list[str] = []
    kept = {}
    for kind, lines in (("title", pool.titles), ("text", pool.texts)):
        seen, ok = set(), []
        for raw in lines:
            line = ad_mix.fix_city_case(" ".join(raw.split()).strip("\"'"), city)
            if kind == "text" and len(line) > TEXT_MAX:
                line = shorten(line, TEXT_MAX)
            if line.lower() in seen:
                continue
            seen.add(line.lower())
            why = line_problem(line, kind, allowed)
            if not why and settings.LANGUAGETOOL_URL:
                errs = ad_mix.language_errors([line], settings.LANGUAGETOOL_URL)
                why = "LanguageTool" if errs else ""
            if why:
                issues.append(f"«{line}»: {why}")
            else:
                ok.append(line)
        kept[kind] = ok

    query = (queries or [service["name"]])[0]
    qv = _embed(query)
    must = set(ad_mix._stems(query))  # noqa: SLF001
    titles = mmr(kept["title"], _embed_all(kept["title"]), qv, CHECK_TITLES, must) if kept["title"] else []
    texts = mmr(kept["text"], _embed_all(kept["text"]), qv, CHECK_TEXTS) if kept["text"] else []

    flagged: set[str] = set()
    if titles and texts:
        # the group's queries are how people name the service: «коррекция бровей» for «оформление бровей» is no lie
        named = [f"Так эту услугу ищут (эти слова можно использовать как её название): {', '.join(queries[:5])}"]
        picker = ad_mix.Picker(
            llm,
            ad_mix.AdModels(writer, checker=judge, check_language=True),
            ad_mix.checker_facts(service, profile) + (named if queries else []),
        )
        marked = picker._marked(ads.AdResult(titles, texts, 0))  # noqa: SLF001
        usages.extend(picker.usages)
        flagged = marked or set()
    final_t = [t for t in titles if t not in flagged][:KEEP_TITLES]
    final_x = [t for t in texts if t not in flagged][:KEEP_TEXTS]
    if not final_t or not final_x:  # the checker took everything: keep the unchecked best rather than a template
        final_t, final_x = final_t or titles[:KEEP_TITLES], final_x or texts[:KEEP_TEXTS]
    res = ads.AdResult(
        final_t, final_x, 5 if not flagged else 4, issues + [f"проверка: «{x}»" for x in sorted(flagged)]
    )
    res.rules_ok = bool(final_t and final_x)
    if not res.titles or not res.texts:
        res.titles, res.texts = ads.fallback(service, profile)
    res.usage = usages
    return res
