#!/bin/zsh
# Unattended simulator experiments (~1–1.5 h): before/after matrix, stress tests, one summary.
# Output: eval/runs/sim/REPORT.md, per-run JSON in eval/runs/sim/, logs in eval/runs/sim/logs/.
cd "$(dirname "$0")/../.."
export GUARD_FLOOR_RUB=30 PYTHONUNBUFFERED=1
PY=.venv/bin/python
LOG=eval/runs/sim/logs
BIZ=(2 8 11 12)
echo "start $(date)" > $LOG/progress.txt

# 1. the matrix on the old code was started separately: wait for it
while pgrep -f "sim_matrix --business .* --label before" >/dev/null; do sleep 30; done
echo "before done $(date)" >> $LOG/progress.txt

# 2. the same matrix on the fixed code (guard: reports lag; sites: CTR rule)
for b in $BIZ; do $PY manage.py sim_matrix --business $b --label after > $LOG/matrix_after_$b.log 2>&1 & done
wait
echo "after done $(date)" >> $LOG/progress.txt

# 3. stress: slow reports, API faults and lost responses, judge quality
for b in 8 11; do
  $PY manage.py sim_backtest --business $b --days 14 --seeds 1 2 --set 'delays.stats_min=[120,300]' \
    --out eval/runs/sim/stress_slow_reports_$b.json > $LOG/stress_slow_$b.log 2>&1 &
  $PY manage.py sim_backtest --business $b --days 14 --seeds 1 2 --set 'faults.error_rate=0.05' \
    --set 'faults.lost_write_rate=0.05' --out eval/runs/sim/stress_faults_$b.json > $LOG/stress_faults_$b.log 2>&1 &
  wait
  for e in 0 0.3; do
    $PY manage.py sim_backtest --business $b --days 14 --seeds 1 2 --judge-error $e \
      --out eval/runs/sim/judge_${e}_$b.json > $LOG/judge_${e}_$b.log 2>&1 &
  done
  wait
done
echo "stress done $(date)" >> $LOG/progress.txt

# 4. summary
{
  echo "# Симулятор: базовые метрики оптимизатора ($(date '+%d.%m.%Y %H:%M'))"
  echo
  echo "14 дней, seeds 1–3, бизнесы: Пилки, Sendonate, НЕБО, Potalonu. «Δ» — контур против того же прогона без контура."
  echo "Колонки «освоено…фраз» — прогоны с контуром. Сторож: наш лимит 20% от лимита Директа."
  echo
  echo "## До исправлений (сторож без учёта задержки отчётов, площадки только по 100 ₽)"
  echo
  $PY manage.py sim_matrix --report eval/runs/sim/matrix_before_*.json 2>/dev/null
  echo
  echo "## После исправлений — БАЗА"
  echo
  $PY manage.py sim_matrix --report eval/runs/sim/matrix_after_*.json 2>/dev/null
  echo
  echo "## Стресс-тесты (после исправлений)"
  for f in $LOG/stress_*.log $LOG/judge_*.log; do echo; echo "### $(basename $f .log)"; echo '```'; grep -E "^seed|!" $f; echo '```'; done
} > eval/runs/sim/REPORT.md 2>&1
echo "report done $(date)" >> $LOG/progress.txt
