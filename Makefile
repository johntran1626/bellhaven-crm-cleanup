VENV := .venv
BIN := $(VENV)/bin

.PHONY: install check typecheck lint test dryrun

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

# Classify every Bellhaven-related account from data/raw/. Writes nothing.
dryrun:
	$(BIN)/python -m bellhaven.dryrun
