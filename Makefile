VENV ?= .venv
PY := $(VENV)/bin/python
PYTHON312 ?= $(shell pyenv prefix 3.12.4 2>/dev/null)/bin/python3.12
PORT ?= 8000
SRC := autotarget tests scripts simulator

.PHONY: venv db migrate run worker lint fmt test check probes probes-write sim backtest

$(PY):
	$(PYTHON312) -m venv $(VENV)
	$(PY) -m pip install -q -U pip
	$(PY) -m pip install -q --timeout 30 -e '.[dev,probes]'

venv: $(PY)

db:  ## Postgres in Docker on :5440
	docker compose up -d db

migrate: $(PY)
	$(PY) manage.py migrate

run: $(PY)
	$(PY) manage.py runserver $(PORT)

worker: $(PY)
	$(PY) manage.py procrastinate worker

check: $(PY)  ## configuration checks (missing keys, invalid encryption key)
	$(PY) manage.py check

lint: $(PY)
	$(VENV)/bin/ruff check $(SRC)
	$(VENV)/bin/ruff format --check $(SRC)

fmt: $(PY)
	$(VENV)/bin/ruff format $(SRC)
	$(VENV)/bin/ruff check --fix $(SRC)

test: $(PY)  ## needs `make db`
	$(PY) -m pytest

probes: $(PY)  ## read-only live API checks (docs/ARCHITECTURE.md §14); raw responses go to scripts/probes/out/
	$(PY) -m scripts.probes.direct_read
	$(PY) -m scripts.probes.direct_live4
	$(PY) -m scripts.probes.wordstat
	$(PY) -m scripts.probes.llm
	$(PY) -m scripts.probes.direct_misc
	$(PY) -m scripts.probes.llm_models
	$(PY) -m scripts.probes.crawl

probes-write: $(PY)  ## creates test objects in the developer account (no moderation, no spend) and deletes them
	$(PY) -m scripts.probes.direct_campaign_write
	$(PY) -m scripts.probes.direct_structure
	$(PY) -m scripts.probes.metrika_audience

sim: $(PY)  ## Direct simulator on :8765 (manual clock: POST /sim/advance), docs/SIMULATOR.md
	$(PY) -m simulator --scenario simulator/scenarios/$(or $(SCENARIO),sendonate).json --manual

backtest: $(PY)  ## guard + daily loop on the simulator, BUSINESS=8 DAYS=14 BUDGET=7000 SEEDS="1 2 3"
	$(PY) manage.py sim_backtest --business $(or $(BUSINESS),8) --days $(or $(DAYS),14) --budget $(or $(BUDGET),7000) --seeds $(or $(SEEDS),1 2 3)
