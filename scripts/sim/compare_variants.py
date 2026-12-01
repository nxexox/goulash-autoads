# ruff: noqa: B023, E501 — a report script: the helper is used inside its own loop iteration only
"""Controlled experiments: each variant against base on the same businesses, seeds and budget.

    python scripts/sim/compare_variants.py eval/runs/sim/story_exp_*.json > eval/runs/sim/EXPERIMENTS.md
Prints the markdown table and, on the last line, the best variant by requests (ties: lower request price).
"""

import json
import sys
from collections import defaultdict

DESCRIPTION = {
    "base": "как сейчас",
    "neg2": "минус-слово — только если встретилось в 2 мусорных запросах",
    "phrases": "новые фразы из хороших запросов с ≥3 показами (не ждать клика), до 20 в день",
    "sites3": "фрод-площадку отключать после 3 подозрительных кликов, не 5",
    "all": "все три правки вместе",
    "groups15": "то же, порог 1.5× среднего",
    "nogroups": "без остановки дорогих услуг",
    "groups": "услугу с ценой заявки выше 2× среднего (уверенность 90%) останавливать, деньги — другим услугам",
}


def main(paths):
    runs = defaultdict(list)
    for path in paths:
        for row in json.load(open(path)):
            runs[row["variant"]].append(row)
    agg = {}
    for variant, rows in runs.items():
        on = [r["on"] for r in rows]
        conv = sum(r.get("expected_conversions", r["conversions"]) for r in on)  # noise-free when available
        spent = sum(r["spent"] for r in on)
        waste = sum(r["junk_cost"] + r["fraud_cost"] for r in on)
        agg[variant] = {
            "runs": len(rows),
            "spent": spent,
            "clicks": sum(r["clicks"] for r in on),
            "conv": conv,
            "cpa": spent / conv if conv else None,
            "waste": waste / spent if spent else 0,
            "good_blocked": sum(r["good_blocked_share"] for r in on) / len(on),
            "negatives": sum(r["negatives"] for r in on),
            "phrases": sum(r["keywords_added"] for r in on),
            "phrases_good": sum(r["keywords_good"] for r in on),
            "sites": sum(r["sites"] for r in on),
            "sites_fraud": sum(r["sites_fraud"] for r in on),
            "by_business": {
                (r["business"], r["seed"]): r["on"].get("expected_conversions", r["on"]["conversions"]) for r in rows
            },
        }
    base = agg.get("base")
    print(
        "| Вариант | Что меняет | Прогонов | Потрачено | Переходы | Заявки | Цена заявки | Впустую | Хороший спрос отрезан | Минус-слов | Фраз (хороших) | Площадок (фрод) | Лучше базы / хуже (бизнес×seed) |"
    )  # noqa: E501
    print("|" + "---|" * 13)
    for variant in [v for v in DESCRIPTION if v in agg]:
        a = agg.get(variant)
        if not a:
            continue

        def delta(key, fmt="{:,.0f}"):
            value = fmt.format(a[key]).replace(",", " ") if a[key] is not None else "—"
            if variant == "base" or not base or not base[key] or a[key] is None:  # noqa: E501
                return value
            return f"{value} ({(a[key] / base[key] - 1) * 100:+.0f}%)"

        wins = losses = 0
        if base and variant != "base":
            for k, c in a["by_business"].items():
                b = base["by_business"].get(k)
                wins += b is not None and c > b * 1.02  # within 2% is a draw
                losses += b is not None and c < b * 0.98
        print(
            f"| {variant} | {DESCRIPTION[variant]} | {a['runs']} | {delta('spent')} ₽ | {delta('clicks')} | {delta('conv', '{:,.1f}')} | "
            f"{delta('cpa')} ₽ | {a['waste'] * 100:.0f}% | {a['good_blocked'] * 100:.1f}% | {a['negatives']} | "
            f"{a['phrases']} ({a['phrases_good']}) | {a['sites']} ({a['sites_fraud']}) | "
            f"{f'{wins} / {losses}' if variant != 'base' else '—'} |"
        )
    best = max((v for v in agg if v != "base"), key=lambda v: (agg[v]["conv"], -(agg[v]["cpa"] or 1e9)), default="base")
    if base and agg[best]["conv"] <= base["conv"]:
        best = "base"
    print(f"\nBEST={best}")


if __name__ == "__main__":
    main(sys.argv[1:])
