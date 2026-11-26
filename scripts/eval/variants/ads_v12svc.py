"""Round 15: the service's own writer (autotarget.pipeline.ad_mix, «v12» + the same-start titles rule), priced per
call by model (run_ads.py's alternating writer/judge pricing does not fit three models)."""

from autotarget.pipeline import ad_mix

MODELS = ad_mix.AdModels("yandexgpt-5.1", "qwen3.6-35b-a3b", "qwen3.6-35b-a3b")


class _Priced:
    def __init__(self, llm):
        self.llm, self.rub = llm, 0.0

    def complete_json(self, model, *a, **kw):
        from common import cost

        r = self.llm.complete_json(model, *a, **kw)
        self.rub += cost(model, r.usage)
        return r


def write(task: dict, profile: dict, llm, writer: str, judge: str):
    priced = _Priced(llm)
    result = ad_mix.write_ad(task["service"], profile, priced, MODELS, task.get("queries") or [])
    result.cost_rub = priced.rub
    return result
