SHELL := /bin/sh
PLATFORM ?= $(if $(FININTEL_BUILD_PLATFORM),$(FININTEL_BUILD_PLATFORM),linux/arm64)

.PHONY: bootstrap lint typecheck test test-db test-compose db-migrate db-check build contracts audit licenses sbom image-sbom supply-chain ci-pins check ci images compose-config smoke-images smoke-media scan-images security-gate release-check

bootstrap:
	cd backend && uv sync --locked --all-extras --dev
	pnpm --dir apps/web install --frozen-lockfile

lint:
	cd backend && uv run --frozen ruff check .
	cd backend && uv run --frozen ruff format --check .
	pnpm --dir apps/web run lint
	pnpm --dir apps/web run format:check

typecheck:
	cd backend && uv run --frozen --extra browser mypy src tests
	pnpm --dir apps/web run typecheck

test:
	cd backend && uv run --frozen --extra browser pytest
	cd backend && uv run --frozen pytest -q ../scripts/test_runtime_baseline.py ../scripts/test_runtime_watch.py ../scripts/test_task_context.py \
		../scripts/test_adr_relations.py ../scripts/test_ui_docs.py ../scripts/test_evidence_archive.py ../scripts/test_repo_audit.py \
		../scripts/test_check_task_consistency.py
	pnpm --dir apps/web run test

test-db:
	./scripts/db_m003.sh

test-compose:
	./scripts/m003_compose_gate.sh

db-migrate:
	./scripts/db_migrate.sh

db-check:
	cd backend && uv run --frozen alembic -c alembic.ini check

build:
	cd backend && uv lock --check
	cd backend && uv build
	pnpm --dir apps/web run build

contracts:
	cd backend && uv run --frozen python ../scripts/adr_relations.py --check
	cd backend && uv run --frozen python -B ../scripts/check_task_consistency.py
	cd backend && uv run --frozen python ../scripts/validate_openapi_official.py
	cd backend && uv run --frozen python ../scripts/validate_ai_contracts.py
	cd backend && uv run --frozen python ../scripts/validate_runtime_contracts.py
	cd backend && uv run --frozen python ../scripts/validate_final_design.py
	pnpm --dir apps/web api:check

audit:
	./scripts/audit_dependencies.sh

licenses:
	./scripts/generate_license_inventory.sh

sbom:
	./scripts/generate_sbom.sh

image-sbom:
	FININTEL_BUILD_PLATFORM=$(PLATFORM) ./scripts/generate_image_sbom.sh

supply-chain: audit licenses sbom

ci-pins:
	./scripts/check_ci_pins.sh

check: ci-pins lint typecheck test build contracts

ci: check supply-chain

images:
	FININTEL_BUILD_PLATFORM=$(PLATFORM) ./scripts/build_images.sh

compose-config:
	./scripts/compose_config_check.sh

smoke-images:
	FININTEL_BUILD_PLATFORM=$(PLATFORM) ./scripts/smoke_images.sh

smoke-media:
	FININTEL_BUILD_PLATFORM=$(PLATFORM) ./scripts/smoke_collector_media.sh

scan-images:
	cd backend && uv run --frozen python -m finintel.security.scan_images --repo-root .. --platform $(PLATFORM)

security-gate:
	cd backend && uv run --frozen python -m finintel.security.gate --repo-root .. --platform $(PLATFORM)

release-check:
	$(MAKE) check
	$(MAKE) test-db
	$(MAKE) test-compose
	$(MAKE) supply-chain
	$(MAKE) compose-config
	$(MAKE) images
	$(MAKE) image-sbom
	$(MAKE) smoke-images
	$(MAKE) smoke-media
	$(MAKE) scan-images
	$(MAKE) security-gate
