#!/bin/zsh
# Controlled experiments of the optimiser on the simulator, then the base and the best variant kept in the database
# for the cabinet. Output: eval/runs/sim/EXPERIMENTS.md, story_exp_<variant>.md/json, logs/variants_*.log.
cd "$(dirname "$0")/../.."
export GUARD_FLOOR_RUB=30 PYTHONUNBUFFERED=1
PY=.venv/bin/python
LOG=eval/runs/sim/logs
echo "variants start $(date)" > $LOG/variants_progress.txt
for v in base neg2 phrases sites3 all; do
  $PY manage.py sim_story --business 8 11 12 2 --budget 10000 --days 15 --seeds 1 2 3 --variant $v \
    --label exp_$v > $LOG/variants_$v.log 2>&1 &
done
wait
echo "variants done $(date)" >> $LOG/variants_progress.txt
{
  echo "# Контролируемые эксперименты оптимизатора ($(date '+%d.%m.%Y %H:%M'))"
  echo
  echo "10 000 ₽, 15 дней, бизнесы Sendonate, НЕБО, Potalonu, Пилки, seeds 1–3: у всех вариантов один и тот же спрос."
  echo "Меняется ровно одна вещь в оптимизаторе. Цифры — суммы по 12 прогонам с оптимизатором; в скобках — к базе."
  echo
  $PY scripts/sim/compare_variants.py eval/runs/sim/story_exp_*.json
} > eval/runs/sim/EXPERIMENTS.md
BEST=$(grep "^BEST=" eval/runs/sim/EXPERIMENTS.md | cut -d= -f2)
echo "best=$BEST $(date)" >> $LOG/variants_progress.txt
# what the owner sees: the last 15 days of a simulated campaign, kept in the database (marked «симуляция»)
for v in base $BEST; do
  $PY manage.py sim_story --business 8 11 --budget 10000 --days 15 --variant $v --keep --label cabinet_$v \
    > $LOG/cabinet_$v.log 2>&1
done
echo "cabinet done $(date)" >> $LOG/variants_progress.txt
