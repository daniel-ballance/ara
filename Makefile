SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

# Configurable overrides (e.g. `make web AGENT=py MODEL=chatgpt:gpt-6.1-terra PORT=8080`)
UV ?= uv
PNPM ?= pnpm
EXTRAS ?= all
AGENT ?=
MODEL ?=
HOST ?= 127.0.0.1
PORT ?= 8000
TOKEN ?=
MODE ?=
PYTEST_ARGS ?=

WEB_SOURCES := $(shell find ara-ui/src ara-web/src -type f 2>/dev/null) \
	ara-ui/package.json ara-web/index.html ara-web/package.json ara-web/svelte.config.js ara-web/tsconfig.json ara-web/vite.config.ts

ARA_COMMON_FLAGS := \
	$(if $(AGENT),--agent "$(AGENT)") \
	$(if $(MODEL),--model "$(MODEL)") \
	$(if $(MODE),--permission-mode "$(MODE)")

ARA_SERVE_FLAGS := \
	$(ARA_COMMON_FLAGS) \
	--host "$(HOST)" \
	--port "$(PORT)" \
	$(if $(TOKEN),--token "$(TOKEN)")

.PHONY: help setup sync web-install web-build web-check web-test app-check app-test app-build web serve dev tui providers list test check hygiene shims clean laminar-up laminar-down laminar-status infra-ops-up infra-ops-seed infra-ops-down infra-ops-status

##@ General
help: ## Show this help message
	@awk 'BEGIN {FS = ":.*##"; printf "\n\033[1mAra Makefile\033[0m\n"} \
		/^##@/ { printf "\n\033[1;36m%s\033[0m\n", substr($$0, 5) } \
		/^[a-zA-Z0-9_-]+:.*##/ { printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2 } \
		END { printf "\n\033[2mOverrides: AGENT=py MODEL=chatgpt:gpt-6.1-terra HOST=0.0.0.0 PORT=8000 TOKEN=... MODE=auto EXTRAS=all\033[0m\n\n" }' $(MAKEFILE_LIST)

##@ Setup & Build
setup: sync web-install web-build ## Full setup after clone/pull (Python workspace + web UI build)

sync: ## Sync Python workspace with uv (override via EXTRAS=...)
	$(UV) sync --extra $(EXTRAS)

node_modules/.pnpm/lock.yaml: pnpm-lock.yaml
	$(PNPM) install --frozen-lockfile
	@touch $@

ara-web/dist/index.html: node_modules/.pnpm/lock.yaml $(WEB_SOURCES)
	$(PNPM) --filter ara-web run build

web-install: ## Install pnpm workspace dependencies (ara-ui, ara-web, ara-app)
	@if [ -f pnpm-lock.yaml ]; then \
		$(PNPM) install --frozen-lockfile; \
	else \
		$(PNPM) install; \
	fi

web-build: node_modules/.pnpm/lock.yaml ## Force-build Svelte 5 ara-web bundle into ara-web/dist/
	$(PNPM) --filter ara-web run build

web-check: node_modules/.pnpm/lock.yaml ## Type-check ara-web with svelte-check
	$(PNPM) --filter ara-web run check

web-test: node_modules/.pnpm/lock.yaml ## Run ara-web vitest unit tests
	$(PNPM) --filter ara-web test

app-check: node_modules/.pnpm/lock.yaml ## Type-check ara-app desktop shell
	$(PNPM) --filter ara-app run check

app-test: node_modules/.pnpm/lock.yaml ## Run ara-app vitest unit tests
	$(PNPM) --filter ara-app test

app-build: node_modules/.pnpm/lock.yaml ## Build ara-app Electron bundles into ara-app/out/
	$(PNPM) --filter ara-app run build

##@ Run & Develop
web: ara-web/dist/index.html ## Auto-rebuild web UI if sources changed, then start ara serve
	@echo "Serving Ara Web UI at http://$(HOST):$(PORT)/"
	$(UV) run ara serve $(ARA_SERVE_FLAGS)

serve: ## Start ara serve directly without checking/rebuilding ara-web/dist/
	$(UV) run ara serve $(ARA_SERVE_FLAGS)

dev: node_modules/.pnpm/lock.yaml ## Run ara serve + Vite HMR dev server (http://localhost:5173)
	@set -euo pipefail; \
	$(UV) run ara serve $(ARA_SERVE_FLAGS) & \
	SERVER_PID=$$!; \
	trap 'kill $$SERVER_PID 2>/dev/null || true; wait $$SERVER_PID 2>/dev/null || true' EXIT INT TERM; \
	echo "Backend: http://$(HOST):$(PORT) | Vite HMR: http://localhost:5173"; \
	ARA_BACKEND_URL="http://$(HOST):$(PORT)" $(PNPM) --filter ara-web run dev

tui: ## Launch Ara's Textual TUI
	$(UV) run ara $(ARA_COMMON_FLAGS)

providers: ## Show provider installation and sign-in status
	$(UV) run ara providers

list: ## List available YAML agent specs
	$(UV) run ara list

##@ Verify & Maintenance
test: ## Run pytest suite across all workspace packages (override via PYTEST_ARGS="-k ...")
	$(UV) run --extra $(EXTRAS) pytest $(PYTEST_ARGS)

hygiene: node_modules/.pnpm/lock.yaml ## Check architecture, lint, dead code and verification sync
	$(UV) run --extra $(EXTRAS) -- python3 scripts/hygiene-check.py
	$(UV) run --extra $(EXTRAS) ruff check ara-core ara-tui ara-mcp
	$(PNPM) --filter ara-web run lint
	$(PNPM) --filter ara-web run deadcode
	$(PNPM) --filter ara-app run lint
	./verification/check-sync.sh

check: hygiene web-check web-test web-build app-check app-test app-build test ## Run hygiene, web/app checks, pytest and git diff checks
	git diff --check

shims: ## Audit quarantined and co-located upstream shims
	rg "SHIM\(" ara-core/src/ ara-tui/src/ ara-mcp/src/

##@ Observability (Laminar in Docker)
laminar-up: ## Start self-hosted Laminar in Docker/Podman (UI :5667, OTLP/API :8001)
	./scripts/laminar-docker.sh up

laminar-down: ## Stop self-hosted Laminar containers (preserves volumes)
	./scripts/laminar-docker.sh down

laminar-status: ## Show self-hosted Laminar container and endpoint status
	./scripts/laminar-docker.sh status

##@ Battle-Test Lab (NetBox + Kestra in Docker)
infra-ops-up: ## Start NetBox (:8080) + Kestra (:8081) battle-test lab in Docker/Podman
	./scripts/infra-ops-docker.sh up

infra-ops-seed: ## Idempotently seed NetBox + Kestra Phase 0 correlation fixtures
	./scripts/infra-ops-docker.sh seed

infra-ops-down: ## Stop NetBox + Kestra lab containers (preserves volumes)
	./scripts/infra-ops-docker.sh down

infra-ops-status: ## Show NetBox + Kestra lab container and endpoint status
	./scripts/infra-ops-docker.sh status

clean: ## Remove generated web build and cache artifacts
	rm -rf ara-web/dist .pytest_cache
