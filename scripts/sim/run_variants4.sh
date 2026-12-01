#!/bin/zsh
# Round 4: round 3 with the goal lag from the Criteo dataset (a third of goals after 3 days). 100 000 ₽ (the contract's smallest client budget),
# services convert differently (hidden σ 0.5), a Metrika goal in reports, the strategy by clicks.
cd "$(dirname "$0")/../.."
export GUARD_FLOOR_RUB=30 PYTHONUNBUFFERED=1
PY=.venv/bin/python
LOG=eval/runs/sim/logs
echo "round4 start $(date)" > $LOG/round4_progress.txt
for v in base nogroups groups15; do
  $PY manage.py sim_story --business 8 11 12 2 --budget 100000 --days 15 --seeds 1 2 3 4 5 --variant $v \
    --report-goal --cr-spread 0.5 --label r4_$v > $LOG/r4_$v.log 2>&1 &
done
wait
{
  echo "# Контролируемые эксперименты, раунд 4: задержка заявок по Criteo ($(date '+%d.%m.%Y %H:%M'))"
  echo
  echo "100 000 ₽, 15 дней, Sendonate, НЕБО, Potalonu, Пилки, seeds 1–5 (20 прогонов на вариант), одинаковый спрос."
  echo "Услуги различаются конверсией (скрытый разброс σ 0.5, оптимизатор его не знает). Цель Метрики в отчётах, стратегия по кликам."
  echo "«Ожидаемые заявки» = переходы × вероятность заявки по скрытой правде симулятора: без случайного шума."
  echo
  $PY scripts/sim/compare_variants.py eval/runs/sim/story_r4_*.json
} > eval/runs/sim/EXPERIMENTS_r4.md
echo "round4 done $(date)" >> $LOG/round4_progress.txt
