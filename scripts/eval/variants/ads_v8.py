"""Round 6: the ad written line by line. Code plans the ad (main query, price, this service's facts, call to
action) and binds every line to ONE fact; one small call per line asks for 3 variants built on that fact only;
code filters them (length, numbers only from that fact, no filler or superlatives, no near-duplicates); the
assembled ad goes through the fact checker once and flagged lines are swapped for the next good variant.
Why: in one big call the model mixed facts up (a condition lost, one service's promise moved to another) —
29% of v5 ads; a line written from a single fact cannot borrow another one. Sources of the method: the MIT
marketing skills «ad-creative» / «copywriting» (angles first, several candidates per line, swap test) and
Google's responsive search ad advice (keyword in titles, every line readable on its own).
"""

import re
import threading

from pydantic import BaseModel

from autotarget.pipeline import ads, semantics
from variants import ads_v3, ads_v4, ads_v5, ads_v7

TITLE_MAX, TEXT_MAX = 56, 81
SPEND_CAP_RUB = 25.0  # dev run: 12 tasks (~1.5 ₽ each); the user approved ~20 ₽
_spent, _lock = [0.0], threading.Lock()
DEBUG = False
SUPERLATIVE = re.compile(r"\b(лучш\w*|самы\w*|№\s*1|лидер\w*|идеальн\w*|уникальн\w*)\b", re.I)
CTA = {
    "клиент приходит сам": (
        "«Запишитесь онлайн», «Запишитесь на …» (на приём, замер, пробное занятие — что подходит этой услуге), "
        "«Оставьте заявку»"
    ),
    "мастер выезжает к клиенту": "«Вызовите мастера», «Оставьте заявку», «Позвоните»",
    "онлайн-сервис": "«Попробуйте», «Подключите», «Зарегистрируйтесь»",
    "магазин с доставкой": "«Закажите с доставкой», «Оформите заказ»",
    "b2b": "«Запросите расчёт», «Получите прайс», «Оставьте заявку»",
}
LINE_PROMPT = """Ты пишешь ОДНУ строку поискового объявления Яндекс Директа для малого бизнеса. Человек только что ввёл
запрос в поиске; строка должна сразу отвечать ему и читаться сама по себе (Яндекс сам комбинирует заголовки и тексты).

Дай ровно 3 разных варианта строки в поле `variants`.

Правила:
1. Длина — не больше {limit} символов вместе с пробелами. Короче — лучше.
2. Используй ТОЛЬКО факт из задания. Его цифры, условия и ограничения передай точно: «скидка 15% на первое посещение»
   нельзя сократить до «скидка 15%», «от 14 дней» — нельзя превращать в «за 14 дней». Других цифр, обещаний и
   характеристик не добавляй («опытные мастера», «быстро», «уютно» — нельзя, если этого нет в факте).
3. Пиши как человек: естественная фраза, слова запроса в нужной форме («Вызов сантехника на дом», а не «Сантехник
   вызов на дом»), город в нужном падеже. Без превосходных степеней («лучший», «самый», «№1»), без КАПСА,
   телефонов, ссылок, кавычек вокруг всей строки. В заголовке нет «!».
4. Тест на подмену: если строка подошла бы любому конкуренту без изменений — она слабая, добавь конкретику из факта.
5. Без воды: не пиши «качественно», «профессионально», «комфортно», «удобно», «с использованием», «предоставляем».

Пример. Задание: заголовок, запрос «вызов сантехника», факт «приезд мастера за 1 час».
Хорошо: «Вызов сантехника — приедем за 1 час», «Сантехник на дом за 1 час». Плохо: «Лучшие сантехники быстро!»
(выдумка, превосходная степень, «!»), «Сантехник вызов за час» (корявый порядок слов)."""


class Variants(BaseModel):
    variants: list[str]


def plan(task: dict, profile: dict, facts: list[tuple[str, str]]) -> list[dict]:
    """Nine slots, each bound to one fact (or none). Own facts of the service go first, then the business's."""
    s = task["service"]
    query = (task["queries"] or [s["name"]])[0]
    price = next((t for label, t in facts if label == "цена этой услуги"), "")
    rest = [t for label, t in facts if label not in ("цена этой услуги", "адрес")]
    city = (profile.get("city") or {}).get("text", "")
    where = city or (profile.get("service_area") or {}).get("text", "")
    pool = rest or [price or where or s["name"]]
    pick = lambda i: pool[i % len(pool)]  # noqa: E731
    mode = ads_v3.mode(profile)
    cta = next((v for k, v in CTA.items() if k in mode.lower()), CTA["клиент приходит сам"])
    activity = f"{profile.get('name', '')} {(profile.get('activity') or {}).get('text', '')}".lower()
    if re.search(
        r"хостел|гостиниц|отел|апартамент|база отдыха", activity
    ):  # «Забронируйте» only where one books a stay
        cta = "«Забронируйте», «Забронируйте онлайн»"
    t = "заголовок"
    return [
        {"kind": t, "aim": "суть запроса естественной фразой + цена", "fact": price or s["name"], "query": True},
        {
            "kind": t,
            "aim": "услуга + где или в каком формате (город в нужном падеже)",
            "fact": where or s["name"],
            "query": True,
        },
        {"kind": t, "aim": "услуга + это конкретное преимущество", "fact": pick(0)},
        {"kind": t, "aim": "услуга + это преимущество или условие", "fact": pick(1)},
        {"kind": t, "aim": f"короткий призыв с выгодой из факта; призыв: {cta}", "fact": pick(2)},
        {"kind": t, "aim": "ещё один способ сказать о главной услуге, иначе чем остальные", "fact": price or pick(0)},
        {"kind": "текст", "aim": f"связная фраза с фактом и призывом в конце; призыв: {cta}", "fact": pick(0)},
        {"kind": "текст", "aim": f"связная фраза с фактом и призывом в конце; призыв: {cta}", "fact": pick(1)},
        {"kind": "текст", "aim": f"цена или условия + призыв; призыв: {cta}", "fact": price or pick(2)},
    ], query


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text.replace(" ", "").replace(" ", "")))


UNIT = re.compile(r"₽\s*(?:/|за)\s*([а-яa-z²]+)", re.I)


def good(line: str, slot: dict, city: str, task: dict, query: str = "") -> str:
    """Why a variant is rejected ('' — fine)."""
    limit = TITLE_MAX if slot["kind"] == "заголовок" else TEXT_MAX
    allowed = _numbers(slot["fact"]) | _numbers(task["service"].get("price") or "")
    if not line or len(line) > limit:
        return "длина"
    if _numbers(line) - allowed:
        return "цифра не из факта"
    if SUPERLATIVE.search(line) or ads_v5.FILLER.search(line):
        return "вода или превосходная степень"
    if slot["kind"] == "заголовок" and "!" in line:
        return "«!» в заголовке"
    if line.isupper() or re.search(r"\+7|8\s?\(?\d{3}|https?://|www\.", line):
        return "капс, телефон или ссылка"
    stems = [semantics._stem(w) for w in semantics.words_of(line) if len(w) > 2]  # noqa: SLF001
    if len(stems) != len(set(stems)):
        return "повтор слова"
    if slot.get("query") and query:
        wanted = {semantics._stem(w) for w in semantics.words_of(query) if len(w) > 2}  # noqa: SLF001
        if wanted and not wanted & set(stems):
            return f"нет слов запроса «{query}»"
    unit = UNIT.search(slot["fact"])
    if unit and _numbers(slot["fact"]) & _numbers(line) and unit.group(1)[:2].lower() not in line.lower():
        return f"у цены потеряна единица «{unit.group(0)}»"
    return ""


def tidy(line: str) -> str:
    """Spaces, quotes around the whole line dropped, an unclosed «…» closed or dropped."""
    line = re.sub(r"\s+", " ", line).strip().strip("\"'")
    if line.startswith("«") and line.endswith("»") and line.count("«") == 1:
        line = line[1:-1]
    if line.count("«") > line.count("»"):
        line = line.replace("«", "", line.count("«") - line.count("»"))
    elif line.count("»") > line.count("«"):
        line = line[::-1].replace("»", "", line.count("»") - line.count("«"))[::-1]
    return line


def write(task: dict, profile: dict, llm, writer: str, judge: str):
    from common import cost

    if _spent[0] >= SPEND_CAP_RUB:
        raise RuntimeError(f"spend cap {SPEND_CAP_RUB} ₽ reached")
    result = _write(task, profile, llm, writer, judge)
    with _lock:
        _spent[0] += sum(cost(writer, u) for u in result.usage)
    return result


def _write(task: dict, profile: dict, llm, writer: str, judge: str):
    facts, usage = ads_v7.short_forms(ads_v7.numbered(task, profile), llm)
    usages = list(usage)
    slots, query = plan(task, profile, facts)
    city = ((profile.get("city") or {}).get("text") or "").strip()
    business = f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"
    buyers = "; ".join(a["text"] for a in profile.get("audience") or [] if a.get("text")) or "не указаны"
    candidates = []  # per slot: good variants in model order

    def ask(slot, feedback=""):
        limit = TITLE_MAX if slot["kind"] == "заголовок" else TEXT_MAX
        user = (
            f"{business}\nКто покупает: {buyers}\nУслуга: {task['service']['name']}"
            + (f"\nГород: {city}" if city else "")
            + f"\n\nЗадание: {slot['kind']} (до {limit} символов). Главный запрос: «{query}»"
            + (" — его слова обязательно в строке" if slot.get("query") else "")
            + f".\nЧто сказать: {slot['aim']}.\nФакт: {slot['fact']}"
            + (f"\n\nПрошлые варианты отклонены: {feedback}. Исправь это." if feedback else "")
        )
        messages = [{"role": "system", "content": LINE_PROMPT.format(limit=limit)}, {"role": "user", "content": user}]
        try:
            r = llm.complete_json(writer, messages, Variants, temperature=0.7)
        except ads.LlmError:
            return [], ["модель не ответила"]
        usages.append(r.usage)
        lines = [ads_v4.fix_city_case(tidy(v), city) for v in r.data.variants]
        reasons = [f"«{v}» — {good(v, slot, city, task, query)}" for v in lines if good(v, slot, city, task, query)]
        return [v for v in lines if not good(v, slot, city, task, query)], reasons

    for slot in slots:
        found, reasons = ask(slot)
        if not found:  # one more try with the reasons, so the ad keeps enough lines
            found, _ = ask(slot, "; ".join(reasons[:3]))
        candidates.append(found)
    common = {semantics._stem(w) for w in semantics.words_of(f"{query} {task['service']['name']}") if len(w) > 2}  # noqa: SLF001
    titles, texts = _assemble(slots, candidates, common=common)
    flagged, check_usage = _check(titles + texts, facts, profile, task, llm, judge)
    usages += check_usage
    if flagged:  # swap a flagged line for the next good variant of its slot, or drop a title
        titles, texts = _assemble(slots, candidates, skip=flagged, common=common)
    res = ads.AdResult(titles[:6], texts[:3], 5 if titles and texts else 0, sorted(flagged))
    res.rules_ok = bool(titles and texts) and not flagged
    if not res.titles or not res.texts:
        res.titles, res.texts = ads.fallback(task["service"], profile)
    res.usage = usages
    return res


def _assemble(slots, candidates, skip=frozenset(), common=frozenset()):
    """One variant per slot; near-duplicates are compared without the query's words (every line has them)."""
    titles, texts, seen = [], [], []
    for slot, options in zip(slots, candidates, strict=True):
        for line in options:
            if line in skip:
                continue
            stems = {semantics._stem(w) for w in semantics.words_of(line) if len(w) > 2} - common  # noqa: SLF001
            if any(len(stems & s) >= 0.8 * min(len(stems), len(s)) for s in seen if s):
                continue  # near-duplicate of a chosen line
            seen.append(stems)
            (titles if slot["kind"] == "заголовок" else texts).append(line)
            break
    return titles, texts


class _Claim(BaseModel):
    line: str
    claim: str
    fact: str
    ok: bool
    problem: str


class _Verdict(BaseModel):
    claims: list[_Claim]
    ok: bool


def _check(lines, facts, profile, task, llm, judge):
    """The round 5 fact checker (scripts/eval/fact_checker_eval.py prompt): which lines distort a fact."""
    from fact_checker_eval_prompt import PROMPT

    contacts = profile.get("contacts") or {}
    ways = [
        n
        for n, k in (("онлайн-запись", "booking"), ("телефон", "phones"), ("мессенджеры", "messengers"))
        if contacts.get(k)
    ]
    every = [a["text"] for a in profile.get("advantages") or [] if a.get("text")]
    fact_lines = (
        [f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}"]
        + [f"{label}: {text}" for label, text in facts]
        + [f"Другое преимущество бизнеса (только для услуг, к которым относится): {a}" for a in every]
        + ([f"Способы связи: {', '.join(ways)}"] if ways else [])
    )
    user = (
        "Факты:\n" + "\n".join(f"- {f}" for f in fact_lines) + "\n\nОбъявление:\n" + "\n".join(f"- {x}" for x in lines)
    )
    try:
        r = llm.complete_json(
            judge, [{"role": "system", "content": PROMPT}, {"role": "user", "content": user}], _Verdict
        )
    except ads.LlmError:
        return set(), []
    return {c.line.strip() for c in r.data.claims if not c.ok and c.line.strip() in lines}, [r.usage]
