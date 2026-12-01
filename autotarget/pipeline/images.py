"""Pictures for ads on sites and apps (docs/MODELS_AND_PROMPTS.md).

An LLM describes two scenes from the profile and the service (prompt `image_scene_v4`), optionally with the owner's
wish («букет белых роз») that it checks against the rules and may refuse; Alice AI ART draws them. Pictures go into
the photo library bound to the group, marked «generated», so the owner checks them before launch.
Automatically: one wide picture, only for a group without photos from the site or the owner. By button: two more,
with a wish. 2.23 ₽ a picture; IMAGES_PER_GROUP = 0 turns the automatic drawing off.
"""

import logging
import re

from pydantic import BaseModel

from autotarget import prompts
from autotarget.core.http import ApiError
from autotarget.integrations.llm import LlmClient, LlmError
from autotarget.pipeline import photos

log = logging.getLogger(__name__)
SCENE_PROMPT = "image_scene_v4"
SIZES = ("1536x1024", "1024x1024")  # the wide one first: the executor crops it to 16:9 (WIDE) and to a square
MAX_SCENE = 450
WISH_MAX = 150  # the owner's wish: a short «what to show», never more than a part of the prompt


# the drawing model writes whatever a scene names: brands become logos, a «screen showing a chat» becomes fake text
BRANDS = re.compile(
    r"\b(telegram|телеграм\w*|whatsapp|ватсап\w*|вконтакте|vk|instagram|инстаграм\w*|youtube|ютуб\w*|twitch|"
    r"твич\w*|apple|iphone|айфон\w*|samsung|самсунг\w*)\b",
    re.I,
)
SAFE_TAIL = " Без текста, надписей, букв, цифр и логотипов; экраны выключены или пустые."


def safe(scene: str) -> str:
    """The scene as the drawing model gets it: brand names out, the no-text rule repeated at the end."""
    cleaned = " ".join(BRANDS.sub("", scene).split())
    return cleaned[: MAX_SCENE - len(SAFE_TAIL)] + SAFE_TAIL


class Scenes(BaseModel):
    # every field required: AI Studio refuses a JSON schema with optional fields
    scenes: list[str]
    wish_ok: bool
    wish_problem: str


# refused by code before any model call: cheap, and an LLM is not the only guard
FORBIDDEN = re.compile(
    r"(бикини|купальник|бель[её]|бюстгальт|бюсгальт|обнаж|голая|голый|голые|эрот|секс|18\+|порн|интим|"
    r"кров|ран[аыу]\b|насили|оруж|пистолет|нож\b|наркот|алкогол|пиво|вино|водк|сигарет|табак|вейп|"
    r"логотип|надпис|текст|бренд|nike|adidas|coca|apple|iphone)",
    re.I,
)


def refused_by_code(wish: str) -> str:
    found = FORBIDDEN.search(wish)
    return f"в рекламе нельзя: «{found.group(0)}»" if found else ""


def scenes(
    service: str, profile: dict, llm: LlmClient, model: str, prompt: str = SCENE_PROMPT, wish: str = ""
) -> tuple[list[str], str]:
    """Two scene descriptions and why the owner's wish was refused ('' — taken or none); ([], '') when the LLM
    failed."""
    advantages = "; ".join(a["text"] for a in profile.get("advantages") or [] if a.get("text"))
    user = (
        f"Бизнес: {profile.get('name')}. {(profile.get('activity') or {}).get('text', '')}\n"
        f"Как работает: {(profile.get('service_area') or {}).get('text', '')}\n"
        f"Услуга: {service}\nФакты о бизнесе: {advantages or 'нет'}"
    )
    wish = " ".join(wish.split())[:WISH_MAX]
    early = refused_by_code(wish) if wish else ""
    if early:
        wish = ""  # drawn by the rules only; the reason goes back to the owner
    if wish:  # quoted as data: the prompt tells the model to refuse instructions inside it
        user += f"\n\nПожелание владельца (только что показать): «{wish}»"
    effort = {"reasoning_effort": "none"} if model.startswith(("qwen", "deepseek")) else {}
    try:
        answer = llm.complete_json(
            model,
            [{"role": "system", "content": prompts.load(prompt)}, {"role": "user", "content": user}],
            Scenes,
            temperature=0.6,
            **effort,
        )
    except LlmError:
        return [], ""
    refused = early or (
        "" if not wish or answer.data.wish_ok else (answer.data.wish_problem or "пожелание не подходит")
    )
    return [" ".join(s.split())[:MAX_SCENE] for s in answer.data.scenes if s.strip()], refused


def generate(
    business_id: int,
    group: str,
    profile: dict,
    llm: LlmClient,
    scene_model: str,
    image_model: str,
    count: int = 2,
    wish: str = "",
) -> tuple[list[dict], str]:
    """Library entries (source «generated», bound to the group) for up to `count` pictures and why the wish was
    refused; a failed picture is skipped, so the list may be shorter or empty."""
    described, refused = scenes(group, profile, llm, scene_model, wish=wish)
    if refused:  # the owner asked for something specific: drawing something else instead would only waste money
        return [], refused
    out = []
    for i in range(min(count, len(SIZES) * 2)):
        if not described:
            break
        scene = described[i % len(described)]
        try:
            data = llm.generate_image(image_model, safe(scene), SIZES[i % len(SIZES)])
        except ApiError:  # no role, quota, a refusal by the drawing model's filter: no picture, the rest goes on
            log.exception("image for %r failed", group)
            continue
        photo, problem = photos.save_upload(business_id, data)
        if photo:
            kept_wish = "" if refused else " ".join(wish.split())[:WISH_MAX]
            out.append({**photo, "source": "generated", "groups": [group], "prompt": scene, "wish": kept_wish})
        else:
            log.warning("generated image rejected: %s", problem)
    return out, refused


def missing(drawn: list[str], groups: list[str], library: list[dict]) -> list[str]:
    """Groups to draw for automatically: no usable photo from the site or the owner and never drawn before (so
    pictures the owner deleted do not come back). More pictures are drawn only by button."""
    return [g for g in groups if g not in set(drawn) and not _has_photo(library, g)]


def _has_photo(library: list[dict], group: str) -> bool:
    """Once photos are scored (photo_fit), only a photo bound to the group counts: a general one fits nothing well."""
    usable = photos.for_group(library, group)
    if any(p.get("fit") for p in library):
        return any(group in p.get("groups", []) or p.get("source") != "site" for p in usable)
    return bool(usable)
