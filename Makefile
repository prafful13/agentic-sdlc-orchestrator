.PHONY: sync lint format test check clean

sync:
	uv sync --all-groups

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

format:
	uv run ruff format src tests
	uv run ruff check --fix src tests

test:
	uv run pytest -v

check: lint test

clean:
	rm -rf .pytest_cache .ruff_cache dist build *.egg-info
