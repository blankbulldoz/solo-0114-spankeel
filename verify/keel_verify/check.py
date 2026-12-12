"""Independent evidence verifier for the Spankeel black-box suite.

Audits an evidence file (same schema produced by `runner.py`) against an
authoritative source of the two station journals:

  * `--base URL`  -> re-pull both station event streams over HTTP (live truth)
  * `--truth F`   -> use the embedded station ledger of a clean evidence file

It verifies hash chains / cross-station equality, replays the ledger, audits
every successful client claim in the timeline, recomputes p99 from the raw
attempt records, and reports the FIRST counterexample (in request/sequence
order) for:

  * `wrongful_return`            : an evidence claim that an old/superseded
                                   credential returned an address that has since
                                   been reused by a new credential;
  * `missing_confirmed_receipt`  : a receipt with action=confirm that exists in
                                   BOTH persistent station chains but is absent
                                   (or differs) from the evidence's booked
                                   ledger index.

A client timeout alone is never a counterexample: it is correlated with the
later idempotent redelivery and the durable station receipt.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

from .stations import (fetch_pool_ledger, reconstruct, validate_chain)
from .timeline import wall_iso

CLASSES = ("wrongful_return", "missing_confirmed_receipt",
           "receipt_claim_mismatch", "unaccepted_write_claimed",
           "chain_integrity", "performance_budget", "timeout_unrecovered")


def load_json(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def authority_from_live(base: str, pools: list[str]) -> dict[str, dict[str, Any]]:
    auth: dict[str, dict[str, Any]] = {}
    for pool in pools:
        led = fetch_pool_ledger(base, pool)
        auth[pool] = {
            "source": f"live:{base}",
            "histories_equal": led["histories_equal"],
            "chain_ok": led["chain_ok"],
            "receipts": led["receipts"],
            "occupied": led["occupied"],
            "sites": {site: {"through": led["sites"][site]["through"],
                              "events": led["sites"][site]["events"],
                              "problems": led["sites"][site]["chain_problems"]}
                      for site in ("flint", "mica")},
        }
    return auth


def authority_from_embedded(station_ledger: dict[str, Any], source_path: str) -> dict[str, dict[str, Any]]:
    auth: dict[str, dict[str, Any]] = {}
    for pool, sites in station_ledger.items():
        parsed: dict[str, Any] = {"source": f"truth:{source_path}", "sites": {}}
        receipts: dict[str, Any] = {}
        occupied: dict[str, Any] = {}
        equal = True
        for site in ("flint", "mica"):
            node = sites[site]
            events = node["events"]
            problems = validate_chain(events)
            rebuilt = reconstruct(events)
            parsed["sites"][site] = {"through": node.get("through"), "events": events,
                                      "problems": problems}
            if site == "flint":
                receipts = rebuilt["receipts"]
                occupied = rebuilt["occupied"]
            else:
                equal = events == parsed["sites"]["flint"]["events"]
        parsed["histories_equal"] = equal
        parsed["chain_ok"] = not parsed["sites"]["flint"]["problems"] \
            and not parsed["sites"]["mica"]["problems"] and equal
        parsed["receipts"] = receipts
        parsed["occupied"] = occupied
        auth[pool] = parsed
    return auth


def address_line(changes: list[dict[str, Any]]) -> list[list[int]]:
    return [[int(c["lo"]), int(c["hi"])] for c in changes or [] if "lo" in c]


def find_address_successor(auth_pool: dict[str, Any], grip: str, addr: list[int]
                           ) -> dict[str, Any] | None:
    """Find the credential that reused `addr` after `grip`'s original allocation."""
    successors: list[dict[str, Any]] = []
    for event in auth_pool["sites"]["flint"]["events"]:
        receipt = event["receipt"]
        for change in receipt.get("changes", []):
            if [int(change["lo"]), int(change["hi"])] != addr:
                continue
            if change.get("grip") == grip:
                continue
            successors.append({"request": receipt["request"], "sequence": receipt["sequence"],
                                "action": receipt["action"], "site": receipt.get("site"),
                                "grip": change.get("grip"), "owner": change.get("owner"),
                                "phase": change.get("phase"),
                                "address": addr})
    if not successors:
        return None
    # The reuse reserve is the first successor; its later confirm marks holding.
    reserve = next((s for s in successors if s["action"] == "reserve"), successors[0])
    confirm = next((s for s in successors if s["action"] == "confirm"
                    and s["grip"] == reserve["grip"]), None)
    release = next((s for s in successors if s["action"] == "release"
                    and s["grip"] == reserve["grip"]), None)
    return {"reuse_reserve": reserve, "reuse_confirm": confirm, "reuse_release": release,
            "all_address_events": successors}


def recompute_p99(timeline: list[dict[str, Any]]) -> dict[str, Any]:
    values = sorted(float(e["duration_ms"]) for e in timeline
                    if e.get("perf_population") and e.get("http_status") == 200
                    and e.get("category") == "write" and e.get("duration_ms") is not None)
    if not values:
        return {"n": 0, "p99_ms": None}
    rank = max(0, min(len(values) - 1, int(__import__("math").ceil(0.99 * len(values))) - 1))
    return {"n": len(values), "p99_ms": round(values[rank], 3),
            "max_ms": round(values[-1], 3)}


def audit(evidence: dict[str, Any], auth: dict[str, dict[str, Any]]) -> dict[str, Any]:
    contradictions: list[dict[str, Any]] = []
    info: list[dict[str, Any]] = []
    timeline = evidence.get("timeline", [])
    ledger_index = evidence.get("ledger_index", {})

    # ---- authority chain integrity --------------------------------------------------
    for pool, ap in auth.items():
        if not ap["chain_ok"]:
            contradictions.append({"class": "chain_integrity", "pool": pool,
                                    "detail": {"flint_problems": ap["sites"]["flint"]["problems"],
                                               "mica_problems": ap["sites"]["mica"]["problems"],
                                               "histories_equal": ap["histories_equal"]}})

    # ---- missing / mismatched booked confirmed receipts -----------------------------
    missing: list[dict[str, Any]] = []
    for pool, ap in auth.items():
        booked = ledger_index.get(pool, {})
        for event in ap["sites"]["flint"]["events"]:
            receipt = event["receipt"]
            if receipt.get("action") != "confirm":
                continue
            req = receipt["request"]
            if req not in booked or booked.get(req) != receipt:
                missing.append({
                    "class": "missing_confirmed_receipt", "pool": pool,
                    "request": req, "sequence": receipt["sequence"],
                    "origin_site": event.get("origin") or receipt.get("site"),
                    "receipt_site": receipt.get("site"), "epoch": receipt.get("epoch"),
                    "addresses": address_line(receipt.get("changes", [])),
                    "address": (address_line(receipt.get("changes", [])) or [None])[0],
                    "grips": [c.get("grip") for c in receipt.get("changes", [])],
                    "evidence_booked": req in booked,
                    "evidence_index_equal": booked.get(req) == receipt})
    contradictions.extend(missing)

    # ---- audit every successful client claim against authority -----------------------
    for entry in timeline:
        if entry.get("kind") != "http_attempt" or entry.get("category") != "write":
            continue
        resp = entry.get("response")
        if entry.get("http_status") != 200 or not isinstance(resp, dict) or not resp.get("request"):
            continue
        pool = entry.get("pool")
        ap = auth.get(pool)
        if ap is None:
            continue
        req = resp["request"]
        claimed = {k: v for k, v in resp.items() if k != "repeated"}
        authoritative = ap["receipts"].get(req)
        if authoritative is not None:
            if claimed != authoritative:
                contradictions.append({
                    "class": "receipt_claim_mismatch", "pool": pool, "request": req,
                    "timeline_seq": entry.get("seq"), "attempt_id": entry.get("attempt_id"),
                    "claimed_sequence": claimed.get("sequence"),
                    "authoritative_sequence": authoritative.get("sequence"),
                    "addresses": address_line(claimed.get("changes", []))})
            continue
        # The evidence claims an accepted write whose request number is absent
        # from BOTH persistent station chains.
        body = entry.get("request_body") or {}
        grip = body.get("grip") or (claimed.get("changes") or [{}])[0].get("grip")
        addr = address_line(claimed.get("changes", [])) or address_line(
            (body and [{"lo": None}]) or [])
        # Resolve the original address of the presented old credential.
        orig = None
        if grip:
            for ev in ap["sites"]["flint"]["events"]:
                for ch in ev["receipt"].get("changes", []):
                    if ch.get("grip") == grip:
                        orig = {"request": ev["receipt"]["request"],
                                "sequence": ev["receipt"]["sequence"],
                                "action": ev["receipt"]["action"],
                                "address": [int(ch["lo"]), int(ch["hi"])],
                                "owner": ch.get("owner"), "phase": ch.get("phase")}
                        break
                if orig:
                    break
        resolved_addr = orig["address"] if orig else (addr[0] if addr else None)
        is_return = entry.get("phase", "").startswith(("old_credential_return", "release")) \
            or claimed.get("action") in ("release", "cancel") \
            or (entry.get("api_path", "").endswith(("/release", "/cancel")))
        if is_return and orig is not None:
            successor = find_address_successor(ap, grip, resolved_addr)
            contradictions.append({
                "class": "wrongful_return", "pool": pool, "request": req,
                "timeline_seq": entry.get("seq"), "attempt_id": entry.get("attempt_id"),
                "phase": entry.get("phase"), "http_status_claimed": entry.get("http_status"),
                "evidence_claim": {"action": claimed.get("action"), "sequence": claimed.get("sequence"),
                                    "response": claimed},
                "old_credential": {"grip": grip, "original_request": orig["request"],
                                     "original_sequence": orig["sequence"],
                                     "original_owner": orig["owner"],
                                     "original_phase_in_chain": orig["phase"]},
                "address": resolved_addr,
                "reused_by_new_credential": successor,
                "authoritative_reality": "the request has no journal event on either station; "
                                          "the real call was rejected before any state change"})
        else:
            contradictions.append({
                "class": "unaccepted_write_claimed", "pool": pool, "request": req,
                "timeline_seq": entry.get("seq"), "attempt_id": entry.get("attempt_id"),
                "phase": entry.get("phase"), "address": resolved_addr,
                "evidence_claim": claimed})

    # ---- transport timeout / redelivery correlation (no false ledger loss) ----------
    for entry in timeline:
        if entry.get("kind") != "http_attempt":
            continue
        if entry.get("transport", {}).get("outcome") == "timeout":
            req = entry.get("logical_request")
            later = [e for e in timeline if e.get("logical_request") == req
                     and e.get("seq", 0) > entry.get("seq", 0)
                     and e.get("http_status") == 200]
            recovered = None
            for e in later:
                r = e.get("response") or {}
                if r.get("repeated") is True or r.get("request") == req:
                    recovered = e
                    break
            committed = any(req in ap["receipts"] for ap in auth.values())
            finding = {"timeout_attempt": entry.get("attempt_id"), "request": req,
                       "duration_ms": entry.get("duration_ms"),
                       "transport_error": entry.get("transport", {}).get("error"),
                       "redelivery_attempt": recovered.get("attempt_id") if recovered else None,
                       "recovered": recovered is not None,
                       "committed_in_stations": committed}
            info.append({"kind": "timeout_correlation", **finding})
            if not recovered or not committed:
                contradictions.append({"class": "timeout_unrecovered", "request": req, **finding})

    # ---- performance recompute -------------------------------------------------------
    perf_recheck = recompute_p99(timeline)
    reported = (((evidence.get("performance") or {}).get("concurrency_workers") or {})
                .get("overall") or {}).get("p99_ms")
    budget = 250.0
    if perf_recheck["n"]:
        if perf_recheck["p99_ms"] > budget:
            contradictions.append({"class": "performance_budget",
                                    "p99_ms": perf_recheck["p99_ms"], "budget_ms": budget})
    perf = {"recomputed": perf_recheck, "reported_worker_p99_ms": reported,
            "budget_ms": budget, "pass": perf_recheck["n"] == 0 or perf_recheck["p99_ms"] <= budget}

    # ---- first counterexample per class (timeline/sequence order) ---------------------
    first: dict[str, Any] = {}
    order_key = lambda c: (c.get("timeline_seq") or c.get("sequence") or 0, c.get("request") or "")
    for cls in CLASSES:
        members = [c for c in contradictions if c.get("class") == cls]
        if members:
            first[cls] = sorted(members, key=order_key)[0]

    verdict_pass = not contradictions
    return {"checked_at": wall_iso(), "contradiction_count": len(contradictions),
            "contradictions": contradictions, "first_counterexamples": first,
            "transport_correlation": info, "performance_recheck": perf,
            "verdict": "pass" if verdict_pass else "fail", "pass": verdict_pass}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Verify a Spankeel black-box evidence file")
    p.add_argument("--evidence", required=True)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--base", help="live gateway base URL, e.g. http://gateway:8080")
    src.add_argument("--truth", help="clean evidence JSON providing authoritative station ledger")
    p.add_argument("--out", default=None)
    p.add_argument("--expect-manifest", default=None,
                   help="fixture expectation JSON: {first_class, request, address?}")
    args = p.parse_args(argv)

    evidence = load_json(args.evidence)
    pools = list((evidence.get("station_ledger") or evidence.get("pools") or {}).keys())
    if not pools:
        print("check: evidence has no station_ledger/pools", file=sys.stderr)
        return 2
    try:
        if args.base:
            auth = authority_from_live(args.base.rstrip("/"), pools)
            authority_desc = f"live two-station journals via {args.base}"
        else:
            truth = load_json(args.truth)
            auth = authority_from_embedded(truth["station_ledger"], args.truth)
            authority_desc = f"clean truth evidence {args.truth}"
    except Exception as exc:  # noqa: BLE001
        print(f"check: authority acquisition failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    report = audit(evidence, auth)
    report["checker"] = "keel_verify.check"
    report["evidence"] = os.path.abspath(args.evidence)
    report["authority"] = authority_desc
    report["authority_summary"] = {
        pool: {"histories_equal": ap["histories_equal"], "chain_ok": ap["chain_ok"],
               "flint_events": len(ap["sites"]["flint"]["events"]),
               "mica_events": len(ap["sites"]["mica"]["events"]),
               "receipts": len(ap["receipts"])}
        for pool, ap in auth.items()}

    expectation_result = None
    if args.expect_manifest:
        manifest = load_json(args.expect_manifest)
        cls = manifest["first_class"]
        want_req = manifest["request"]
        hit = report["first_counterexamples"].get(cls)
        met = bool(hit and hit.get("request") == want_req)
        if "address" in manifest and hit:
            met = met and hit.get("address") == manifest["address"]
        expectation_result = {"manifest": args.expect_manifest, "expected_class": cls,
                              "expected_request": want_req, "expected_address": manifest.get("address"),
                              "detected": hit, "met": met}
        report["expectation"] = expectation_result

    out_text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(out_text + "\n")

    print(f"=== keel_verify.check :: {os.path.basename(args.evidence)}")
    print(f"authority: {authority_desc}")
    print(f"verdict: {report['verdict']} | contradictions: {report['contradiction_count']}")
    for cls, ce in report["first_counterexamples"].items():
        print(f"FIRST {cls}: pool={ce.get('pool')} request={ce.get('request')} "
              f"seq={ce.get('sequence') or ce.get('timeline_seq')} address={ce.get('address')}")
    for tc in report["transport_correlation"]:
        print(f"TIMEOUT-CORR: request={tc['request']} recovered={tc['recovered']} "
              f"committed={tc['committed_in_stations']}")
    print(f"P99 recheck: {report['performance_recheck']}")
    if expectation_result:
        print(f"EXPECT-MANIFEST: met={expectation_result['met']} "
              f"(want {expectation_result['expected_class']} {expectation_result['expected_request']})")
    if args.out:
        print(f"report written: {args.out}")

    if expectation_result is not None:
        return 0 if expectation_result["met"] else 1
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
