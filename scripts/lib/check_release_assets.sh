#!/bin/bash
# Validate the GitHub release asset inventory on stdin before publishing.
# Expected names come from scripts/lib/release_assets.txt, the single source of truth.
set -euo pipefail

tag="$1"
manifest="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_assets.txt"

expected_names=$(jq -R --arg tag "$tag" 'select(length > 0 and (startswith("#") | not)) | gsub("<tag>"; $tag)' "$manifest" | jq -s .)
expected_count=$(jq 'length' <<< "$expected_names")
[ "$expected_count" -gt 0 ] || { echo "No expected assets listed in $manifest" >&2; exit 1; }

jq -e --argjson expected "$expected_names" '
  (.assets | type == "array") and
  (.assets | all(.state == "uploaded" and (.size | type == "number" and . > 0))) and
  (([.assets[].name] | sort) == ($expected | sort))
' >/dev/null || { echo "Expected exactly $expected_count uploaded, non-empty assets for $tag" >&2; exit 1; }
