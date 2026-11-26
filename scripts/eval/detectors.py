"""Stage 0: can automatic checks catch the defects the graders saw? Runs detectors over every graded ad
(rounds 1–2) and reports recall/precision against the graders (defect = at least one grader marked it).

Detectors: claims (Flash lists claims unsupported by the facts) → `true`; editor (Flash finds language
errors) + city case (pymorphy3) → `lang`; CTA by how the business serves clients (rule) → `cta`.

    python scripts/eval/detectors.py            # results cached in eval/runs/detectors.json
"""

import argparse
import random
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import pymorphy3
from common import DATA, RUNS, businesses, cost, load, patient, save
from pydantic import BaseModel, ConfigDict
from variants import ads_v3

from autotarget import clients
from autotarget.pipeline.semantics import _all_required

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="aliceai-llm-flash")
ap.add_argument("--sample", action="store_true", help="every ad with a true/lang defect + as many clean ones (cheaper)")
args = ap.parse_args()
MODEL = args.model
morph = pymorphy3.MorphAnalyzer()
llm = patient(clients.llm_client())
profiles = {b["id"]: b["profile"] for b in businesses()}


class Claims(BaseModel):
    model_config = ConfigDict(json_schema_extra=_all_required)
    unsupported: list[str]


class Editor(BaseModel):
    model_config = ConfigDict(json_schema_extra=_all_required)
    errors: list[str]


CLAIMS_PROMPT = """Ты проверяешь рекламное объявление на правдивость. Выпиши каждое утверждение объявления о бизнесе
или услуге (цена, срок, гарантия, условие, характеристика, место, способ записи, «опытные», «уютно», «анонимно»…),
которого НЕТ в фактах или которое приписывает факт другой услуге. Общие слова без утверждения («качественно»
можно пропустить), название услуги и призыв к действию — не утверждения. В `unsupported` — только такие
утверждения дословно; пусто, если всё подтверждается фактами."""

EDITOR_PROMPT = """Ты редактор рекламных текстов. Найди в объявлении ошибки русского языка и корявые места:
неверный падеж или согласование («в Москва», «услуги ветеринара для кошек и собаки»), вставленный без правки
поисковый запрос («Сантехник вызов на дом»), обрубленная фраза, бессмыслица, тавтология, канцелярит, смешение
«ты» и «вы». В `errors` — короткие цитаты проблемных мест; пусто, если текст грамотный и естественный."""

CTA_BY_MODE = {  # verbs that fit how the business serves clients
    "клиент приходит сам": r"запиш|приход|приезж|забронир|бронир|позвон|звони|узна",
    "мастер выезжает к клиенту": r"вызов|вызыв|оставь|позвон|звони|закаж|заказ|узна",
    "онлайн-сервис": r"попроб|подключ|зарегистр|начн|получ|узна|оставь|запиш",
    "магазин с доставкой": r"закаж|заказ|оформ|выбер|позвон|узна",
    "B2B или интернет-магазин с доставкой по России": r"запрос|получ|оставь|закаж|рассчит|позвон|узна",
}
PREPOSITION_CITY = re.compile(r"\b(в|во)\s+([А-ЯЁ][а-яё-]+)")


def city_case_errors(lines: list[str]) -> list[str]:
    found = []
    for line in lines:
        for prep, word in PREPOSITION_CITY.findall(line):
            parses = [p for p in morph.parse(word) if "Geox" in p.tag]
            if parses and all(p.tag.case == "nomn" for p in parses):  # «в Казань» — a city left in nominative
                found.append(f"{prep} {word}")
    return found


def languagetool(lines: list[str]) -> list[str]:
    """Local LanguageTool (docker erikvl87/languagetool:6.4 on :8010); spelling hits on capitalized words
    (brand and place names) are ignored."""
    import httpx

    found = []
    for line in lines:
        r = httpx.post("http://localhost:8010/v2/check", data={"language": "ru-RU", "text": line}, timeout=30).json()
        for m in r["matches"]:
            word = line[m["offset"] : m["offset"] + m["length"]]
            if m["rule"]["id"].startswith("MORFOLOGIK") and word[:1].isupper():
                continue
            found.append(f"{m['rule']['id']}: {word}")
    return found


def cta_wrong(ad: dict, profile: dict) -> bool:
    pattern = CTA_BY_MODE.get(ads_v3.mode(profile), r".")
    return not any(re.search(pattern, t, re.I) for t in ad["texts"])


def ad_text(ad):
    return "Заголовки:\n" + "\n".join(ad["titles"]) + "\n\nТексты:\n" + "\n".join(ad["texts"])


def ask(prompt: str, text: str, schema):
    """An off-schema answer happens now and then: retry once warmer; no answer → the ad is flagged as unchecked."""
    from autotarget.integrations.llm import LlmError

    for temperature in (0.0, 0.4):
        try:
            return llm.complete_json(
                MODEL,
                [{"role": "system", "content": prompt}, {"role": "user", "content": text}],
                schema,
                temperature=temperature,
            )
        except LlmError:
            continue
    return None


def detect(item):
    ad, task = item["ad"], item["task"]
    profile = profiles[task["business"]]
    facts = "\n".join(f"- {f}" for f in ads_v3.facts(task, profile))
    claims = ask(CLAIMS_PROMPT, f"Факты:\n{facts}\n\n{ad_text(ad)}", Claims)
    editor = ask(EDITOR_PROMPT, ad_text(ad), Editor)
    return {
        "aid": item["aid"],
        "claims": claims.data.unsupported if claims else ["<нет ответа>"],
        "editor": editor.data.errors if editor else ["<нет ответа>"],
        "failed": [n for n, r in (("claims", claims), ("editor", editor)) if r is None],
        "city": city_case_errors(ad["titles"] + ad["texts"]),
        "cta_wrong": cta_wrong(ad, profile),
        "cost": sum(cost(MODEL, r.usage) for r in (claims, editor) if r),
    }


def graded_items():
    tasks = {t["task"]: t for t in load(DATA / "ads_tasks.json")}
    items = []
    for rnd in ("round1", "round2"):
        folder = DATA / "ads_grading" / rnd
        key = load(folder / "key.json")
        grades = defaultdict(dict)
        for path in sorted(folder.glob("grades_*.json")):
            for aid, g in load(path).items():
                grades[aid][path.stem[-1]] = g
        ads_by_run = {}
        for aid, k in key.items():
            run = ads_by_run.setdefault(k["run"], {a["task"]: a for a in load(RUNS / k["run"] / "ads.json")})
            items.append({"aid": f"{rnd}:{aid}", "ad": run[k["task"]], "task": tasks[k["task"]], "grades": grades[aid]})
    return items


items = graded_items()
if args.sample:  # deterministic: the same ads for every model
    rng = random.Random(9)
    untrue = [i for i in items if any(g["true"] == 0 for g in i["grades"].values())]
    lang = [i for i in items if i not in untrue and any(g["lang"] == 0 for g in i["grades"].values())]
    clean = [i for i in items if i not in untrue and i not in lang]
    items = untrue + rng.sample(lang, min(len(lang), 14)) + rng.sample(clean, min(len(clean), 35))
CACHE = RUNS / ("detectors.json" if MODEL == "aliceai-llm-flash" else f"detectors_{MODEL}.json")
cache = load(CACHE, {})
todo = [i for i in items if i["aid"] not in cache]
with ThreadPoolExecutor(4) as pool:
    for n, r in enumerate(pool.map(detect, todo), 1):
        cache[r["aid"]] = r
        if n % 20 == 0:
            save(CACHE, cache)  # resumable
save(CACHE, cache)
for i in items:  # LanguageTool (local, free) — computed every time
    cache[i["aid"]]["lt"] = languagetool(i["ad"]["titles"] + i["ad"]["texts"])


def report(name, flag, criterion):
    tp = fp = fn = tn = 0
    for i in items:
        defect = any(g[criterion] == 0 for g in i["grades"].values())
        hit = flag(cache[i["aid"]])
        tp += hit and defect
        fp += hit and not defect
        fn += defect and not hit
        tn += not hit and not defect
    rec = tp / (tp + fn) if tp + fn else 0
    prec = tp / (tp + fp) if tp + fp else 0
    print(f"{name:34} defects {tp + fn:3}  recall {rec:.2f}  precision {prec:.2f}  false alarms {fp:3} of {fp + tn}")


print(
    f"{len(items)} graded ads; detector cost {sum(cache[i['aid']]['cost'] for i in items):.2f} ₽; "
    f"unanswered checks {sum(len(cache[i['aid']].get('failed', [])) for i in items)}"
)
report(f"true ← claims ({MODEL[:12]})", lambda c: bool(c["claims"]), "true")
report(f"lang ← editor ({MODEL[:12]})", lambda c: bool(c["editor"]), "lang")
report("lang ← city case (pymorphy3)", lambda c: bool(c["city"]), "lang")
report("lang ← LanguageTool (local)", lambda c: bool(c["lt"]), "lang")
report("lang ← editor or city", lambda c: bool(c["editor"] or c["city"]), "lang")
report("cta ← rule by business mode", lambda c: c["cta_wrong"], "cta")
report(
    "any hard ← claims|editor|city|cta",
    lambda c: bool(c["claims"] or c["editor"] or c["city"] or c["cta_wrong"]),
    "true",
)
