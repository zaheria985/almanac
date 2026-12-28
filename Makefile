# almanac: quality gate and dev helper.
#
#   make test   lint + format check + types + tests with the coverage gate
#   make dev    API on :8000 (dev mode, reload; set ALMANAC_GATEWAY_URL to poll the gateway)

SERVER := server
UV     := cd $(SERVER) && uv run

.PHONY: test dev

test:
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) mypy
	$(UV) pytest --cov
	@echo "── all green ──"

dev:
	ALMANAC_DEV_MODE=1 $(UV) uvicorn almanac.main:app --reload --port 8000
