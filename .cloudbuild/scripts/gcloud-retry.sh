#!/usr/bin/env bash
# Previews for different PRs update the same Cloud Run job and services. Cloud Run
# aborts the loser of two simultaneous updates, so retry only that conflict.
set -uo pipefail

errors="$(mktemp)"
trap 'rm -f "${errors}"' EXIT

for attempt in 1 2 3 4 5; do
  gcloud "$@" 2> >(tee "${errors}" >&2)
  status=$?
  [[ ${status} -eq 0 ]] && exit 0
  sleep 1 # let tee flush before reading what it wrote
  grep -qE 'ABORTED|Conflict for resource' "${errors}" || exit "${status}"
  echo "Cloud Run update conflict on attempt ${attempt}" >&2
  sleep $((attempt * 15 + RANDOM % 10))
done
exit "${status}"
