#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_root"

awk '
  /^[[:space:]]*(-[[:space:]]+)?uses:/ {
    if ($0 !~ /@[0-9a-f]{40}([[:space:]]+#.*)?$/) {
      print "unpinned action: " $0
      failed = 1
    }
  }
  END {
    exit failed
  }
' .github/workflows/*.yml

echo "PASS: all GitHub Actions references are pinned to 40-character commit SHAs"
