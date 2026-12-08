.PHONY: install test lint format clean migrate serve

PYTHON ?= python
PIP ?= pip

install:
	$(PIP) install -e ".[dev]"

test:
	$(PYTHON) -m pytest

lint:
	$(PYTHON) -m ruff check src/ tests/
	$(PYTHON) -m ruff format --check src/ tests/
	$(PYTHON) -m mypy src/

format:
	$(PYTHON) -m ruff format src/ tests/

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name *.egg-info -exec rm -rf {} + 2>/dev/null || true
	rm -rf build/ dist/ .eggs/ .mypy_cache/ .pytest_cache/ .tox/ .coverage htmlcov/

migrate:
	$(PYTHON) -m newtech migrate-local

serve:
	$(PYTHON) -m newtech serve
