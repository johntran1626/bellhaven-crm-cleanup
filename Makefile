VENV := .venv
BIN := $(VENV)/bin

.PHONY: install check typecheck lint test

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
