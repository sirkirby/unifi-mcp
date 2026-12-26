.PHONY: help sync build check test lint format format-check format-fix manifest generate site-catalog check-site-catalog api-action-catalog \
       check-api-action-catalog server-manifests skill-references check-skill-references check-generated \
       support-skills check-support-skills pre-commit ci core-test shared-test catalog-test protocol-smoke \
       protocol-smoke-no-sync docs-test check-doc-packages relay-test network-test protect-test access-test sitemanager-test innerspace-test drive-test home-test test-parallel \
       worker-install worker-test worker-typecheck worker-build worker-check docker-relay docker-build \
       docker-up docker-down docker-logs check-plugin-versions check-plugin-tool-refs dogfood

help:
	@echo "UniFi MCP Ecosystem — Top-Level Commands"
	@echo ""
	@echo "  make sync           Sync uv workspace (install/update all packages)"
	@echo "  make build          Build all deployable artifacts"
	@echo "  make check          Run full lint + drift + test checks"
	@echo "  make test           Run all tests (core + shared + all apps)"
	@echo "  make lint           Lint the full workspace"
	@echo "  make format         Format the full workspace"
	@echo "  make format-check   Check full-workspace formatting"
	@echo "  make format-fix     Auto-fix lint issues in the full workspace"
	@echo "  make generate       Regenerate committed generated artifacts"
	@echo "  make manifest       Regenerate tool manifests + skill references"
	@echo "  make api-action-catalog  Regenerate the API action catalog"
	@echo "  make check-generated  Check generated artifacts for drift"
	@echo "  make ci             Lint + generated drift checks + tests"
	@echo "  make server-manifests  Regenerate server.json for all apps (MCP Registry)"
	@echo "  make skill-references  Update skill tool tables from manifests"
	@echo "  make support-skills Generate product support-bundle skills"
	@echo "  make pre-commit     Format + generate + lint + test + drift checks"
	@echo "  make docs-test      Run documentation site contract tests"
	@echo "  make dogfood        Update main and the plugins your clients run from this folder"
	@echo ""
	@echo "  make docker-build   Build all Docker images"
	@echo "  make docker-up      Start all servers (docker compose)"
	@echo "  make docker-down    Stop all servers"
	@echo "  make docker-logs    Tail logs from all servers"
	@echo ""
	@echo "  make core-test      Run unifi-core tests only"
	@echo "  make shared-test    Run unifi-mcp-shared tests only"
	@echo "  make catalog-test   Run the root tests/ suite (generation, release and harness contracts)"
	@echo "  make protocol-smoke Run MCP protocol conformance smoke tests"
	@echo "  make worker-build   Install worker deps + typecheck Worker app"
	@echo "  make worker-check   Run worker CLI tests + TypeScript checks"

sync: worker-install
	uv sync --all-packages

build: docker-build worker-build

check: format-check lint check-generated test worker-typecheck

core-test:
	# --all-extras, not a named extra: the suite spans tests/network (aiounifi),
	# tests/protect (uiprotect) and tests/access (py-unifi-access), and naming one
	# installs that extra's deps while leaving the others' collection to fail.
	uv run --package unifi-core --all-extras pytest packages/unifi-core/tests -v

shared-test:
	uv run --package unifi-mcp-shared pytest packages/unifi-mcp-shared/tests -v

catalog-test:
	uv run --all-packages pytest tests/ -v

check-doc-packages:
	uv run python scripts/check_package_descriptions.py

docs-test:
	node --test tests/docs/star-count.test.mjs
	uv run python testsupport/run_unittest.py -s tests/docs -p 'test_*.py' -v

test:
	uv sync --all-packages
	UV_NO_SYNC=1 $(MAKE) -j4 test-parallel
	$(MAKE) -C apps/api test

test-parallel: core-test shared-test catalog-test docs-test relay-test protocol-smoke-no-sync worker-test \
               network-test protect-test access-test sitemanager-test innerspace-test drive-test home-test

network-test:
	$(MAKE) -C apps/network test

protect-test:
	$(MAKE) -C apps/protect test

access-test:
	$(MAKE) -C apps/access test

sitemanager-test:
	$(MAKE) -C apps/sitemanager test

innerspace-test:
	$(MAKE) -C apps/innerspace test

drive-test:
	$(MAKE) -C apps/drive test

home-test:
	uv run --all-packages --directory apps/home pytest -q

lint:
	uv run ruff check .

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .

format-fix:
	uv run ruff format .
	uv run ruff check . --fix

generate: manifest support-skills worker-page

manifest:
	$(MAKE) -C apps/network manifest
	$(MAKE) -C apps/protect manifest
	$(MAKE) -C apps/access manifest
	$(MAKE) -C apps/sitemanager manifest
	$(MAKE) -C apps/innerspace manifest
	$(MAKE) -C apps/drive manifest
	$(MAKE) api-action-catalog
	$(MAKE) skill-references
	$(MAKE) server-manifests
	$(MAKE) site-catalog

site-catalog:
	uv run python scripts/generate_site_catalog.py

check-site-catalog:
	uv run python scripts/generate_site_catalog.py --check

api-action-catalog:
	uv run --package unifi-api-server python scripts/generate_api_action_catalog.py

check-api-action-catalog:
	uv run --package unifi-api-server python scripts/generate_api_action_catalog.py --check

server-manifests:
	$(MAKE) -C apps/network server-manifest
	$(MAKE) -C apps/protect server-manifest
	$(MAKE) -C apps/access server-manifest
	$(MAKE) -C apps/sitemanager server-manifest
	$(MAKE) -C apps/innerspace server-manifest
	$(MAKE) -C apps/drive server-manifest

skill-references:
	python3 scripts/generate_skill_references.py

check-skill-references:
	python3 scripts/generate_skill_references.py --check

support-skills:
	uv run python scripts/generate_support_skills.py

check-support-skills:
	uv run python scripts/generate_support_skills.py --check

PLUGIN_VERSION_BASE ?= origin/main

check-plugin-versions:
	python3 scripts/plugin_versions.py check --base "$(PLUGIN_VERSION_BASE)"

check-plugin-tool-refs:
	python3 scripts/plugin_tool_refs.py

# The home's control page, which the Worker serves too.
worker-page:
	uv run --package unifi-mcp-home python scripts/generate_worker_page.py

check-worker-page:
	uv run --package unifi-mcp-home python scripts/generate_worker_page.py --check

check-generated: check-site-catalog check-skill-references check-api-action-catalog check-support-skills check-worker-page

dogfood:
	uv run --no-project --quiet python scripts/dogfood.py

relay-test:
	uv run --package unifi-mcp-relay pytest packages/unifi-mcp-relay/tests -v

protocol-smoke:
	uv sync --all-packages
	UV_NO_SYNC=1 $(MAKE) protocol-smoke-no-sync

protocol-smoke-no-sync:
	uv run --no-sync --package unifi-network-mcp python scripts/smoke_mcp_metadata.py --server all --registration-mode all --client-mode all

worker-install:
	npm ci --prefix apps/worker
	npm ci --prefix apps/worker/worker

worker-typecheck: worker-install
	npm run --prefix apps/worker/worker typecheck

worker-test: worker-install
	npm run --prefix apps/worker test:all

worker-build: worker-typecheck

worker-check: worker-typecheck worker-test

docker-relay:
	docker build -f packages/unifi-mcp-relay/Dockerfile -t unifi-mcp-relay .

pre-commit:
	$(MAKE) check-plugin-versions
	$(MAKE) check-plugin-tool-refs
	$(MAKE) format
	$(MAKE) generate
	$(MAKE) lint
	$(MAKE) test
	$(MAKE) check-generated
	$(MAKE) worker-typecheck

ci: check

docker-build:
	docker compose -f docker/docker-compose.yml build

docker-up:
	docker compose -f docker/docker-compose.yml up --build -d

docker-down:
	docker compose -f docker/docker-compose.yml down

docker-logs:
	docker compose -f docker/docker-compose.yml logs -f
