VENV ?= .venv
PY := $(VENV)/bin/python
PYTHON312 ?= $(shell pyenv prefix 3.12.4 2>/dev/null)/bin/python3.12

.PHONY: venv lint fmt probes probes-write

$(PY):
	$(PYTHON312) -m venv $(VENV)
	$(PY) -m pip install -q -U pip
	$(PY) -m pip install -q -e '.[dev]'

venv: $(PY)

lint: $(PY)
	$(VENV)/bin/ruff check scripts
	$(VENV)/bin/ruff format --check scripts

fmt: $(PY)
	$(VENV)/bin/ruff format scripts
	$(VENV)/bin/ruff check --fix scripts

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
	$(PY) -m scripts.probes.audience_geo
