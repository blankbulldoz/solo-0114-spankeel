#!/usr/bin/env bash
# =============================================================================
# Spankeel independent black-box concurrency verification — one-command entry.
#
# Brings up the REAL stack from the repository compose.yaml (3 independent
# PostgreSQLs, control DB, Redis Streams bus, gateway, mirror) under a dedicated
# Compose project, then runs the verifier from its OWN client container
# (verify/Dockerfile.client, stdlib-only, no shared code with keel/):
#
#   1. fault-proxy container injects one lost first response + one slow delay;
#   2. verifier container executes the legal case (timeout -> same request
#      redelivery recovers the original receipt; old credential rejected after
#      address reuse; shelf one-switch; deep-slot concurrency; p99);
#   3. fixtures.py emits the two same-schema faulty evidences;
#   4. check.py audits clean + faulty evidence against the live two stations and
#      writes first-counterexample reports.
#
# Artifacts land in verify/out/ (also mounted into the containers at /out).
#
# Environment:
#   KEEL_PORT         host port for the gateway (default 18114)
#   COMPOSE_PROJECT   compose project name (default spankeel-verify)
#   RESET_VOLUMES=1   down -v before the run (default 1; set 0 to reuse state)
#   VERIFY_DURATION   concurrency phase seconds (default 12)
#   DOWN_AFTER=1      tear the stack down after the checks (default 0)
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
export REPO_ROOT
export KEEL_PORT="${KEEL_PORT:-18114}"
export VERIFY_PROXY_PORT="${VERIFY_PROXY_PORT:-18120}"
PROJECT="${COMPOSE_PROJECT:-spankeel-verify}"
export VERIFY_DURATION="${VERIFY_DURATION:-12}"

OUT="$REPO_ROOT/verify/out"
mkdir -p "$OUT"
# Fresh per-run client-side logs; evidence files are overwritten by the run.
rm -f "$OUT/timeline.jsonl" "$OUT/proxy-timeline.jsonl" \
      "$OUT/evidence-clean.json" "$OUT/evidence-fault-wrongful-return.json" \
      "$OUT/evidence-fault-missing-confirmed.json" "$OUT/check-report-"*.json \
      "$OUT/fixture-expect-"*.json "$OUT/fixture-manifest.json" 2>/dev/null || true

DC=(docker compose -p "$PROJECT" --project-directory "$REPO_ROOT"
    -f "$REPO_ROOT/compose.yaml" -f "$REPO_ROOT/verify/compose.verify.yml")

echo "==> [1/6] reset previous verification project (RESET_VOLUMES=${RESET_VOLUMES:-1})"
if [ "${RESET_VOLUMES:-1}" = "1" ]; then
  "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
fi

echo "==> [2/6] build and start real stack + fault proxy (gateway port $KEEL_PORT)"
"${DC[@]}" up -d --build --wait --wait-timeout 120 gateway mirror fault-proxy

echo "==> [3/6] run independent verifier client container"
set +e
"${DC[@]}" run --rm --no-deps verifier
RUN_RC=$?
set -e
echo "verifier exit code: $RUN_RC"
if [ ! -f "$OUT/evidence-clean.json" ]; then
  echo "ERROR: evidence-clean.json was not produced" >&2
  exit 1
fi

echo "==> [4/6] build same-schema faulty evidence fixtures"
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.fixtures --in /out/evidence-clean.json --out-dir /out

echo "==> [5/6] verify clean evidence against the live two stations"
set +e
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.check --evidence /out/evidence-clean.json \
  --base http://gateway:8080 --out /out/check-report-clean.json
CLEAN_RC=$?

echo "==> [6/6] verify the two faulty evidences (expect seeded first counterexamples)"
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.check --evidence /out/evidence-fault-wrongful-return.json \
  --base http://gateway:8080 --expect-manifest /out/fixture-expect-wrongful-return.json \
  --out /out/check-report-fault-wrongful-return.json
RET_RC=$?
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.check --evidence /out/evidence-fault-missing-confirmed.json \
  --base http://gateway:8080 --expect-manifest /out/fixture-expect-missing-confirmed.json \
  --out /out/check-report-fault-missing-confirmed.json
MISS_RC=$?

echo "==> [6b/6] offline audits using the clean evidence's embedded two-station ledger"
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.check --evidence /out/evidence-fault-wrongful-return.json \
  --truth /out/evidence-clean.json --expect-manifest /out/fixture-expect-wrongful-return.json \
  --out /out/check-report-fault-wrongful-return-truth.json
RET_TRUTH_RC=$?
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.check --evidence /out/evidence-fault-missing-confirmed.json \
  --truth /out/evidence-clean.json --expect-manifest /out/fixture-expect-missing-confirmed.json \
  --out /out/check-report-fault-missing-confirmed-truth.json
MISS_TRUTH_RC=$?
set -e

echo "==> render VERIFICATION-REPORT.md"
"${DC[@]}" run --rm --no-deps verifier \
  python -m keel_verify.summarize --out-dir /out

echo
echo "==================== verification summary ===================="
python3 - "$OUT" <<'PY'
import json, os, sys
out = sys.argv[1]
def load(name):
    p = os.path.join(out, name)
    return json.load(open(p)) if os.path.exists(p) else None
ev = load("evidence-clean.json")
if ev:
    print("clean verdict:", ev["verdict"]["status"],
          f"({sum(c['ok'] for c in ev['checks'])}/{len(ev['checks'])} checks ok)")
    perf = ev["performance"]["concurrency_workers"]["overall"]
    print(f"worker write p99={perf['p99_ms']} ms (n={perf['n']}, budget 250)")
for name, label in [("check-report-clean.json", "clean check"),
                    ("check-report-fault-wrongful-return.json", "faulty-return check"),
                    ("check-report-fault-missing-confirmed.json", "faulty-missing check")]:
    r = load(name)
    if r:
        print(f"{label}: verdict={r['verdict']} contradictions={r['contradiction_count']}")
        for cls, ce in r.get("first_counterexamples", {}).items():
            print(f"   FIRST {cls}: request={ce.get('request')} address={ce.get('address')}")
        if "expectation" in r:
            print("   expectation met:", r["expectation"]["met"])
print("artifacts in", out)
for fn in sorted(os.listdir(out)):
    print("  -", fn)
PY

echo
echo "exit codes: runner=$RUN_RC clean_check=$CLEAN_RC return_fixture=$RET_RC missing_fixture=$MISS_RC"
echo "            offline truth: return=$RET_TRUTH_RC missing=$MISS_TRUTH_RC"

if [ "${DOWN_AFTER:-0}" = "1" ]; then
  "${DC[@]}" down -v --remove-orphans || true
fi

# Gate: the legal run and the clean audit must pass; each faulty fixture must be
# caught at its seeded first counterexample both live and offline (check exits 0
# when the expectation manifest is met).
if [ "$RUN_RC" -ne 0 ] || [ "$CLEAN_RC" -ne 0 ] || [ "$RET_RC" -ne 0 ] || [ "$MISS_RC" -ne 0 ] \
   || [ "$RET_TRUTH_RC" -ne 0 ] || [ "$MISS_TRUTH_RC" -ne 0 ]; then
  echo "VERIFICATION GATE: FAILED" >&2
  exit 1
fi
echo "VERIFICATION GATE: PASSED"
