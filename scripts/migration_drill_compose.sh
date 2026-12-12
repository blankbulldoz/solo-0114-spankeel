#!/usr/bin/env bash
# Reproduce the r006 two-site native-integer-range migration drill on the
# canonical Docker Compose topology (control + flint + mica + bus + gateway +
# mirror).  Evidence is written to ./evidence/migration on the host and the
# aggregate verdict is in evidence/migration/summary.json + REPORT.md.
#
# Usage: scripts/migration_drill_compose.sh [sustain_seconds]
set -euo pipefail
cd "$(dirname "$0")/.."

SUSTAIN="${1:-8}"
PORT="${KEEL_PORT:-18114}"
EVID_IN=/srv/evidence/migration
DC="${DC:-docker compose}"
RUN=("$DC" run --rm -T --no-deps
      -v "$PWD/evidence:/srv/evidence"
      -e "KEEL_EVIDENCE_DIR=$EVID_IN"
      driver)

wait_health () {
  for i in $(seq 1 90); do
    curl -fsS -m 2 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1 && return 0
    sleep 1
  done
  echo "gateway health did not become ready on port ${PORT}" >&2
  $DC logs --tail 80 gateway >&2 || true
  exit 1
}

echo "==> build and start the current stack"
KEEL_PORT="$PORT" $DC up -d --build --wait --wait-timeout 240 gateway mirror
wait_health

echo "==> 1/8 build the real data volume with the lo/hi version contract"
"${RUN[@]}" python -m keel.migration_drill seed
"${RUN[@]}" python -m keel.migration_drill baseline

echo "==> 2/8 upgrade site #1 (mica) to native int4range; prove rerun idempotency"
"${RUN[@]}" python -m keel.migrate --site mica --evidence-dir "$EVID_IN"
"${RUN[@]}" python -m keel.migration_drill chain-snapshot --site mica --label mig-run1-post >/dev/null
"${RUN[@]}" python -m keel.migrate --site mica --evidence-dir "$EVID_IN"
"${RUN[@]}" python -m keel.migration_drill chain-snapshot --site mica --label mig-run2-post >/dev/null
"${RUN[@]}" python -m keel.migration_drill chain-diff --site mica --a mig-run1-post --b mig-run2-post

echo "==> 3/8 restart gateway/mirror so the range dialect is picked up"
$DC restart gateway mirror
wait_health

echo "==> 4/8 continuous 4 shelf + 2 deep clients; switch flint->mica->flint"
"${RUN[@]}" python -m keel.migration_drill load --sustain "$SUSTAIN"

echo "==> 5/8 upgrade site #2 (flint, the rollback target) + idempotency"
"${RUN[@]}" python -m keel.migration_drill chain-snapshot --site flint --label mig-run1-pre >/dev/null
"${RUN[@]}" python -m keel.migrate --site flint --evidence-dir "$EVID_IN"
"${RUN[@]}" python -m keel.migration_drill chain-snapshot --site flint --label mig-run1-post >/dev/null
"${RUN[@]}" python -m keel.migrate --site flint --evidence-dir "$EVID_IN"
"${RUN[@]}" python -m keel.migration_drill chain-snapshot --site flint --label mig-run2-post >/dev/null
"${RUN[@]}" python -m keel.migration_drill chain-diff --site flint --a mig-run1-post --b mig-run2-post

echo "==> 6/8 restart and run the final equivalence battery on fully migrated flint"
$DC restart gateway mirror
wait_health
"${RUN[@]}" python -m keel.migration_drill battery --phase final

echo "==> 7/8 native range semantics proof and aggregate REPORT.md"
"${RUN[@]}" python -m keel.range_evidence
"${RUN[@]}" python -m keel.migration_drill verify

echo "==> 8/8 done. See evidence/migration/REPORT.md and summary.json"
