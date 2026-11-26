"""The story of one campaign on the simulator: where it started, what the optimiser did day by day, what that changed,
when it settled — against the same campaign without the optimiser on the same demand (docs/SIMULATOR.md).

    python manage.py sim_story --business 8 11 --budget 10000 --days 15 --label baseline
    → eval/runs/sim/story_baseline.md (+ .json). Run again after a change with another label and compare.
"""

import json
from dataclasses import asdict
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand

from autotarget.businesses.models import Business
from autotarget.stats import backtest

ACTIONS = {
    "negatives": "минус-слова",
    "keywords": "новые фразы",
    "exclude_sites": "отключены площадки",
    "pause": "сторож остановил",
    "pause_group": "остановлена услуга",
}


def _pct(part, whole) -> str:
    return f"{part / whole * 100:.0f}%" if whole else "—"


def _money(x) -> str:
    return f"{x:,.0f}".replace(",", " ")


def _waste(d: dict) -> float:
    return (d.get("junk", 0) + d.get("fraud", 0)) / d["cost"] if d.get("cost") else 0.0


def _actions(d: dict) -> str:
    out = []
    for a in d.get("actions", []):
        if a["action"] not in ACTIONS or (a["action"] == "pause" and a["actor"] != "system"):
            continue
        examples = ", ".join(a["examples"][:4])
        out.append(f"{ACTIONS[a['action']]} {a['count'] or ''}{f' ({examples})' if examples else ''}".strip())
    return "; ".join(out) or "—"


def settled_day(days: list[dict]) -> str | None:
    """The first day after which the optimiser changed little (≤ 3 items a day) until the end."""
    counts = [sum(a["count"] for a in d.get("actions", []) if a["action"] in ACTIONS) for d in days]
    for i in range(len(days)):
        if all(c <= 3 for c in counts[i:]):
            return days[i]["date"]
    return None


def story(business: Business, off: backtest.Result, on: backtest.Result, budget: Decimal, days: int, seed: int) -> str:
    def row(name, a, b, fmt=_money, better="down"):
        delta = ""
        if a and b is not None:
            change = (b - a) / a * 100
            good = change < 0 if better == "down" else change > 0
            delta = f"{change:+.0f}% {'✅' if good and abs(change) >= 3 else '⚠️' if abs(change) >= 3 else ''}"
        return f"| {name} | {fmt(a)} | {fmt(b)} | {delta} |"

    cpa = lambda r: r.spent / r.conversions if r.conversions else None  # noqa: E731
    cpc = lambda r: r.spent / r.clicks if r.clicks else None  # noqa: E731
    fmt_opt = lambda x: _money(x) if x is not None else "—"  # noqa: E731
    lines = [
        f"## {business.name}: {_money(budget)} ₽ на {days} дней, seed {seed}",
        "",
        "| Итог за срок | Без оптимизатора | С оптимизатором | Изменение |",
        "|---|---|---|---|",
        row("Потрачено, ₽", off.spent, on.spent, better="up"),
        row("Переходы", off.clicks, on.clicks, better="up"),
        row("Заявки", off.conversions, on.conversions, better="up"),
        row("Цена заявки, ₽", cpa(off), cpa(on), fmt_opt),
        row("Цена перехода, ₽", cpc(off), cpc(on), fmt_opt),
        row("Мусорные запросы, ₽", off.junk_cost, on.junk_cost),
        row("Фрод-площадки РСЯ, ₽", off.fraud_cost, on.fraud_cost),
        f"| Хороший спрос отрезан минус-словами | {_pct(off.good_blocked_share, 1)} | {_pct(on.good_blocked_share, 1)} | |",  # noqa: E501
        "",
    ]
    days_on = [d for d in on.days if d.get("cost") or d.get("actions")]
    off_by = {d["date"]: d for d in off.days}
    first = days_on[:2]
    start_cost = sum(d.get("cost", 0) for d in first)
    lines.append(
        f"**Старт (дни 1–2, оптимизатор ещё не вмешивался):** потрачено {_money(start_cost)} ₽, "
        f"переходов {sum(d.get('clicks', 0) for d in first)}, заявок {sum(d.get('conversions', 0) for d in first)}, "
        f"впустую (мусор + фрод) {_pct(sum(d.get('junk', 0) + d.get('fraud', 0) for d in first), start_cost)}."
    )
    lines += [
        "",
        "| День | Расход, ₽ | Переходы | Заявки | Впустую | Без оптимизатора: заявки / впустую | Что сделал оптимизатор |",  # noqa: E501
        "|---|---|---|---|---|---|---|",
    ]
    for i, d in enumerate(days_on, 1):
        o = off_by.get(d["date"], {})
        lines.append(
            f"| {i} ({d['date'][8:]}.{d['date'][5:7]}) | {_money(d.get('cost', 0))} | {d.get('clicks', 0)} | "
            f"{d.get('conversions', 0)} | {_pct(_waste(d), 1)} | {o.get('conversions', 0)} / {_pct(_waste(o), 1)} | "
            f"{_actions(d)} |"
        )
    last = days_on[-3:]
    last_cost = sum(d.get("cost", 0) for d in last)
    total_actions = {
        k: sum(a["count"] for d in on.days for a in d.get("actions", []) if a["action"] == k) for k in ACTIONS
    }
    settled = settled_day(days_on)
    settled_n = next((i for i, d in enumerate(days_on, 1) if d["date"] == settled), None)
    lines += [
        "",
        f"**Что сделал за срок:** минус-слов {total_actions['negatives']}, новых фраз {total_actions['keywords']}, "
        f"отключено площадок {total_actions['exclude_sites']}"
        f"{', сторож остановил кампанию ' + on.stopped_at if on.stopped_at else ''}.",
        f"**Доля «впустую»:** дни 1–2 — {_pct(sum(d.get('junk', 0) + d.get('fraud', 0) for d in first), start_cost)}, "
        f"последние 3 дня — {_pct(sum(d.get('junk', 0) + d.get('fraud', 0) for d in last), last_cost)} "
        f"(без оптимизатора в те же дни — "
        f"{_pct(sum(off_by.get(d['date'], {}).get('junk', 0) + off_by.get(d['date'], {}).get('fraud', 0) for d in last), sum(off_by.get(d['date'], {}).get('cost', 0) for d in last))}).",  # noqa: E501
        "**Когда закончил настраивать:** "
        + (
            f"с дня {settled_n} из {len(days_on)} правок почти нет (≤ 3 в день) — дальше кампания крутилась в "
            f"настроенном виде {len(days_on) - settled_n + 1} дн."
            if settled_n
            else "правил до последнего дня."
        ),  # fmt: skip
        "",
    ]
    return "\n".join(lines)


class Command(BaseCommand):
    help = "One campaign's story on the simulator, with and without the optimiser"

    def add_arguments(self, parser):
        parser.add_argument("--business", type=int, nargs="+", required=True)
        parser.add_argument("--budget", type=Decimal, default=Decimal(10000))
        parser.add_argument("--days", type=int, default=15)
        parser.add_argument("--seed", type=int, default=1)
        parser.add_argument("--goal", action="store_true", help="strategy by conversions")
        parser.add_argument("--report-goal", action="store_true", help="a goal in reports, strategy by clicks")
        parser.add_argument("--cr-spread", type=float, default=0.0, help="hidden σ of services' conversion rates")
        parser.add_argument("--label", default="baseline")
        parser.add_argument("--live", type=float, default=0, help="with --keep: real seconds per virtual hour")
        parser.add_argument("--variant", default="base", choices=list(backtest.VARIANTS))
        parser.add_argument("--seeds", type=int, nargs="+", help="several seeds (overrides --seed)")
        parser.add_argument(
            "--keep", action="store_true", help="keep the optimised run in the database to see it in the cabinet"
        )

    def handle(self, *args, **o):
        parts, raw = [], []
        for pk in o["business"]:
            business = Business.objects.get(pk=pk)
            for seed in o["seeds"] or [o["seed"]]:
                scenario = backtest.scenario_from_business(business, seed, cr_spread=o["cr_spread"])
                base = {"days": o["days"], "budget": o["budget"], "goal": o["goal"], "report_goal": o["report_goal"]}
                off = backtest.run(
                    pk,
                    scenario,
                    backtest.Options(**base, loop=False),
                    name="без оптимизатора",
                    past=o["keep"],
                    isolate=True,
                )
                on = backtest.run(pk, scenario, backtest.Options(**base, loop=True), name="с оптимизатором",
                                  variant=o["variant"], keep=o["keep"], past=o["keep"], pace=o["live"], isolate=not o["keep"])  # fmt: skip  # noqa: E501
                parts.append(story(business, off, on, o["budget"], o["days"], seed))
                raw.append(
                    {"business": pk, "seed": seed, "variant": o["variant"], "off": asdict(off), "on": asdict(on)}
                )
                self.stdout.write(f"{business.name} s{seed}: готово {on.name}")
        out = settings.BASE_DIR / "eval" / "runs" / "sim" / f"story_{o['label']}.md"
        header = (
            f"# Как работает оптимизатор: история кампаний ({o['label']})\n\n"
            "Один и тот же спрос (seed) прогнан дважды: без оптимизатора и с ним. Оптимизатор раз в сутки "
            "добавляет минус-слова по мусорным запросам, хорошие запросы — новыми фразами, отключает бесполезные "
            "площадки РСЯ; сторож ежечасно следит за лимитом. Объявления, ставки и бюджет между услугами он пока "
            "не меняет. «Впустую» — расход на мусорные запросы и фрод-площадки (по скрытой правде симулятора).\n\n"
        )
        out.write_text(header + "\n".join(parts), encoding="utf-8")
        out.with_suffix(".json").write_text(json.dumps(raw, ensure_ascii=False, default=str), encoding="utf-8")
        self.stdout.write(f"→ {out}")
