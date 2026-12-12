"""Generate two SAME-SCHEMA faulty evidence files from a clean run.

The mutations are deliberate and minimal so the independent checker must point
at exactly one first counterexample per error class:

  * evidence-fault-wrongful-return.json
      The client timeline record for the old-credential return
      (`scenarios.legitimate...old_credential_return.request`) is rewritten from
      the true 409 `invalid_phase` into a fabricated 200 success receipt. The
      request never enters either station chain; joining the old grip to its
      original address reveals the new credential reusing that address ->
      first `wrongful_return` counterexample carries request number + address.

  * evidence-fault-missing-confirmed.json
      The confirmed receipt of the new credential at the reused address
      (`...address_reuse_new_credential.confirm_request`) is removed from the
      evidence's booked ledger index and confirmed-request list. It still
      exists identically in BOTH persistent station chains -> first
      `missing_confirmed_receipt` counterexample.

Also writes fixture-expect-*.json manifests consumed by `check.py --expect-manifest`.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from typing import Any

from . import EVIDENCE_SCHEMA


def load(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def dump(obj: dict[str, Any], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def find_entry(evidence: dict[str, Any], request: str) -> dict[str, Any]:
    for entry in evidence["timeline"]:
        if entry.get("logical_request") == request and entry.get("kind") == "http_attempt":
            return entry
    raise KeyError(f"timeline entry for {request} not found")


def make_wrongful_return(clean: dict[str, Any], out_dir: str) -> tuple[str, dict[str, Any]]:
    ev = copy.deepcopy(clean)
    fact = ev["scenarios"]["legitimate_lost_redelivery_and_reuse"]
    bad = fact["old_credential_return"]
    req = bad["request"]
    addr = bad["address"]
    old_grip = bad["old_grip"]
    new_grip = bad["new_grip_at_address"]
    owner_old = fact["lost_first_send"]["owner"]
    r1_seq = fact["redelivery"]["sequence"]

    entry = find_entry(ev, req)
    original_lost = ev["ledger_index"]["shelf"][fact["lost_first_send"]["request"]]
    original_deadline = original_lost["changes"][0]["deadline"]
    # Falsify the client-observed outcome: claim the old credential's return
    # was accepted and fabricate a release receipt for the old grip record.
    fabricated_receipt = {
        "request": req,
        "sequence": 9_000_001,  # deliberately beyond the real chain: no such event
        "epoch": fact["redelivery"]["epoch"],
        "site": fact["redelivery"]["site"],
        "policy_revision": 1,
        "action": "release",
        "changes": [{
            "grip": old_grip, "owner": owner_old,
            "lo": addr[0], "hi": addr[1], "alignment": 16,
            "deadline": original_deadline,
            "phase": "released"}],
        "accepted_ms": 0,
        "repeated": False,
    }
    entry["http_status"] = 200
    entry["transport"] = {"outcome": "http_response", "error_type": None, "error": None}
    entry["response"] = fabricated_receipt
    entry["fault_tag"] = "FABRICATED_SUCCESS_IN_FAULTY_EVIDENCE"
    entry["evidence_mutation"] = "true 409 invalid_phase rewritten as 200 release"

    fact["old_credential_return"] = {
        **bad,
        "http_status_claimed_by_faulty_evidence": 200,
        "error_claimed_by_faulty_evidence": None,
        "fabricated_receipt_sequence": fabricated_receipt["sequence"],
        "mutation_note": "faulty evidence falsely books the old-credential return as accepted",
    }
    ev["fixture"] = {
        "kind": "faulty-evidence", "derived_from": "evidence-clean.json",
        "mutation": "fabricate_old_credential_return_success",
        "seeded_first_counterexample": {"class": "wrongful_return", "request": req,
                                          "address": addr, "old_grip": old_grip,
                                          "new_grip": new_grip}}
    ev["verdict"] = {"status": "this-is-a-faulty-fixture-not-a-run-verdict", "pass": False}
    path = os.path.join(out_dir, "evidence-fault-wrongful-return.json")
    dump(ev, path)
    manifest = {"first_class": "wrongful_return", "request": req, "address": addr,
                "related": {"old_grip": old_grip, "new_grip": new_grip,
                            "address": addr, "old_original_request": fact["lost_first_send"]["request"]}}
    mpath = os.path.join(out_dir, "fixture-expect-wrongful-return.json")
    dump(manifest, mpath)
    return path, manifest


def make_missing_confirmed(clean: dict[str, Any], out_dir: str) -> tuple[str, dict[str, Any]]:
    ev = copy.deepcopy(clean)
    fact = ev["scenarios"]["legitimate_lost_redelivery_and_reuse"]
    reuse = fact["address_reuse_new_credential"]
    req = reuse["confirm_request"]  # R_CONF2: confirmed receipt for G2 at the reused address
    pool = "shelf"
    addr = reuse["address"]

    booked = ev["ledger_index"][pool]
    if req not in booked:
        raise RuntimeError(f"clean ledger index missing {req}; cannot build omission fixture")
    removed_receipt = booked.pop(req)
    rec = ev["reconciliation"][pool]
    if req in rec.get("confirmed_requests", []):
        rec["confirmed_requests"].remove(req)
    if req in rec.get("accepted_requests", []):
        rec["accepted_requests"].remove(req)
    rec["booked_receipts"] = len(ev["ledger_index"][pool])
    rec["fixture_note"] = "one confirmed receipt omitted from the evidence book (stations still hold it)"

    ev["fixture"] = {
        "kind": "faulty-evidence", "derived_from": "evidence-clean.json",
        "mutation": "omit_confirmed_receipt_from_ledger_index",
        "omitted_request": req,
        "seeded_first_counterexample": {"class": "missing_confirmed_receipt", "request": req,
                                          "address": addr, "grip": reuse["grip"],
                                          "receipt_sequence": removed_receipt.get("sequence"),
                                          "receipt_site": removed_receipt.get("site")}}
    ev["verdict"] = {"status": "this-is-a-faulty-fixture-not-a-run-verdict", "pass": False}
    path = os.path.join(out_dir, "evidence-fault-missing-confirmed.json")
    dump(ev, path)
    manifest = {"first_class": "missing_confirmed_receipt", "request": req, "address": addr,
                "related": {"grip": reuse["grip"],
                            "reserve_request": reuse["reserve_request"],
                            "owner": reuse["owner"],
                            "sequence": removed_receipt.get("sequence")}}
    mpath = os.path.join(out_dir, "fixture-expect-missing-confirmed.json")
    dump(manifest, mpath)
    return path, manifest


def main() -> int:
    p = argparse.ArgumentParser(description="Build faulty evidence fixtures from a clean run")
    p.add_argument("--in", dest="inp", default="/out/evidence-clean.json")
    p.add_argument("--out-dir", default="/out")
    args = p.parse_args()
    clean = load(args.inp)
    if clean.get("schema") != EVIDENCE_SCHEMA:
        print(f"fixtures: warning: unexpected schema {clean.get('schema')}", flush=True)
    p1, m1 = make_wrongful_return(clean, args.out_dir)
    p2, m2 = make_missing_confirmed(clean, args.out_dir)
    combined = {"fixtures": [{"evidence": os.path.basename(p1), "expect": m1},
                              {"evidence": os.path.basename(p2), "expect": m2}]}
    dump(combined, os.path.join(args.out_dir, "fixture-manifest.json"))
    print(json.dumps({"written": [p1, p2], "expectations": [m1, m2]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
