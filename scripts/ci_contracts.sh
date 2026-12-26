#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python scripts/validate_ai_contracts.py
python scripts/validate_runtime_contracts.py
python scripts/validate_final_design.py
python scripts/adr_relations.py --check
