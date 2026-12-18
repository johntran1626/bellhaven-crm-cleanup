VENV := .venv
BIN := $(VENV)/bin

.PHONY: install check typecheck lint test eval dryrun fetch propose decisions review apply report daily

install:
	python3.12 -m venv $(VENV)
	$(BIN)/pip install -q -e ".[dev]"

check: typecheck lint test

typecheck:
	$(BIN)/mypy

lint:
	$(BIN)/ruff check .

test:
	$(BIN)/pytest -q

# Phase E: plain-English scorecard (fake CRM and snapshot only).
eval:
	$(BIN)/python tests/scorecard.py

# Classify every Bellhaven-related account from data/raw/. Writes nothing.
dryrun:
	$(BIN)/python -m bellhaven.dryrun

# Step 1: download the live website and CRM into data/runs/<time>/. Reads only.
fetch:
	ALLOW_FEWER=$(ALLOW_FEWER) $(BIN)/python -m bellhaven.fetch

# Scheduled job (deploy/crontab.txt): fetch + propose. Reads the CRM, never writes to it.
# New proposals wait in the review app; `make apply` stays manual because writes need approval.
daily:
	$(MAKE) fetch
	$(MAKE) propose

# Step 2: classify a run folder (latest, or RUN=data/runs/<folder>) into proposals.json.
propose:
	RUN=$(RUN) $(BIN)/python -m bellhaven.propose

# Step 3: summary of data/decisions.jsonl (who approved/rejected what, what is not yet applied).
decisions:
	$(BIN)/python -m bellhaven.decisions

# Step 4: local review page (http://127.0.0.1:8000). Writes only to data/decisions.jsonl.
review:
	RUN=$(RUN) PORT=$(PORT) TAG=$(TAG) $(BIN)/python -m bellhaven.review

# Step 5: apply APPROVED items. Plan only unless CONFIRM=yes; LIMIT=n applies at most n items.
apply:
	CONFIRM=$(CONFIRM) LIMIT=$(LIMIT) $(BIN)/python -m bellhaven.apply

# Close the Loop: final report from two fetches (BEFORE=data/runs/<folder>; AFTER = latest).
# Reads files only.
report:
	BEFORE=$(BEFORE) AFTER=$(AFTER) $(BIN)/python -m bellhaven.report
