"""Baseline metrics of the optimiser on the simulator: businesses × strategies × budgets × markets × seeds, each
with and without the daily loop, plus the budget guard alone (docs/SIMULATOR.md, «Базовые метрики»).

    python manage.py sim_matrix --business 8 --label before          # one process per business, run in parallel
    python manage.py sim_matrix --report eval/runs/sim/matrix_before_*.json   # the summary table
"""

import json
import time
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from autotarget.businesses.models import Business
from autotarget.stats import backtest

STRATEGIES = {
    "поиск · клики": {"network": False, "goal": False},
    "поиск+РСЯ · клики": {"network": True, "goal": False},
    "поиск+РСЯ · конверсии": {"network": True, "goal": True},
}
BUDGETS = {"полный": 1.0, "половина": 0.5}
MARKETS = {"обычный": {}, "тяжёлый": {"fraud_share": 0.4, "junk_tail": 1.2}}
GUARD_SHARE = 0.2  # our limit as a share of Direct's in the guard suite: only the guard can stop the spend


def full_budget(business: Business, days: int) -> Decimal:
    """What the selected groups need for the period by the Direct forecast (lowest positions)."""
    need = sum(Decimal(c.forecast["budget"]) for c in business.clusters.filter(is_selected=True) if c.forecast)
    return max(Decimal(300), Decimal(50 * days), (need * days / 30).quantize(Decimal(1)))


def market(business: Business, seed: int, overrides: dict):
    scenario = backtest.scenario_from_business(business, seed)
    for key, value in overrides.items():
        if key == "fraud_share":
            scenario.network.fraud_share = value
        else:
            setattr(scenario, key, value)
    return scenario


class Command(BaseCommand):
    help = "Baseline metrics of the guard and the daily loop on the simulator"

    def add_arguments(self, parser):
        parser.add_argument("--business", type=int, nargs="+")
        parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
        parser.add_argument("--days", type=int, default=14)
        parser.add_argument("--label", default="baseline")
        parser.add_argument("--report", nargs="+", help="result files to summarise")
        parser.add_argument("--quick", action="store_true", help="one budget, one market: a fast check")

    def handle(self, *args, **o):
        if o["report"]:
            self.stdout.write(report([row for f in o["report"] for row in json.loads(Path(f).read_text())]))
            return
        out_dir = settings.BASE_DIR / "eval" / "runs" / "sim"
        out_dir.mkdir(parents=True, exist_ok=True)
        for pk in o["business"]:
            business = Business.objects.get(pk=pk)
            rows = self._business(business, o)
            path = out_dir / f"matrix_{o['label']}_{pk}.json"
            path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            self.stdout.write(f"{business.name}: {len(rows)} прогонов → {path}")

    def _business(self, business: Business, o) -> list[dict]:
        rows = []
        days = o["days"]
        full = full_budget(business, days)
        budgets = {"полный": 1.0} if o["quick"] else BUDGETS
        markets = {"обычный": {}} if o["quick"] else MARKETS
        for seed in o["seeds"]:
            for market_name, overrides in markets.items():
                scenario = market(business, seed, overrides)
                for strategy, flags in STRATEGIES.items():
                    for budget_name, share in budgets.items():
                        budget = max(Decimal(300), Decimal(50 * days), (full * Decimal(share)).quantize(Decimal(1)))
                        for loop in (False, True):
                            opts = backtest.Options(days=days, budget=budget, loop=loop, **flags)
                            rows.append(self._run(business, scenario, opts, seed, strategy, budget_name, market_name))
            # the guard alone: Direct's limit is five times ours, as in the live test
            limit = max(Decimal(100), (full * Decimal(GUARD_SHARE)).quantize(Decimal(1)))
            for every in (60, 10) if seed == o["seeds"][0] else (60,):  # 10 minutes is slow: one seed
                opts = backtest.Options(days=days, budget=limit, direct_budget=full, loop=False, guard_every=every,
                                        network=True)  # fmt: skip
                rows.append(
                    self._run(
                        business, market(business, seed, {}), opts, seed, f"сторож · {every} мин", "20%", "обычный"
                    )
                )  # noqa: E501
        return rows

    def _run(self, business, scenario, opts, seed, strategy, budget_name, market_name) -> dict:
        started = time.monotonic()
        r = backtest.run(business.pk, scenario, opts, name="с контуром" if opts.loop else "без контура")
        row = {
            "business": business.pk, "name": business.name, "seed": seed, "strategy": strategy,
            "budget_name": budget_name, "market": market_name, "loop": opts.loop, "seconds": round(time.monotonic() - started, 1),  # noqa: E501
            **{k: v for k, v in asdict(r).items() if k not in ("days", "negative_words", "good_blocked")},
            "good_blocked": len(r.good_blocked), "cpa": r.cpa,
        }  # fmt: skip
        self.stdout.write(
            f"  {business.name[:12]} s{seed} {market_name[:4]} {strategy} {budget_name} "
            f"{'loop' if opts.loop else '----'}: {r.spent:.0f}/{r.limit:.0f} ₽, conv {r.conversions}, "
            f"{row['seconds']} с{' ОШИБКИ ' + str(len(r.errors)) if r.errors else ''}"
        )
        return row


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def report(rows: list[dict]) -> str:
    """Markdown: per strategy × budget × market, sums over businesses and seeds; the loop's effect against the
    same runs without it."""
    lines = []
    main = [r for r in rows if not r["strategy"].startswith("сторож")]
    keys = sorted({(r["strategy"], r["budget_name"], r["market"]) for r in main})
    lines.append(
        "| Стратегия | Бюджет | Рынок | Освоено | Цена клика | Заявки | Цена заявки | Мусор поиска | Фрод РСЯ | "
        "Δ заявок | Δ цены заявки | Хороший спрос отрезан | Точность минус-слов | Площадок (фрод) | Фраз (хороших) |"
    )
    lines.append("|" + "---|" * 15)
    for key in keys:
        group = [r for r in main if (r["strategy"], r["budget_name"], r["market"]) == key]
        off, on = [r for r in group if not r["loop"]], [r for r in group if r["loop"]]
        if not off or not on:
            continue

        def total(items, field):
            return sum(r[field] for r in items)

        def cpa(items):
            conv = total(items, "conversions")
            return total(items, "spent") / conv if conv else None

        spent_on, conv_on, conv_off = total(on, "spent"), total(on, "conversions"), total(off, "conversions")
        cpa_on, cpa_off = cpa(on), cpa(off)
        neg_good, neg_junk = total(on, "good_blocked"), total(on, "junk_blocked")
        lines.append(
            "| {} | {} | {} | {} | {:.0f} ₽ | {} | {} | {} | {} | {} | {} | {} | {} | {} ({}) | {} ({}) |".format(
                *key,
                _pct(spent_on / total(on, "limit")),
                spent_on / max(total(on, "clicks"), 1),
                conv_on,
                f"{cpa_on:.0f} ₽" if cpa_on else "—",
                _pct(total(on, "junk_cost") / max(total(on, "search_cost"), 1)),
                _pct(total(on, "fraud_cost") / max(total(on, "network_cost"), 1)) if total(on, "network_cost") else "—",
                f"{(conv_on / conv_off - 1) * 100:+.0f}%" if conv_off else "—",
                f"{(cpa_on / cpa_off - 1) * 100:+.0f}%" if cpa_on and cpa_off else "—",
                _pct(sum(r["good_blocked_share"] for r in on) / len(on)),
                _pct(neg_junk / (neg_junk + neg_good)) if neg_junk + neg_good else "—",
                total(on, "sites"),
                total(on, "sites_fraud"),
                total(on, "keywords_added"),
                total(on, "keywords_good"),
            )
        )
    guard = [r for r in rows if r["strategy"].startswith("сторож")]
    if guard:
        lines += ["", "| Сторож | Прогонов | Остановил | Перерасход над нашим лимитом: средний / худший | Выше лимита |",  # noqa: E501
                  "|---|---|---|---|---|"]  # fmt: skip
        for name in sorted({r["strategy"] for r in guard}):
            g = [r for r in guard if r["strategy"] == name]
            over = [(r["spent"] - r["limit"]) / r["limit"] for r in g]
            lines.append(
                f"| {name} | {len(g)} | {sum(1 for r in g if r['stopped_at'])} | "
                f"{_pct(sum(max(x, 0) for x in over) / len(g))} / {_pct(max(over))} | "
                f"{sum(1 for x in over if x > 0.005)} из {len(g)} |"
            )
    errors = sum(len(r["errors"]) for r in rows)
    lines += [
        "",
        f"Прогонов: {len(rows)}, ошибок в коде сервиса: {errors}, время: {sum(r['seconds'] for r in rows):.0f} с.",
    ]
    return "\n".join(lines)
