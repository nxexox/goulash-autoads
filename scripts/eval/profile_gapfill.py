# ruff: noqa: E501 — an experiment script: long prompt strings read better unbroken
"""Profile, second pass «what is missing»: a cheap call reads the sources and the finished profile and lists facts
an ad needs that the profile lost (hours, offers with their conditions, guarantees, years and counters, service
prices, metro/district), each with a verbatim quote; code keeps an item only if the quote is in the sources, then
merges it. Paid (Qwen, ~1 ₽ a site). Coverage is measured without an LLM (gold facts, a lenient word/number match),
paired against the profile without the pass.

    python scripts/eval/profile_gapfill.py
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor

from common import DATA, RUNS, cost, load, patient, save
from pydantic import BaseModel

from autotarget import clients

MODEL = "qwen3.6-35b-a3b"
BASE = "qwen3.6-35b-a3b__profile_v1"
PROMPT = """Тебе дан профиль бизнеса (JSON) и тексты его сайта. Найди в текстах сайта факты, важные для рекламы,
которых НЕТ в профиле: часы работы; акции и скидки ВМЕСТЕ с условиями; гарантии со сроком; стаж, год основания,
число клиентов/заказов/работ; цены конкретных услуг; метро, район, ориентиры; бесплатные замер/выезд/консультация;
сроки выполнения; способы оплаты, рассрочка.

Для каждого факта дай: `category` (hours | offer | guarantee | proof | price | place | free | term | payment),
`text` — факт коротко, как для рекламы, с теми же цифрами и условиями; `quote` — ДОСЛОВНАЯ цитата из текстов сайта
(5–120 символов), где этот факт написан. Не повторяй то, что уже есть в профиле. Не выдумывай. Не больше 12 фактов.
Ответ — JSON: {"items": [...]}."""


class Item(BaseModel):
    category: str
    text: str
    quote: str


class Items(BaseModel):
    items: list[Item]


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s.lower().replace("ё", "е"))


def gapfill(site: str, run: dict, llm) -> tuple[dict, float]:
    profile, sources = run["profile"], run["sources"]
    shown = {
        k: profile.get(k) for k in ("name", "activity", "services", "city", "address", "service_area", "advantages")
    }
    user = f"Профиль:\n{json.dumps(shown, ensure_ascii=False)}\n\nТексты сайта:\n{sources}"
    r = llm.complete_json(MODEL, [{"role": "system", "content": PROMPT}, {"role": "user", "content": user}], Items)
    src = norm(sources)
    kept = [i for i in r.data.items if len(i.quote) >= 5 and norm(i.quote) in src]
    merged = {
        **profile,
        "advantages": list(profile.get("advantages") or []),
        "services": list(profile.get("services") or []),
    }
    for i in kept:
        if i.category == "price":
            merged["services"].append({"name": i.text, "price": None, "source": "gapfill"})
        else:
            merged["advantages"].append({"text": i.text, "source": "gapfill"})
    return {
        **run,
        "profile": merged,
        "gapfill": [i.model_dump() for i in kept],
        "dropped": len(r.data.items) - len(kept),
    }, cost(MODEL, r.usage)


def covered(gold: list[dict], profile: dict) -> float:
    """Share of gold facts whose numbers and at least half of their content words appear in the profile text."""
    text = json.dumps(profile, ensure_ascii=False).lower().replace("ё", "е")
    digits = re.sub(r"\s", "", text)
    hits = 0
    for f in gold:
        q = f["quote"].lower().replace("ё", "е")
        nums = re.findall(r"\d+", q.replace(" ", ""))
        words = [w[:5] for w in re.findall(r"[а-яa-z]{4,}", q)]
        ok_nums = all(n in digits for n in nums)
        ok_words = not words or sum(w in text for w in words) >= max(1, len(words) // 2)
        hits += ok_nums and ok_words
    return hits / max(len(gold), 1)


sites = [p.parent.parent.name for p in sorted(RUNS.glob(f"profiles/*/prompts/{BASE}.json"))]
llm = patient(clients.llm_client())


def one(site):
    run = load(RUNS / "profiles" / site / "prompts" / f"{BASE}.json")
    out = RUNS / "profiles" / site / "prompts" / f"{BASE}gap.json"
    if out.exists():
        return site, run, load(out), 0.0
    filled, spent = gapfill(site, run, llm)
    save(out, filled)
    return site, run, filled, spent


with ThreadPoolExecutor(4) as ex:
    results = list(ex.map(one, sites))
better = worse = 0
tot_a = tot_b = 0.0
for site, a, b, _ in results:
    gold = [x for g in sorted((DATA / "profile_gold").glob(f"{site}_*.json")) for x in load(g)["facts"]]
    ca, cb = covered(gold, a["profile"]), covered(gold, b["profile"])
    tot_a += ca
    tot_b += cb
    better += cb > ca
    worse += cb < ca
    print(
        f"{site:14} {ca:.2f} → {cb:.2f}  +{len(b.get('gapfill', []))} facts, dropped {b.get('dropped', 0)} (quote not in sources)"
    )
n = len(results)
print(
    f"\ncoverage {tot_a / n:.3f} → {tot_b / n:.3f}; sites better {better}, worse {worse}; spent {sum(r[3] for r in results):.2f} ₽"
)
