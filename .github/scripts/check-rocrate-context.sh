#!/usr/bin/env bash
# Advisory only: never update the pinned context from a network response.
set -euo pipefail

url=https://w3id.org/ro/crate/1.3/context
pinned=myocyte/toxtempass/tests/fixtures/ro-crate-1.3.jsonld
remote=$(mktemp)
trap 'rm -f "$remote"' EXIT

report() {
  echo "$1"
  if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    printf '### [RO-Crate 1.3 context](%s)\n\n%s\n' "$url" "$1" >> "$GITHUB_STEP_SUMMARY"
  fi
}

warn() {
  echo "::warning title=RO-Crate 1.3 context::$1"
  report "Warning: $1"
  exit 0
}

# A broken local fixture is a repository error, not an upstream outage.
shape='length == 1 and (.[0] | .["@id"] == $url and (."@context" | type == "object" and length > 0))'
jq -es --arg url "$url" "$shape" "$pinned" >/dev/null

if ! curl --silent --show-error --fail --location --proto '=https' \
    --connect-timeout 5 --max-time 20 --retry 2 --retry-all-errors --retry-delay 3 \
    --max-filesize 2097152 -H 'Accept: application/ld+json, application/json' \
    --output "$remote" "$url"; then
  warn "Could not retrieve $url after retries. Check availability and rerun this workflow."
fi

if ! jq -es --arg url "$url" "$shape" "$remote" >/dev/null 2>&1; then
  warn "The response is not a JSON document with the expected context ID and mappings."
fi

# Compare parsed mappings only, ignoring key order, whitespace and release metadata.
if ! jq -es '.[0]."@context" == .[1]."@context"' "$pinned" "$remote" >/dev/null; then
  warn "Upstream JSON-LD mappings differ from the pinned context. Review before updating the fixture."
fi
report 'The official context is reachable and its mappings match the pinned test fixture.'