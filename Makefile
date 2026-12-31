.DEFAULT_GOAL := help
IMAGE ?= ghcr.io/leejianrong/guestbook
TAG ?= dev

.PHONY: help dev test lint image

help: ## List the targets
	@awk -F':.*## ' '/^[a-z-]+:.*## /{printf "  make %-8s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

dev: ## Run locally on free ports with a throwaway database (needs podman)
	@uv run --locked python scripts/with_postgres.py DATABASE_URL python -m guestbook --dev

test: ## Run all tests with a throwaway database (needs podman)
	uv run --locked python scripts/with_postgres.py TEST_DATABASE_URL pytest -q

lint: ## Check style and formatting
	uv run --locked ruff check .
	uv run --locked ruff format --check .

image: ## Build the container image with podman
	podman build -t $(IMAGE):$(TAG) .
