SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

# Configurable overrides (e.g. `make web AGENT=py MODEL=chatgpt:gpt-6.1-terra PORT=8080`)
UV ?= uv
NPM ?= npm
EXTRAS ?= all
AGENT ?=
MODEL ?=
HOST ?= 127.0.0.1
PORT ?= 8000
TOKEN ?=
MODE ?=
PYTEST_ARGS ?=

WEB_SOURCES := $(shell find web/src -type f 2>/dev/null) \
	web/index.html web/package.json web/svelte.config.js web/tsconfig.json web/vite.config.ts

ARA_COMMON_FLAGS := \
	$(if $(AGENT),--agent "$(AGENT)") \
	$(if $(MODEL),--model "$(MODEL)") \
	$(if $(MODE),--permission-mode "$(MODE)")

ARA_SERVE_FLAGS := \
	$(ARA_COMMON_FLAGS) \
	--host "$(HOST)" \
	--port "$(PORT)" \
	$(if $(TOKEN),--token "$(TOKEN)")

.PHONY: help setup sync web-install web-build web-check web-test web serve dev tui providers list test check shims clean

##@ General
help: ## Show this help message
	@awk 'BEGIN {FS = ":.*##"; printf "\n\033[1mAra Makefile\033[0m\n"} \
		/^##@/ { printf "\n\033[1;36m%s\033[0m\n", substr($$0, 5) } \
		/^[a-zA-Z0-9_-]+:.*##/ { printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2 } \
		END { printf "\n\033[2mOverrides: AGENT=py MODEL=chatgpt:gpt-6.1-terra HOST=0.0.0.0 PORT=8000 TOKEN=... MODE=auto EXTRAS=all\033[0m\n\n" }' $(MAKEFILE_LIST)

##@ Setup & Build
setup: sync web-install web-build ## Full setup after clone/pull (Python deps + web UI build)

sync: ## Sync Python environment with uv (override via EXTRAS=...)
	$(UV) sync --extra $(EXTRAS)

web/node_modules/.package-lock.json: web/package-lock.json
	(cd web && $(NPM) ci)
	@touch $@

web/dist/index.html: web/node_modules/.package-lock.json $(WEB_SOURCES)
	(cd web && $(NPM) run build)

web-install: ## Install ara-web npm dependencies
	@if [ -f web/package-lock.json ]; then \
		(cd web && $(NPM) ci); \
	else \
		(cd web && $(NPM) install); \
	fi

web-build: web/node_modules/.package-lock.json ## Force-build Svelte 5 ara-web bundle into web/dist/
	(cd web && $(NPM) run build)

web-check: web/node_modules/.package-lock.json ## Type-check ara-web with svelte-check
	(cd web && $(NPM) run check)

web-test: web/node_modules/.package-lock.json ## Run ara-web vitest unit tests
	(cd web && $(NPM) test)

##@ Run & Develop
web: web/dist/index.html ## Auto-rebuild web UI if sources changed, then start ara serve
	@echo "Serving Ara Web UI at http://$(HOST):$(PORT)/"
	$(UV) run ara serve $(ARA_SERVE_FLAGS)

serve: ## Start ara serve directly without checking/rebuilding web/dist/
	$(UV) run ara serve $(ARA_SERVE_FLAGS)

dev: web/node_modules/.package-lock.json ## Run ara serve + Vite HMR dev server (http://localhost:5173)
	@set -euo pipefail; \
	$(UV) run ara serve $(ARA_SERVE_FLAGS) & \
	SERVER_PID=$$!; \
	trap 'kill $$SERVER_PID 2>/dev/null || true; wait $$SERVER_PID 2>/dev/null || true' EXIT INT TERM; \
	echo "Backend: http://$(HOST):$(PORT) | Vite HMR: http://localhost:5173"; \
	(cd web && ARA_BACKEND_URL="http://$(HOST):$(PORT)" $(NPM) run dev)

tui: ## Launch Ara's Textual TUI
	$(UV) run ara $(ARA_COMMON_FLAGS)

providers: ## Show provider installation and sign-in status
	$(UV) run ara providers

list: ## List available YAML agent specs
	$(UV) run ara list

##@ Verify & Maintenance
test: ## Run pytest suite (override via PYTEST_ARGS="-k ...")
	$(UV) run pytest $(PYTEST_ARGS)

check: web-check web-test web-build test ## Run full verification (svelte-check, vitest, web build, pytest, git diff)
	git diff --check

shims: ## Audit quarantined and co-located upstream shims
	rg "SHIM\(" src/

clean: ## Remove generated web build and cache artifacts
	rm -rf web/dist .pytest_cache
