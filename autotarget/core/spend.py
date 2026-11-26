"""What every paid AI Studio call cost, written to `Spend` (the «Расходы» page, the campaign's own spend).

API clients take a `meter` callable and call it after each paid request; this module builds one bound to a business
and a pipeline step. Recording never breaks the work: a failed write is logged and dropped.
"""

import logging
import uuid
from decimal import Decimal

from django.conf import settings

from autotarget.integrations.llm import Usage

log = logging.getLogger(__name__)

# ₽ per 1000 tokens (input, output), AI Studio, November 2026, VAT included (docs/ARCHITECTURE.md §11)
TOKEN_PRICES = {
    "aliceai-llm-flash": (0.1, 0.2),
    "yandexgpt-5-lite": (0.2, 0.2),
    "yandexgpt-5.1": (0.8, 0.8),
    "aliceai-llm": (0.5, 1.2),
    "qwen3.6-35b-a3b": (0.2, 0.3),
    "deepseek-v4.1-flash": (0.29, 0.49),
}
UNKNOWN_MODEL = (1.0, 1.0)  # a model missing above is priced high rather than free
# ₽ per request
UNIT_PRICES = {"search": 0.915, "wordstat": 0.02, "image": 2.23}


def price(kind: str, model: str, usage: Usage, units: int = 0) -> Decimal:
    pin, pout = TOKEN_PRICES.get(model, UNKNOWN_MODEL) if kind in ("llm", "search") else (0.0, 0.0)
    tokens = (usage.input_tokens + usage.tool_tokens) / 1000 * pin + usage.output_tokens / 1000 * pout
    return Decimal(str(round(tokens + units * UNIT_PRICES.get(kind, 0.0), 4)))


class Meter:
    """Callable handed to API clients: meter(kind, model, usage, units). One meter is one run of a step (a client
    is built per task), so its calls share a `batch` — «the last ad generation cost X ₽»."""

    def __init__(self, business=None, step: str = ""):
        self.business, self.step, self.batch = business, step, uuid.uuid4().hex

    def __call__(self, kind: str, model: str, usage: Usage, units: int = 0) -> None:
        if not settings.SPEND_LOG:
            return
        from autotarget.core.models import Spend

        try:
            Spend.objects.create(
                user_id=getattr(self.business, "user_id", None),
                business=self.business,
                business_name=(getattr(self.business, "name", "") or str(self.business or ""))[:200],
                step=self.step,
                batch=self.batch,
                kind=kind,
                model=model,
                input_tokens=usage.input_tokens + usage.tool_tokens,
                output_tokens=usage.output_tokens,
                units=units,
                cost=price(kind, model, usage, units),
            )
        except Exception:  # noqa: BLE001 — accounting must never stop the pipeline
            log.exception("spend: could not record %s %s", kind, model)
