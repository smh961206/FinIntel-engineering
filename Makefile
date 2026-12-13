SHELL := /bin/sh

.PHONY: bootstrap lint typecheck test build contracts audit licenses sbom supply-chain ci-pins check ci images smoke-images

bootstrap:
	cd backend && uv sync --locked --all-extras --dev
	pnpm --dir apps/web install --frozen-lockfile

lint:
	cd backend && uv run --frozen ruff check .
	cd backend && uv run --frozen ruff format --check .
	pnpm --dir apps/web run lint
	pnpm --dir apps/web run format:check

typecheck:
	cd backend && uv run --frozen mypy src tests
	pnpm --dir apps/web run typecheck

test:
	cd backend && uv run --frozen pytest
	pnpm --dir apps/web run test

build:
	cd backend && uv lock --check
	cd backend && uv build
	pnpm --dir apps/web run build

contracts:
	cd backend && uv run --frozen python ../scripts/validate_ai_contracts.py
	cd backend && uv run --frozen python ../scripts/validate_runtime_contracts.py
	cd backend && uv run --frozen python ../scripts/validate_final_design.py

audit:
	./scripts/audit_dependencies.sh

licenses:
	./scripts/generate_license_inventory.sh

sbom:
	./scripts/generate_sbom.sh

supply-chain: audit licenses sbom

ci-pins:
	./scripts/check_ci_pins.sh

check: ci-pins lint typecheck test build contracts

ci: check supply-chain

images:
	./scripts/build_images.sh

smoke-images:
	./scripts/smoke_images.sh
