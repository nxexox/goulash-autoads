#!/bin/zsh
# Round 2 of the controlled experiments: noise-free expected requests, 5 seeds, isolated runs in parallel.
cd "$(dirname "$0")/../.."
export GUARD_FLOOR_RUB=30 PYTHONUNBUFFERED=1
PY=.venv/bin/python
LOG=eval/runs/sim/logs
echo "round2 start $(date)" > $LOG/round2_progress.txt
for v in base neg2 phrases sites3 all; do
  $PY manage.py sim_story --business 8 11 12 2 --budget 10000 --days 15 --seeds 1 2 3 4 5 --variant $v \
    --label r2_$v > $LOG/r2_$v.log 2>&1 &
done
wait
{
  echo "# Контролируемые эксперименты, раунд 2 ($(date '+%d.%m.%Y %H:%M'))"
  echo
  echo "10 000 ₽, 15 дней, Sendonate, НЕБО, Potalonu, Пилки, seeds 1–5 (20 прогонов на вариант), одинаковый спрос."
  echo "«Ожидаемые заявки» = переходы × вероятность заявки по скрытой правде симулятора: без случайного шума."
  echo "Лучше / хуже — на скольких «бизнес × seed» вариант дал больше / меньше ожидаемых заявок, чем база (±2% — ничья)."
  echo
  $PY scripts/sim/compare_variants.py eval/runs/sim/story_r2_*.json
} > eval/runs/sim/EXPERIMENTS_r2.md
echo "round2 done $(date)" >> $LOG/round2_progress.txt
