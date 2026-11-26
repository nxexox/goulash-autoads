"""Round 5: v5 + facts with numbers by placeholder. Such facts are numbered (Ф1…); the model writes `{Ф2}` and code
puts the exact fact text in its place, so a price, a term or a number cannot be retold wrong or moved to another
service. Facts without numbers may be retold (verbatim profile sentences do not fit a 56-char title: dry run). Any
number in a line that did not come through a placeholder fails the check (v3 number rule), as does an unknown
placeholder; the model gets one rewrite.
"""

import re
import threading

from autotarget import prompts
from autotarget.pipeline import ads
from variants import ads_v4, ads_v5

PROMPT = "ads_v7"
SHORT_MAX = 30
SHORT_MODEL = "aliceai-llm-flash"
SHORT_PROMPT = (
    "Сократи каждый факт для рекламного заголовка: не длиннее 30 символов, тот же смысл, ВСЕ цифры и условия "
    "сохрани («скидка 15% на первое посещение» → «−15% на первый визит»). Адрес — улица и дом. Ответь списком "
    "`items` в том же порядке, по одному на факт."
)
SPEND_CAP_RUB = 50.0  # a paid run stops starting new tasks past this (round 5b: the failed tasks only)
_spent = [0.0]
_short_cache: dict[str, str] = {}
_lock = threading.Lock()


class Shorts(ads.BaseModel):
    items: list[str]


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text.replace(" ", "")))


def short_forms(facts: list[tuple[str, str]], llm) -> tuple[list[tuple[str, str]], list]:
    """Facts with numbers get a short form (one Flash call per business), kept only when its numbers are the
    original's (an address may drop the floor and office) — else the original stays."""
    todo = [
        (i, t) for i, (_, t) in enumerate(facts) if DIGIT.search(t) and len(t) > SHORT_MAX and t not in _short_cache
    ]
    usage = []
    if todo:
        try:
            r = llm.complete_json(
                SHORT_MODEL,
                [
                    {"role": "system", "content": SHORT_PROMPT},
                    {"role": "user", "content": "\n".join(f"- {t}" for _, t in todo)},
                ],
                Shorts,
            )
            usage = [r.usage]
            for (i, original), short in zip(todo, r.data.items, strict=False):
                label = facts[i][0]
                same = (
                    _numbers(short) <= _numbers(original) if label == "адрес" else _numbers(short) == _numbers(original)
                )
                with _lock:
                    _short_cache[original] = short.strip() if short and same and len(short) <= SHORT_MAX else original
        except ads.LlmError:
            pass
    return [(label, _short_cache.get(t, t)) for label, t in facts], usage


MARK = re.compile(r"\{\s*Ф\s*(\d+)\s*\}")
DIGIT = re.compile(r"\d")


def numbered(task: dict, profile: dict) -> list[tuple[str, str]]:
    """(label, exact text) per fact; the label tells the model what the fact is about."""
    s = task["service"]
    own, general = ads_v4.scoped_advantages(task["business"], s["name"], profile)
    out = [("цена этой услуги", s["price"])] if s.get("price") else []
    for key, label in (("address", "адрес"), ("service_area", "как работает")):
        text = (profile.get(key) or {}).get("text")
        if text:
            out.append((label, text))
    out += [("об этой услуге", t) for t in own] + [("о бизнесе в целом", t) for t in general]
    return out


def task_text(task: dict, profile: dict, facts: list[tuple[str, str]]) -> str:
    audience = "; ".join(a["text"] for a in profile.get("audience") or [] if a.get("text")) or "не указаны"
    queries = ", ".join(task["queries"][:5]) or task["service"]["name"]
    city = (profile.get("city") or {}).get("text")
    marked = "\n".join(f"- Ф{i} ({label}): {text}" for i, (label, text) in enumerate(facts, 1) if DIGIT.search(text))
    plain = "\n".join(f"- ({label}) {text}" for label, text in facts if not DIGIT.search(text))
    lines = "\n".join(x for x in (marked, plain) if x) or "- нет"
    return (
        f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}\n"
        f"Клиенты: {audience}\nКак работает с клиентом: {ads_v4.ads_v3.mode(profile)}\n"
        f"Услуга: {task['service']['name']}" + (f"\nГород: {city}" if city else "") + "\n\n"
        f"Факты:\n{lines}\n\nГлавные запросы группы: {queries}"
    )


CLAUSE = ("как работает", "об этой услуге", "о бизнесе в целом")  # a fact that is a phrase of its own


def substitute(line: str, facts: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """Exact fact text in place of each `{Фn}`. Round 5 grading: glued facts were the main language defect, so a
    phrase-like fact right after a word becomes its own sentence, a word the fact starts with is not repeated
    («гарантия {Ф3}» + «гарантия 3 года»), and the same fact goes once per line."""
    problems, used, out, pos = [], set(), "", 0
    for m in MARK.finditer(line):
        before, pos = out + line[pos : m.start()], m.end()
        i = int(m.group(1))
        if not 1 <= i <= len(facts):
            problems.append(f"«{line}»: метки {{Ф{i}}} нет в списке фактов")
            out = before
            continue
        if i in used:
            out = before
            continue
        used.add(i)
        label, text = facts[i - 1]
        piece = text.strip().rstrip(".")
        first = piece.split(" ", 1)[0]
        prev = re.search(r"([А-Яа-яЁёA-Za-z]+)\s*$", before)
        if prev and prev.group(1)[:5].lower() == first[:5].lower():
            before = before[: prev.start(1)]
        tail = before.rstrip()
        keep_case = first.isupper() or first[1:2].isupper()
        if tail and label in CLAUSE and re.search(r"[\wё»)]$", tail):
            before, piece = tail + ". ", piece[:1].upper() + piece[1:]
        elif tail and not tail.endswith((".", "!", "?", ":")) and not keep_case:
            piece = piece[:1].lower() + piece[1:]
        out = before + piece
    out += line[pos:]
    out = re.sub(r"\s+", " ", out.replace("{", "").replace("}", "")).strip(" —-,")
    out = re.sub(r"\s+([.,!?])", r"\1", out)
    return out[:1].upper() + out[1:], problems


def write(task: dict, profile: dict, llm, writer: str, judge: str):
    from common import cost

    if _spent[0] >= SPEND_CAP_RUB:
        raise RuntimeError(f"spend cap {SPEND_CAP_RUB} ₽ reached")
    result = _write(task, profile, llm, writer, judge)
    with _lock:
        _spent[0] += sum(cost(writer if i % 2 == 0 else judge, u) for i, u in enumerate(result.usage))
    return result


def _write(task: dict, profile: dict, llm, writer: str, judge: str):
    service = task["service"]
    facts, short_usage = short_forms(numbered(task, profile), llm)
    city = ((profile.get("city") or {}).get("text") or "").strip()
    messages = [
        {"role": "system", "content": prompts.load(PROMPT)},
        {"role": "user", "content": task_text(task, profile, facts)},
    ]
    fact_task = {**task, "_facts": [f"Услуга: {service['name']}"] + [t for _, t in facts]}
    usages, best = [], None
    for _ in range(2):  # the first try and one rewrite when a rule fails
        try:
            flat = llm.complete_json(writer, messages, ads_v5.Flat6, temperature=0.5)
        except ads.LlmError:
            continue
        usages += [flat.usage, ads.Usage(0, 0)]  # writer/judge alternation for pricing; no judge here
        copy = flat.data.to_copy()
        problems = []
        for field in ("titles", "texts"):
            lines = []
            for raw in getattr(copy, field):
                line, bad = substitute(raw, facts)
                problems += bad
                lines.append(ads_v4.fix_city_case(line, city))
            setattr(copy, field, lines)
        titles, texts, rule_problems = ads_v5.check(copy, service, profile, fact_task)
        problems += rule_problems
        cand = ads.AdResult(titles, texts, 5 if not problems else 0, problems)
        cand.rules_ok = not problems
        if best is None or ads._rank(cand) > ads._rank(best):  # noqa: SLF001
            best = cand
        if not problems:
            break
        messages = messages + [
            {"role": "assistant", "content": flat.data.model_dump_json()},
            {
                "role": "user",
                "content": "Исправь объявление (факты — только метками {Фn}, цифры сам не пиши). Замечания:\n- "
                + "\n- ".join(problems),
            },
        ]
    if best is None:
        best = ads.AdResult([], [], 0)
    if not best.titles or not best.texts:
        best.titles, best.texts = ads.fallback(service, profile)
    best.usage = usages + ([ads.Usage(0, 0), *short_usage] if short_usage else [])  # Flash priced as the judge
    return best
