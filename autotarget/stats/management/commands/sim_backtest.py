"""Our optimisation code against the Direct simulator, with and without the daily loop (docs/SIMULATOR.md).

python manage.py sim_backtest --business 8 --days 14 --budget 7000 --seeds 1 2 3
python manage.py sim_backtest --business 8 --scenario simulator/scenarios/x.json --set network.fraud_share=0.4
python manage.py sim_backtest --business 8 --export simulator/scenarios/business-8.json   # the scenario only
"""

import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from autotarget.businesses.models import Business
from autotarget.stats import backtest
from simulator import Scenario


def _set(scenario: Scenario, assignment: str) -> None:
    path, value = assignment.split("=", 1)
    *parents, leaf = path.split(".")
    target = scenario
    for p in parents:
        target = getattr(target, p)
    current = getattr(target, leaf)
    setattr(
        target, leaf, type(current)(json.loads(value)) if not isinstance(current, tuple) else tuple(json.loads(value))
    )


class Command(BaseCommand):
    help = "Backtest the budget guard and the daily loop on the Direct simulator (nothing is saved)"

    def add_arguments(self, parser):
        parser.add_argument("--business", type=int, required=True)
        parser.add_argument("--scenario", help="scenario JSON instead of one built from the business")
        parser.add_argument("--set", action="append", default=[], help="override, e.g. network.fraud_share=0.4")
        parser.add_argument("--days", type=int, default=14)
        parser.add_argument("--budget", type=Decimal, default=Decimal(7000))
        parser.add_argument("--direct-budget", type=Decimal, help="Direct's limit above ours: tests the guard alone")
        parser.add_argument("--seeds", type=int, nargs="+", default=[1])
        parser.add_argument("--judge-error", type=float, default=0.1)
        parser.add_argument("--guard-every", type=int, default=60)
        parser.add_argument("--network", choices=["on", "off"], help="override the business's network setting")
        parser.add_argument("--export", help="write the scenario JSON and stop")
        parser.add_argument("--out", help="results JSON (default eval/runs/sim/<scenario>.json)")

    def handle(self, *args, **o):
        business = Business.objects.get(pk=o["business"])
        rows = []
        for seed in o["seeds"]:
            scenario = (
                Scenario.load(o["scenario"]) if o["scenario"] else backtest.scenario_from_business(business, seed)
            )
            scenario.seed = seed
            for assignment in o["set"]:
                _set(scenario, assignment)
            if o["export"]:
                Path(o["export"]).write_text(scenario.to_json(), encoding="utf-8")
                self.stdout.write(f"scenario → {o['export']}: {len(scenario.intents)} queries")
                return
            network = None if o["network"] is None else o["network"] == "on"
            base = dict(days=o["days"], budget=o["budget"], judge_error=o["judge_error"],
                        guard_every=o["guard_every"], network=network, direct_budget=o["direct_budget"])  # fmt: skip
            variants = (("без контура", {"loop": False}), ("контур раз в сутки", {"hourly_loop": False}),
                        ("с контуром", {}))  # fmt: skip
            for name, extra in variants:
                result = backtest.run(business.pk, scenario, backtest.Options(**base, **extra), name=name)
                rows.append((seed, result))
                self._print(seed, result)
        out = Path(o["out"] or settings.BASE_DIR / "eval" / "runs" / "sim" / f"business-{business.pk}.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps([{"seed": s, **asdict(r), "cpa": r.cpa} for s, r in rows], ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        self.stdout.write(f"→ {out}")

    def _print(self, seed: int, r: backtest.Result) -> None:
        over = r.spent - r.limit
        self.stdout.write(
            f"seed {seed} · {r.name}: потрачено {r.spent:.0f} из {r.limit:.0f} ₽"
            f"{f' (ПЕРЕРАСХОД {over:.0f})' if over > 0.5 else ''}, сторож: {r.stopped_at or 'не останавливал'}; "
            f"клики {r.clicks}, заявки {r.conversions}, CPA {r.cpa or '—'} ₽; мусор {r.junk_cost:.0f} ₽, "
            f"фрод РСЯ {r.fraud_cost:.0f} ₽; минус-слов {r.negatives} (отрезали хороших запросов: "
            f"{len(r.good_blocked)}, мусорных: {r.junk_blocked}); площадок исключено {r.sites} "
            f"(фрод {r.sites_fraud}); новых фраз {r.keywords_added}; ошибок {len(r.errors)}"
        )
        for e in r.errors[:5]:
            self.stdout.write(f"   ! {e}")
