"""Shared helpers for the offline evaluation: Django setup, clients, data files, prices."""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "eval" / "data"
RUNS = ROOT / "eval" / "runs"
SITES_FILE = os.environ.get("EVAL_SITES", "profile_sites.json")  # holdout: EVAL_SITES=profile_sites_holdout.json
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "autotarget.config.settings")
os.environ.setdefault("SPEND_LOG", "false")  # experiments are not the service's spend

import logging  # noqa: E402

import django  # noqa: E402

django.setup()
logging.disable(logging.INFO)

# ₽ per 1000 tokens (input, output), AI Studio, November 2026 (docs/ARCHITECTURE.md §11)
PRICES = {
    "aliceai-llm-flash": (0.1, 0.2),
    "yandexgpt-5-lite": (0.2, 0.2),
    "yandexgpt-5.1": (0.8, 0.8),
    "aliceai-llm": (0.5, 1.2),
    "qwen3.6-35b-a3b": (0.2, 0.3),  # from the November bill
    "deepseek-v4.1-flash": (0.29, 0.49),
}
WORDSTAT_PRICE = 0.02  # ₽ per request


def cost(model: str, usage) -> float:
    pin, pout = PRICES.get(model, (1.0, 1.0))
    return usage.input_tokens / 1000 * pin + usage.output_tokens / 1000 * pout


def businesses() -> list[dict]:
    return json.loads((DATA / "businesses.json").read_text())


def load(path: Path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1))


FAILURES: dict[str, int] = {}


def patient(llm, tries: int = 8):
    """LLM client whose complete_json waits out 429s (the eval runs many calls in a row)."""
    import time

    from autotarget.core.http import ApiError
    from autotarget.integrations.llm import LlmError

    original = llm.complete_json

    def call(*a, **kw):
        model = a[0] if a else kw.get("model", "")
        if model.startswith(("qwen", "deepseek")):
            kw.setdefault("reasoning_effort", "none")
        for i in range(tries):
            try:
                return original(*a, **kw)
            except LlmError:  # off the schema or a refusal: count it and let the pipeline handle it, as in production
                FAILURES["schema"] = FAILURES.get("schema", 0) + 1
                raise
            except ApiError as exc:
                if ("429" not in str(exc) and "transport error" not in str(exc)) or i == tries - 1:
                    raise
                time.sleep(2 * (i + 1))
        return original(*a, **kw)

    llm.complete_json = call
    return llm
