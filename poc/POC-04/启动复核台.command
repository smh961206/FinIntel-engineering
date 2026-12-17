#!/bin/zsh
set -e
cd "$(dirname "$0")"
if ! command -v node >/dev/null && [[ -s "$HOME/.nvm/nvm.sh" ]]; then
  source "$HOME/.nvm/nvm.sh"
fi
set -u
../../apps/web/node_modules/.bin/tsc -p review/tsconfig.json
exec .venv/bin/python -m finintel_poc04.desk_server --open
