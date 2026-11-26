# ruff: noqa: E501 — an experiment script
"""Images for ads, probe: Qwen turns the profile and the service into a scene description, Alice AI ART draws it
(OpenAI-compatible Images API, 2.23 ₽ a request), code crops the wide one to 16:9 for the ad network (min 1080×607).

    python scripts/eval/image_probe.py cakes:Свадебные\\ торты furniture:Кухни\\ на\\ заказ --only square
Output: eval/runs/images/<business>_<kind>.jpg and prompts.json.
"""

import base64
import io
import sys

import httpx
from common import RUNS, businesses, cost, patient, save
from django.conf import settings
from PIL import Image
from pydantic import BaseModel

from autotarget import clients

MODEL = "qwen3.6-35b-a3b"
URL = "https://ai.api.cloud.yandex.net/v1/images/generations"
SIZES = {"square": "1024x1024", "wide": "1536x1024"}
OUT = RUNS / "images"

SCENE = """Ты арт-директор рекламы. По описанию бизнеса и услуги придумай ОДНУ фотографию для рекламного объявления
в сетях Яндекса. Покажи результат услуги или сам товар крупно и привлекательно (торт, готовая кухня, аккуратный
маникюр, чистый диван), реалистичная фотография, естественный свет, без людей крупным планом (лица и руки
допустимы только мельком, не в фокусе).

Строго: никакого текста, букв, цифр, логотипов, вывесок, ценников и водяных знаков на картинке. Ничего, чего нет в
описании бизнеса (не придумывай особые блюда, марки, интерьер конкретного салона). Нейтральный фон без отвлекающих
деталей. Не больше 450 символов.

## Ответ
JSON: {"prompt": "описание кадра по-русски"}"""


class Scene(BaseModel):
    prompt: str


def scene(profile: dict, service: str, llm) -> tuple[str, float]:
    p = profile
    user = (
        f"Бизнес: {p.get('name')}. {(p.get('activity') or {}).get('text', '')}\n"
        f"Город: {(p.get('city') or {}).get('text', '')}\nУслуга: {service}\n"
        "Факты: " + "; ".join(a["text"] for a in p.get("advantages") or [] if a.get("text"))
    )
    r = llm.complete_json(MODEL, [{"role": "system", "content": SCENE}, {"role": "user", "content": user}], Scene)
    return r.data.prompt[:500], cost(MODEL, r.usage)


def draw(prompt: str, size: str) -> Image.Image:
    headers = {"Authorization": f"Api-Key {settings.AI_STUDIO_API_KEY}", "OpenAI-Project": settings.AI_STUDIO_FOLDER_ID}
    body = {"model": f"art://{settings.AI_STUDIO_FOLDER_ID}/aliceai-image-art-3.0", "prompt": prompt, "size": size}
    r = httpx.post(URL, json=body, headers=headers, timeout=180)
    if r.status_code != 200:
        raise SystemExit(f"image API {r.status_code}: {r.text[:300].replace(settings.AI_STUDIO_FOLDER_ID, '<folder>')}")
    return Image.open(io.BytesIO(base64.b64decode(r.json()["data"][0]["b64_json"]))).convert("RGB")


def crop_16_9(img: Image.Image) -> Image.Image:
    w, h = img.size
    nh = round(w * 9 / 16)
    top = (h - nh) // 2
    return img.crop((0, top, w, top + nh))


args = [a for a in sys.argv[1:] if not a.startswith("--")]
only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else ""
args = [a for a in args if a != only]
profiles = {b["id"]: b["profile"] for b in businesses()}
llm = patient(clients.llm_client())
OUT.mkdir(parents=True, exist_ok=True)
log, spent, images = [], 0.0, 0
for item in args:
    biz, service = item.split(":", 1)
    prompt, c = scene(profiles[biz], service, llm)
    spent += c
    for kind, size in SIZES.items():
        if only and kind != only:
            continue
        img = draw(prompt, size)
        images += 1
        if kind == "wide":
            img = crop_16_9(img)
        path = OUT / f"{biz}_{kind}.jpg"
        img.save(path, "JPEG", quality=90)
        print(f"{path.name} {img.size[0]}×{img.size[1]}")
    log.append({"business": biz, "service": service, "prompt": prompt})
save(OUT / "prompts.json", log)
print(f"images {images} × 2.23 ₽ + scenes {spent:.2f} ₽ = {images * 2.23 + spent:.2f} ₽")
for x in log:
    print(f"- {x['business']}: {x['prompt']}")
