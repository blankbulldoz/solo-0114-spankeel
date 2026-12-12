"""Independent black-box verification runner for Spankeel.

Executes one reproducible legal case from a standalone client process (the same
code is packaged as the `verifier` container):

  1. shelf core case: first reserve response is lost in the fault proxy while
     the server commits; client observes timeout; same request number + body is
     redelivered and the original receipt (sequence/grip/address) is recovered;
  2. original credential confirms then legitimately releases; the address is
     reused by a NEW owner/grip; the OLD credential's return is rejected
     (invalid_phase) and an old-owner/new-grip attempt is rejected
     (wrong_owner); a controlled transport delay is proven harmless;
  3. one online shelf station switch (flint -> mica) with concurrent shelf
     writers crossing the switch window, plus deep-pool concurrency;
  4. post-switch receipt lookup and idempotent cross-switch redelivery, stale
     epoch switch rejection;
  5. independent two-station chain reconciliation, p99 of instrumented valid
     online writes (<= 250 ms), and evidence/ timeline artifacts.

Outputs (--out): evidence-clean.json, timeline.jsonl, timeline.md,
run-report.json. Faulty sibling evidences are produced by `fixtures.py` and
audited by `check.py`.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import __version__, EVIDENCE_SCHEMA
from .stations import (fetch_pool_ledger, layout_matches_occupied, live_layout,
                       wait_compare_matched)
from .timeline import Timeline, get_json, http_call, post_json, wall_iso

BUDGET_P99_MS = 250.0
SHELF_CAPACITY = 4096
DEEP_CAPACITY = 8192


class Checks:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, cid: str, title: str, ok: bool, detail: Any = None) -> bool:
        self.items.append({"id": cid, "title": title, "ok": bool(ok), "detail": detail})
        if not ok:
            print(f"[CHECK-FAIL] {cid} {title}: {json.dumps(detail, ensure_ascii=False)[:600]}",
                  flush=True)
        else:
            print(f"[CHECK-OK]   {cid} {title}", flush=True)
        return bool(ok)

    @property
    def ok(self) -> bool:
        return all(item["ok"] for item in self.items)


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    rank = int(__import__("math").ceil(pct * len(sorted_values))) - 1
    rank = max(0, min(rank, len(sorted_values) - 1))
    return round(sorted_values[rank], 3)


def arm_proxy(proxy_control: str, rule: dict[str, Any], checks: Checks) -> dict[str, Any]:
    status, resp = post_json(proxy_control.rstrip("/") + "/__fault/arm", rule, timeout_s=5)
    checks.add("proxy-arm", f"fault rule armed: {rule['mode']} for {rule.get('match_request')}",
               status == 200 and resp.get("ok"), resp)
    return resp


def summarize_perf(entries: list[dict[str, Any]]) -> dict[str, Any]:
    samples = [e for e in entries
               if e.get("perf_population") and e.get("http_status") == 200
               and e.get("category") == "write"]
    by_pool: dict[str, list[float]] = {}
    by_action: dict[str, list[float]] = {}
    all_ms: list[float] = []
    for e in samples:
        ms = float(e["duration_ms"])
        all_ms.append(ms)
        by_pool.setdefault(e.get("pool") or "?", []).append(ms)
        path = e.get("api_path", "")
        action = path.rstrip("/").split("/")[-1] if "/grips/" in path else "reserve/sweep"
        by_action.setdefault(action, []).append(ms)

    def block(values: list[float]) -> dict[str, Any]:
        ordered = sorted(values)
        return {"n": len(values), "min_ms": round(ordered[0], 3) if ordered else 0,
                "p50_ms": percentile(ordered, 0.50), "p95_ms": percentile(ordered, 0.95),
                "p99_ms": percentile(ordered, 0.99), "max_ms": round(ordered[-1], 3) if ordered else 0}

    return {"population": "instrumented successful media writes (reserve/confirm/release) "
                          "on the recorded client path with timeline + proxy collection enabled",
            "collection_enabled": True, "budget_ms": BUDGET_P99_MS,
            "overall": block(all_ms),
            "by_pool": {pool: block(vals) for pool, vals in sorted(by_pool.items())},
            "by_action": {act: block(vals) for act, vals in sorted(by_action.items())},
            "p99_pass": percentile(sorted(all_ms), 0.99) <= BUDGET_P99_MS if all_ms else False}


def render_markdown(evidence: dict[str, Any], path: str) -> None:
    t = evidence["timeline"]
    lines: list[str] = []
    lines.append("# Spankeel 独立黑盒并发验证 · 客户端时间线")
    lines.append("")
    lines.append(f"- run_id: `{evidence['run_id']}`")
    lines.append(f"- 生成时间(UTC): {evidence['generated_at']}")
    lines.append(f"- 执行方式: `{evidence['execution']['mode']}`")
    lines.append(f"- 写入入口(经故障代理): `{evidence['execution']['write_base']}`")
    lines.append(f"- 直连核验入口: `{evidence['execution']['read_base']}`")
    perf = evidence.get("performance", {}).get("concurrency_workers", {})
    lines.append(f"- 有效在线写入 p99: **{perf.get('overall', {}).get('p99_ms')} ms** "
                 f"(预算 {BUDGET_P99_MS:g} ms, 采集开启) → "
                 f"{'PASS' if perf.get('p99_pass') else 'FAIL'}")
    lines.append(f"- 结论: **{evidence['verdict']['status']}**")
    lines.append("")
    lines.append("## 1. 关键时间线（首次发送 / 超时 / 重投 / 换站 / 旧凭证归还）")
    lines.append("")
    lines.append("| # | 时间(UTC) | 阶段 | 请求号 | 调用 | 结果 | 耗时ms | 关联 |")
    lines.append("|--:|--|--|--|--|--|--:|--|")
    for e in t:
        if e.get("kind") == "client_marker":
            if e.get("marker") in ("fault_armed", "timeout_observed", "switch_window",
                                     "switch_completed", "workers_started", "workers_stopped"):
                detail = {k: v for k, v in e.items()
                          if k not in ("kind", "marker", "seq", "recorded_at_ns", "wall")}
                lines.append(f"| {e['seq']} | {e.get('wall','')[11:23]} | `marker:{e['marker']}` | "
                             f"{e.get('logical_request','')} | — | "
                             f"{json.dumps(detail, ensure_ascii=False)[:160]} | — | |")
            continue
        req = e.get("logical_request") or ""
        status = e.get("http_status")
        transport = e.get("transport", {}).get("outcome")
        if status is None:
            result = f"**{transport}**"
        else:
            resp = e.get("response") or {}
            code = resp.get("error", "") if isinstance(resp, dict) else ""
            result = f"{status}{(' '+code) if code else ''}"
        ref = ""
        resp = e.get("response")
        if e.get("api_path", "").endswith("/switch") and isinstance(resp, dict) and status == 200:
            ref = (f"switch {resp.get('from')}->{resp.get('active')} "
                   f"epoch={resp.get('epoch')} tipseq={resp.get('sequence')}")
        elif isinstance(resp, dict) and resp.get("sequence") and resp.get("changes") is not None:
            ch = (resp.get("changes") or [{}])[0]
            ref = f"seq={resp.get('sequence')} site={resp.get('site')} " \
                  f"addr=[{ch.get('lo')},{ch.get('hi')}) grip={str(ch.get('grip',''))[:8]}"
        if e.get("phase") in ("lost_first_send", "timeout_observed", "redeliver_lost",
                              "old_credential_return", "old_owner_new_grip", "switch_request",
                              "redeliver_cross_switch", "stale_epoch_switch", "delay_probe",
                              "ensure_address_policy") or e.get("case_id") in ("core-legal", "switch"):
            lines.append(f"| {e['seq']} | {e.get('started_wall','')[11:23]} | `{e.get('phase')}` | "
                         f"`{req}` | {e.get('method')} {e.get('api_path')} | {result} | "
                         f"{e.get('duration_ms')} | {ref} |")
    lines.append("")
    lines.append("## 2. 合法案例事实（请求号 / 地址 / 凭证）")
    lines.append("")
    for name, fact in evidence.get("scenarios", {}).items():
        lines.append(f"### {name}")
        lines.append("")
        lines.append("```json")
        lines.append(json.dumps(fact, ensure_ascii=False, indent=2, sort_keys=True)[:6000])
        lines.append("```")
        lines.append("")
    lines.append("## 3. 双站持久回执对账")
    lines.append("")
    for pool, rec in evidence.get("reconciliation", {}).items():
        lines.append(f"- `{pool}`: flint 事件 {rec.get('event_count_flint')} / mica 事件 "
                     f"{rec.get('event_count_mica')}；两站历史相等={rec.get('histories_equal')}；"
                     f"链校验通过={rec.get('chain_ok')}；布局重算一致={rec.get('layout_match')}；"
                     f"入账回执 {rec.get('booked_receipts')}")
    lines.append("")
    lines.append("## 4. 检查项")
    lines.append("")
    for c in evidence.get("checks", []):
        lines.append(f"- [{'x' if c['ok'] else ' '}] `{c['id']}` {c['title']}")
    lines.append("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def run(args: argparse.Namespace) -> int:
    out_dir = args.out
    os.makedirs(out_dir, exist_ok=True)
    timeline = Timeline(os.path.join(out_dir, "timeline.jsonl"))
    checks = Checks()
    run_id = args.run_id or f"rv{uuid.uuid4().hex[:12]}"
    started_at = wall_iso()
    print(f"[runner] run_id={run_id} mode={args.mode} write={args.write_base} read={args.read_base}",
          flush=True)

    evidence: dict[str, Any] = {
        "schema": EVIDENCE_SCHEMA,
        "run_id": run_id,
        "generated_at": wall_iso(),
        "collector": {"package": "keel_verify", "version": __version__,
                      "collection_enabled": True,
                      "client_timeline": "timeline.jsonl",
                      "proxy_timeline": "proxy-timeline.jsonl"},
        "execution": {"mode": args.mode, "write_base": args.write_base,
                      "read_base": args.read_base, "proxy_control": args.proxy_control,
                      "proxy_log": args.proxy_log, "python": platform.python_version(),
                      "platform": platform.platform(), "started_at": started_at},
        "pools": {}, "timeline": [], "ledger_index": {}, "reconciliation": {},
        "station_ledger": {}, "scenarios": {}, "concurrency": {}, "performance": {},
        "transport_correlation": [], "checks": [], "verdict": {"status": "running", "pass": False},
    }

    try:
        # ---- 0. health + initial state -------------------------------------------------
        health = get_json(args.read_base, "/health", timeout_s=10, api_prefix=False)
        checks.add("health", "gateway /health reports all databases ready", health.get("ready") is True, health)

        initial: dict[str, dict[str, Any]] = {}
        for pool, cap in (("shelf", SHELF_CAPACITY), ("deep", DEEP_CAPACITY)):
            lay = get_json(args.read_base, f"/pools/{pool}/layout?alignment=16")
            initial[pool] = {k: lay.get(k) for k in
                             ("active", "epoch", "settings_revision", "policy", "paused",
                              "sequence", "capacity", "free", "extents")}
            evidence["pools"][pool] = {"capacity": cap, "initial_layout": initial[pool]}
            print(f"[runner] {pool} initial active={lay['active']} epoch={lay['epoch']} "
                  f"rev={lay['settings_revision']} policy={lay['policy']} seq={lay['sequence']} "
                  f"live={len(lay['extents'])}", flush=True)

        # Ensure deterministic address placement + mirror running on shelf.
        shelf_layout = get_json(args.read_base, "/pools/shelf/layout?alignment=16")
        pol_entry = http_call(
            timeline, base=args.write_base, api_path="/pools/shelf/settings", method="POST",
            body={"revision": shelf_layout["settings_revision"], "policy": "address", "paused": False},
            timeout_s=8, logical_request=f"{run_id}-policy", case_id="setup",
            phase="ensure_address_policy", pool="shelf", category="control")
        checks.add("policy-address", "shelf policy pinned to address and mirror resumed",
                   pol_entry.get("http_status") == 200
                   and (pol_entry.get("response") or {}).get("policy") == "address",
                   pol_entry.get("response"))

        # ---- 1. core legal case on shelf ----------------------------------------------
        R_LOST = f"{run_id}-s1lost"
        O1 = f"{run_id}-oldA"
        lost_body = {"request": R_LOST, "owner": O1, "length": 40, "alignment": 16,
                     "hold_seconds": 120}

        # Expected address under address policy from the CURRENT gap geometry.
        pre = get_json(args.read_base, "/pools/shelf/layout?alignment=16")
        fits = [g for g in pre["gaps"] if g["aligned_room"] >= 40]
        checks.add("core-gap", "a gap fitting length=40 alignment=16 exists", bool(fits), pre["gaps"])
        gap0 = fits[0]
        expected_lo = ((gap0["lo"] + 15) // 16) * 16
        expected_addr = [expected_lo, expected_lo + 40]

        arm_proxy(args.proxy_control,
                  {"match_request": R_LOST, "mode": "drop_response", "hold_ms": 2800, "once": True},
                  checks)
        timeline.marker("fault_armed", case_id="core-legal", logical_request=R_LOST,
                       rule="drop_first_response", client_timeout_ms=800)

        first = http_call(
            timeline, base=args.write_base, api_path="/pools/shelf/reserve", method="POST",
            body=lost_body, timeout_s=0.8, logical_request=R_LOST, case_id="core-legal",
            phase="lost_first_send", pool="shelf", category="write", fault_tag="lost_first_response")
        timed_out = first["transport"]["outcome"] == "timeout" and first["http_status"] is None
        checks.add("lost-send-timeout", "first send times out after response withheld by proxy",
                   timed_out, first["transport"])
        timeline.marker("timeout_observed", case_id="core-legal", logical_request=R_LOST,
                       attempt_id=first["attempt_id"], duration_ms=first["duration_ms"],
                       transport=first["transport"])

        # Server-side truth must already exist despite the lost response.
        receipt_seen = None
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                receipt_seen = get_json(args.read_base, f"/pools/shelf/receipts/{R_LOST}", timeout_s=3)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.05)
        checks.add("lost-commit-durable", "the lost request is durably readable at the active station",
                   isinstance(receipt_seen, dict) and receipt_seen.get("request") == R_LOST,
                   receipt_seen)

        # Redeliver the SAME request number and byte-identical body.
        redeliver = http_call(
            timeline, base=args.write_base, api_path="/pools/shelf/reserve", method="POST",
            body=lost_body, timeout_s=8, logical_request=R_LOST, case_id="core-legal",
            phase="redeliver_lost", pool="shelf", category="write")
        rd_resp = redeliver.get("response") or {}
        recovered_ok = (redeliver.get("http_status") == 200 and rd_resp.get("repeated") is True
                        and receipt_seen is not None
                        and {k: v for k, v in rd_resp.items() if k != "repeated"} == receipt_seen)
        checks.add("redeliver-recovers", "identical redelivery returns the original receipt (repeated=true)",
                   recovered_ok, {"redeliver": rd_resp, "server_receipt": receipt_seen})

        r1 = rd_resp
        e1 = (r1.get("changes") or [{}])[0]
        G1, ADDR1 = e1.get("grip"), [e1.get("lo"), e1.get("hi")]
        checks.add("address-first", "first allocation lands at the predicted aligned address",
                   ADDR1 == expected_addr and e1.get("alignment") == 16,
                   {"expected": expected_addr, "actual": ADDR1})

        # Original credential confirms, then legitimately releases.
        R_CONF1 = f"{run_id}-s2cfmOld"
        conf1 = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/confirm",
                          body={"request": R_CONF1, "owner": O1, "grip": G1}, timeout_s=8,
                          logical_request=R_CONF1, case_id="core-legal", phase="confirm-old",
                          pool="shelf", category="write")
        checks.add("confirm-old", "original owner confirms the held extent",
                   conf1.get("http_status") == 200
                   and (conf1.get("response") or {}).get("changes", [{}])[0].get("phase") == "committed",
                   conf1.get("response"))

        R_REL1 = f"{run_id}-s3relOld"
        rel1 = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/release",
                          body={"request": R_REL1, "owner": O1, "grip": G1}, timeout_s=8,
                          logical_request=R_REL1, case_id="core-legal", phase="release-old-legit",
                          pool="shelf", category="write")
        checks.add("release-old-legit", "original credential releases its own committed extent",
                   rel1.get("http_status") == 200
                   and (rel1.get("response") or {}).get("action") == "release",
                   rel1.get("response"))

        # Same address, NEW owner + NEW grip.
        O2 = f"{run_id}-newB"
        R_RES2 = f"{run_id}-s4reuse"
        reuse = http_call(timeline, base=args.write_base, api_path="/pools/shelf/reserve",
                           body={"request": R_RES2, "owner": O2, "length": 40, "alignment": 16,
                                 "hold_seconds": 120}, timeout_s=8,
                           logical_request=R_RES2, case_id="core-legal", phase="reuse-same-address",
                           pool="shelf", category="write")
        r2 = reuse.get("response") or {}
        e2 = (r2.get("changes") or [{}])[0]
        G2, ADDR2 = e2.get("grip"), [e2.get("lo"), e2.get("hi")]
        checks.add("address-reuse", "the freed address is reallocated to a new credential",
                   reuse.get("http_status") == 200 and ADDR2 == ADDR1 and G2 and G2 != G1
                   and e2.get("owner") == O2,
                   {"old": {"grip": G1, "addr": ADDR1, "owner": O1},
                    "new": {"grip": G2, "addr": ADDR2, "owner": O2}})

        R_CONF2 = f"{run_id}-s5cfmNew"
        conf2 = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/confirm",
                          body={"request": R_CONF2, "owner": O2, "grip": G2}, timeout_s=8,
                          logical_request=R_CONF2, case_id="core-legal", phase="confirm-new",
                          pool="shelf", category="write")
        checks.add("confirm-new", "new credential confirms the reused address",
                   conf2.get("http_status") == 200
                   and (conf2.get("response") or {}).get("changes", [{}])[0].get("phase") == "committed",
                   conf2.get("response"))

        # HEADLINE NEGATIVE: someone returns with the OLD credential (old grip)
        # after the address has been reused by the new credential.
        R_BADRET = f"{run_id}-s6badRet"
        badret = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/release",
                            body={"request": R_BADRET, "owner": O1, "grip": G1}, timeout_s=8,
                            logical_request=R_BADRET, case_id="negative-reuse",
                            phase="old_credential_return", pool="shelf", category="write")
        badret_resp = badret.get("response") or {}
        checks.add("old-credential-rejected",
                   "old grip return after reuse is rejected (invalid_phase, old record released)",
                   badret.get("http_status") == 409 and badret_resp.get("error") == "invalid_phase",
                   {"status": badret.get("http_status"), "response": badret_resp,
                    "request": R_BADRET, "address": ADDR1, "old_grip": G1, "new_grip": G2})

        # Companion negative: old owner presenting the NEW grip -> wrong_owner.
        R_BADOWN = f"{run_id}-s7badOwn"
        badown = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/release",
                           body={"request": R_BADOWN, "owner": O1, "grip": G2}, timeout_s=8,
                           logical_request=R_BADOWN, case_id="negative-reuse",
                           phase="old_owner_new_grip", pool="shelf", category="write")
        badown_resp = badown.get("response") or {}
        checks.add("wrong-owner-rejected", "old owner cannot return the new credential's extent",
                   badown.get("http_status") == 409 and badown_resp.get("error") == "wrong_owner",
                   {"status": badown.get("http_status"), "response": badown_resp,
                    "request": R_BADOWN, "address": ADDR2})

        # Transport delay must not be mistaken for a missing receipt.
        O_DLY = f"{run_id}-delayOwn"
        R_DELAY = f"{run_id}-s8delay"
        arm_proxy(args.proxy_control,
                  {"match_request": R_DELAY, "mode": "delay_response", "delay_ms": 120, "once": True},
                  checks)
        delay_call = http_call(timeline, base=args.write_base, api_path="/pools/shelf/reserve",
                               body={"request": R_DELAY, "owner": O_DLY, "length": 16,
                                     "alignment": 16, "hold_seconds": 30}, timeout_s=4,
                               logical_request=R_DELAY, case_id="transport-delay",
                               phase="delay_probe", pool="shelf", category="write",
                               fault_tag="delay_response")
        d_resp = delay_call.get("response") or {}
        d_ext = (d_resp.get("changes") or [{}])[0]
        checks.add("delay-not-loss", "120ms transport delay still yields the receipt",
                   delay_call.get("http_status") == 200 and delay_call["duration_ms"] >= 100
                   and d_resp.get("request") == R_DELAY,
                   {"duration_ms": delay_call["duration_ms"], "receipt_seq": d_resp.get("sequence"),
                    "address": [d_ext.get("lo"), d_ext.get("hi")]})
        R_DCFM = f"{run_id}-s9dCfm"
        http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/confirm",
                  body={"request": R_DCFM, "owner": O_DLY, "grip": d_ext.get("grip")}, timeout_s=8,
                  logical_request=R_DCFM, case_id="transport-delay", phase="delay-confirm",
                  pool="shelf", category="write")
        R_DREL = f"{run_id}-s10dRel"
        drel = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/release",
                         body={"request": R_DREL, "owner": O_DLY, "grip": d_ext.get("grip")},
                         timeout_s=8, logical_request=R_DREL, case_id="transport-delay",
                         phase="delay-release", pool="shelf", category="write")
        checks.add("delay-probe-cleanup", "delayed extent confirmed and released",
                   drel.get("http_status") == 200, drel.get("response"))

        # New credential legitimately returns the reused address -> final clean state.
        R_REL2 = f"{run_id}-s11relNew"
        rel2 = http_call(timeline, base=args.write_base, api_path="/pools/shelf/grips/release",
                         body={"request": R_REL2, "owner": O2, "grip": G2}, timeout_s=8,
                         logical_request=R_REL2, case_id="core-legal", phase="release-new-legit",
                         pool="shelf", category="write")
        checks.add("release-new-legit", "new credential releases the reused address",
                   rel2.get("http_status") == 200, rel2.get("response"))

        evidence["scenarios"]["legitimate_lost_redelivery_and_reuse"] = {
            "run_id": run_id,
            "lost_first_send": {"request": R_LOST, "owner": O1, "body": lost_body,
                                 "client_attempt": first["attempt_id"],
                                 "client_timeout_ms": first["timeout_ms"],
                                 "transport": first["transport"],
                                 "first_duration_ms": first["duration_ms"]},
            "redelivery": {"request": R_LOST, "attempt": redeliver["attempt_id"],
                           "repeated": rd_resp.get("repeated"), "sequence": r1.get("sequence"),
                           "site": r1.get("site"), "epoch": r1.get("epoch"),
                           "grip": G1, "address": ADDR1},
            "old_credential_legit_lifecycle": {"confirm_request": R_CONF1, "release_request": R_REL1,
                                                "grip": G1, "address": ADDR1},
            "address_reuse_new_credential": {"reserve_request": R_RES2, "confirm_request": R_CONF2,
                                              "owner": O2, "grip": G2, "address": ADDR2},
            "old_credential_return": {"request": R_BADRET, "owner": O1, "old_grip": G1,
                                       "address": ADDR1, "http_status": badret.get("http_status"),
                                       "error": badret_resp.get("error"),
                                       "error_details": {k: v for k, v in badret_resp.items()
                                                         if k not in ("error",)},
                                       "new_grip_at_address": G2, "new_owner": O2},
            "old_owner_new_grip_probe": {"request": R_BADOWN, "http_status": badown.get("http_status"),
                                          "error": badown_resp.get("error")},
            "transport_delay_probe": {"request": R_DELAY, "duration_ms": delay_call["duration_ms"],
                                       "address": [d_ext.get("lo"), d_ext.get("hi")],
                                       "sequence": d_resp.get("sequence")},
            "new_credential_cleanup_release": {"request": R_REL2},
        }

        # ---- 2. concurrency + one shelf switch + deep concurrency ----------------------
        conv_shelf = wait_compare_matched(args.read_base, "shelf", timeout_s=20)
        conv_deep = wait_compare_matched(args.read_base, "deep", timeout_s=20)
        checks.add("converged-pre-switch", "both pools replicated before switch",
                   conv_shelf.get("matched") and conv_deep.get("matched"),
                   {"shelf": conv_shelf.get("replicas"), "deep": conv_deep.get("replicas")})

        pre_switch_layout = get_json(args.read_base, "/pools/shelf/layout")
        epoch0 = int(pre_switch_layout["epoch"])
        site0 = pre_switch_layout["active"]

        stop = threading.Event()
        gauge = {"in_flight": 0, "shelf_reserve_starts": 0, "errors": []}
        gauge_lock = threading.Lock()
        worker_records: list[dict[str, Any]] = []
        rec_lock = threading.Lock()

        def worker(pool: str, wid: int, duration: float, interval: float,
                   length_base: int, length_span: int, align: int) -> None:
            owner = f"{run_id}-{pool[:3]}w{wid}"
            cycles = 0
            start = time.monotonic()
            while not stop.is_set() and time.monotonic() - start < duration:
                cycles += 1
                tag = f"w{wid}c{cycles:04d}"
                length = length_base + ((cycles + wid) % length_span)
                rq = f"{run_id}-{pool}-{tag}-r"
                body = {"request": rq, "owner": owner, "length": length,
                        "alignment": align, "hold_seconds": 30}
                with gauge_lock:
                    gauge["in_flight"] += 1
                    if pool == "shelf":
                        gauge["shelf_reserve_starts"] += 1
                try:
                    r = http_call(timeline, base=args.write_base,
                                  api_path=f"/pools/{pool}/reserve", body=body, timeout_s=10,
                                  logical_request=rq, case_id="concurrency",
                                  phase=f"worker-reserve-{pool}", pool=pool, category="write",
                                  perf_population=True)
                    if r.get("http_status") != 200:
                        with gauge_lock:
                            gauge["errors"].append({"request": rq, "status": r.get("http_status"),
                                                    "response": r.get("response")})
                        continue
                    grip = (r["response"].get("changes") or [{}])[0]["grip"]
                    cq = f"{run_id}-{pool}-{tag}-c"
                    c = http_call(timeline, base=args.write_base,
                                  api_path=f"/pools/{pool}/grips/confirm",
                                  body={"request": cq, "owner": owner, "grip": grip}, timeout_s=10,
                                  logical_request=cq, case_id="concurrency",
                                  phase=f"worker-confirm-{pool}", pool=pool, category="write",
                                  perf_population=True)
                    dq = f"{run_id}-{pool}-{tag}-d"
                    d = http_call(timeline, base=args.write_base,
                                  api_path=f"/pools/{pool}/grips/release",
                                  body={"request": dq, "owner": owner, "grip": grip}, timeout_s=10,
                                  logical_request=dq, case_id="concurrency",
                                  phase=f"worker-release-{pool}", pool=pool, category="write",
                                  perf_population=True)
                    if c.get("http_status") != 200 or d.get("http_status") != 200:
                        with gauge_lock:
                            gauge["errors"].append({"request": cq if c.get("http_status") != 200 else dq,
                                                    "c_status": c.get("http_status"),
                                                    "d_status": d.get("http_status")})
                    with rec_lock:
                        worker_records.append({"pool": pool, "worker": wid, "cycle": cycles,
                                               "reserve_request": rq, "grip": grip})
                except Exception as exc:  # noqa: BLE001
                    with gauge_lock:
                        gauge["errors"].append({"request": rq, "exception": f"{type(exc).__name__}: {exc}"})
                finally:
                    with gauge_lock:
                        gauge["in_flight"] -= 1
                stop.wait(interval)

        shelf_interval = float(args.shelf_interval)
        deep_interval = float(args.deep_interval)
        total_duration = float(args.duration_s)
        t0 = time.monotonic()
        timeline.marker("workers_started", shelf_workers=args.shelf_workers,
                        deep_workers=args.deep_workers, duration_s=total_duration,
                        shelf_interval=shelf_interval, deep_interval=deep_interval)
        switch_entry: dict[str, Any] | None = None
        switch_attempts: list[dict[str, Any]] = []
        sw: dict[str, Any] = {}
        probe_info: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=args.shelf_workers + args.deep_workers + 1) as pool_ex:
            futures = []
            for w in range(args.shelf_workers):
                futures.append(pool_ex.submit(worker, "shelf", w, total_duration,
                                              shelf_interval, 11, 24, 16))
            for w in range(args.deep_workers):
                futures.append(pool_ex.submit(worker, "deep", w, total_duration,
                                              deep_interval, 24, 48, 16))

            # Ramp until shelf writers are visibly cycling.
            ramp_deadline = time.monotonic() + 8
            while time.monotonic() < ramp_deadline and gauge["shelf_reserve_starts"] < 3:
                time.sleep(0.01)

            # Establish two-station convergence BEFORE the switch so the handoff's
            # bounded 120ms replication wait is enough while traffic continues.
            pre_compare = wait_compare_matched(args.read_base, "shelf", timeout_s=15)
            timeline.marker("switch_window", phase="pre-switch-converged", epoch=epoch0,
                             active=site0, compare_matched=pre_compare.get("matched"),
                             in_flight=gauge["in_flight"],
                             shelf_reserve_starts=gauge["shelf_reserve_starts"])

            # Deterministic overlap probe: one shelf reserve whose response relay
            # is held open by the proxy (600ms). The switch is issued inside that
            # client-visible interval, so the "switch window overlaps a write"
            # property is reproducible instead of luck-based. This probe reserve
            # is excluded from the p99 population (artificial delay); its normal
            # confirm/release calls remain in the population.
            probe_req = f"{run_id}-switch-probe"
            probe_owner = f"{run_id}-swprobe"
            arm_proxy(args.proxy_control,
                       {"match_request": probe_req, "mode": "delay_response",
                        "delay_ms": 600, "once": True}, checks)
            probe_box: dict[str, Any] = {}

            def overlap_probe() -> None:
                probe_box["entry"] = http_call(
                    timeline, base=args.write_base, api_path="/pools/shelf/reserve",
                    body={"request": probe_req, "owner": probe_owner, "length": 16,
                          "alignment": 16, "hold_seconds": 30}, timeout_s=10,
                    logical_request=probe_req, case_id="shelf-switch",
                    phase="switch-overlap-probe", pool="shelf", category="write",
                    perf_population=False, fault_tag="switch_overlap_probe_delay")

            probe_fut = pool_ex.submit(overlap_probe)
            time.sleep(0.18)  # upstream commit lands; proxy enters its relay delay

            # One logical switch, retried only while replication is behind. The
            # epoch does not advance on 409 replicas_differ, so resubmitting the
            # same epoch is the correct client behaviour (same as the drill).
            switch_deadline = time.monotonic() + 12
            attempt_no = 0
            while time.monotonic() < switch_deadline:
                attempt_no += 1
                entry = http_call(
                    timeline, base=args.write_base, api_path="/pools/shelf/switch", method="POST",
                    body={"epoch": epoch0}, timeout_s=10, logical_request=f"{run_id}-switch",
                    case_id="shelf-switch",
                    phase="switch_request" if attempt_no == 1 else "switch_retry",
                    pool="shelf", category="control")
                switch_attempts.append(entry)
                resp = entry.get("response") or {}
                if entry.get("http_status") == 200:
                    switch_entry = entry
                    break
                if entry.get("http_status") == 409 and resp.get("error") == "replicas_differ":
                    time.sleep(0.15)
                    continue
                checks.add("shelf-switch", "switch returned an unexpected error", False,
                           {"status": entry.get("http_status"), "response": resp})
                break

            probe_fut.result(timeout=15)
            probe_entry = probe_box.get("entry") or {}
            probe_resp = probe_entry.get("response") or {}
            probe_ext = (probe_resp.get("changes") or [{}])[0]
            probe_grip = probe_ext.get("grip")
            probe_info = {"request": probe_req, "owner": probe_owner,
                          "client_attempt": probe_entry.get("attempt_id"),
                          "duration_ms": probe_entry.get("duration_ms"),
                          "address": [probe_ext.get("lo"), probe_ext.get("hi")],
                          "grip": probe_grip, "sequence": probe_resp.get("sequence"),
                          "epoch_at_reserve": probe_resp.get("epoch")}
            if probe_grip:
                pc = http_call(timeline, base=args.write_base,
                               api_path="/pools/shelf/grips/confirm",
                               body={"request": f"{probe_req}-cfm", "owner": probe_owner,
                                     "grip": probe_grip}, timeout_s=8,
                               logical_request=f"{probe_req}-cfm", case_id="shelf-switch",
                               phase="switch-probe-confirm", pool="shelf", category="write",
                               perf_population=True)
                pd = http_call(timeline, base=args.write_base,
                               api_path="/pools/shelf/grips/release",
                               body={"request": f"{probe_req}-rel", "owner": probe_owner,
                                     "grip": probe_grip}, timeout_s=8,
                               logical_request=f"{probe_req}-rel", case_id="shelf-switch",
                               phase="switch-probe-release", pool="shelf", category="write",
                               perf_population=True)
                probe_info["confirm_status"] = pc.get("http_status")
                probe_info["release_status"] = pd.get("http_status")

            if switch_entry is not None:
                sw = switch_entry.get("response") or {}
                expected_active = "mica" if site0 == "flint" else "flint"
                switch_ok = (switch_entry.get("http_status") == 200
                             and sw.get("from") == site0 and sw.get("active") == expected_active
                             and int(sw.get("epoch", 0)) == epoch0 + 1)
                checks.add("shelf-switch",
                           f"one online shelf switch {site0} -> {sw.get('active')} "
                           f"epoch {epoch0}->{sw.get('epoch')} (switch attempts={attempt_no})",
                           switch_ok, {"status": switch_entry.get("http_status"), "response": sw,
                                       "attempts": attempt_no,
                                       "client_duration_ms": switch_entry["duration_ms"]})
                timeline.marker("switch_completed", case_id="shelf-switch",
                                from_site=sw.get("from"), active=sw.get("active"),
                                epoch=sw.get("epoch"), server_occurred=sw.get("occurred"),
                                operation_number=sw.get("number"),
                                client_attempt=switch_entry["attempt_id"],
                                started_ns=switch_entry["started_ns"],
                                ended_ns=switch_entry["ended_ns"], attempts=attempt_no)
            else:
                checks.add("shelf-switch", "shelf switch did not succeed within retry deadline",
                           False, {"attempts": [{"status": e.get("http_status"),
                                                  "error": (e.get("response") or {}).get("error")}
                                                 for e in switch_attempts]})

            # Keep paced traffic running well past the switch so post-switch
            # writes (new epoch, reversed replication direction) are abundant.
            elapsed = time.monotonic() - t0
            stop.wait(max(1.0, total_duration - elapsed))
            stop.set()
            for fut in futures:
                fut.result(timeout=30)
        timeline.marker("workers_stopped", worker_cycles=len(worker_records),
                        worker_errors=len(gauge["errors"]))
        checks.add("workers-clean", "all concurrent worker cycles completed without HTTP errors",
                   not gauge["errors"], gauge["errors"][:10])

        # Overlap of client write attempts with the SUCCESSFUL switch window.
        window_entry = switch_entry or (switch_attempts[-1] if switch_attempts else None)
        sw_start = window_entry["started_ns"] if window_entry else 0
        sw_end = window_entry["ended_ns"] if window_entry else 0
        overlap_rows = []
        for e in timeline.entries:
            if e.get("kind") == "http_attempt" and e.get("pool") == "shelf" \
                    and e.get("category") == "write" and e.get("started_ns"):
                if e["started_ns"] <= sw_end and e["ended_ns"] >= sw_start:
                    overlap_rows.append({"attempt_id": e["attempt_id"], "request": e.get("logical_request"),
                                         "phase": e.get("phase"), "started_ns": e["started_ns"],
                                         "ended_ns": e["ended_ns"],
                                         "http_status": e.get("http_status"),
                                         "perf_population": e.get("perf_population", False)})
        checks.add("switch-window-overlap", "shelf write attempts overlap the successful switch window",
                   len(overlap_rows) >= 1, {"overlap_count": len(overlap_rows),
                                             "rows": overlap_rows[:6],
                                             "switch_window_ns": [sw_start, sw_end]})

        # Epoch distribution seen by shelf receipts across the switch.
        shelf_epochs = {}
        for e in timeline.entries:
            resp = e.get("response")
            if isinstance(resp, dict) and e.get("pool") == "shelf" \
                    and "epoch" in resp and resp.get("action") in \
                    ("reserve", "confirm", "release"):
                shelf_epochs[resp["epoch"]] = shelf_epochs.get(resp["epoch"], 0) + 1
        checks.add("epoch-crossing-writes", "shelf writes observed under both pre and post switch epochs",
                   epoch0 in shelf_epochs and (epoch0 + 1) in shelf_epochs,
                   {"epoch_counts": shelf_epochs, "epoch0": epoch0})

        evidence["scenarios"]["shelf_switch"] = {
            "pool": "shelf", "before": {"active": site0, "epoch": epoch0},
            "successful_switch_attempt": switch_entry["attempt_id"] if switch_entry else None,
            "switch_attempt_count": len(switch_attempts),
            "switch_attempts": [{"attempt_id": e["attempt_id"], "phase": e.get("phase"),
                                  "http_status": e.get("http_status"),
                                  "error": (e.get("response") or {}).get("error")}
                                 for e in switch_attempts],
            "switch_request_body": {"epoch": epoch0},
            "http_status": switch_entry.get("http_status") if switch_entry else None,
            "switch_response": sw,
            "client_window_ns": [sw_start, sw_end],
            "overlapping_write_attempts": overlap_rows,
            "overlap_probe": probe_info,
            "shelf_receipt_epoch_counts": shelf_epochs,
            "worker_cycles": len(worker_records),
            "worker_errors": gauge["errors"][:10],
        }
        evidence["concurrency"] = {
            "shelf_workers": args.shelf_workers, "deep_workers": args.deep_workers,
            "shelf_interval_s": shelf_interval, "deep_interval_s": deep_interval,
            "duration_s": total_duration, "worker_cycles": len(worker_records),
            "shelf_cycles": sum(1 for r in worker_records if r["pool"] == "shelf"),
            "deep_cycles": sum(1 for r in worker_records if r["pool"] == "deep"),
            "note": "same-pool writes serialize on the control pool row lock; shelf and deep run "
                    "in parallel; pacing keeps mirror replication within its catch-up budget",
            "worker_errors": gauge["errors"],
        }

        # ---- 3. post-switch receipt stability + stale epoch --------------------------
        deadline = time.monotonic() + 25
        cs = wait_compare_matched(args.read_base, "shelf", timeout_s=20)
        cd = wait_compare_matched(args.read_base, "deep", timeout_s=20)
        checks.add("converged-post-traffic", "both stations converge after concurrency + switch",
                   cs.get("matched") and cd.get("matched"),
                   {"shelf": cs.get("replicas"), "deep": cd.get("replicas")})

        old_receipt = get_json(args.read_base, f"/pools/shelf/receipts/{R_LOST}", timeout_s=8)
        checks.add("receipt-after-switch",
                   "original lost-case receipt remains served after switch with original site/sequence",
                   old_receipt.get("request") == R_LOST and old_receipt.get("site") == r1.get("site")
                   and old_receipt.get("sequence") == r1.get("sequence"),
                   {"expected_site": r1.get("site"), "receipt": old_receipt})

        replay_sw = http_call(timeline, base=args.write_base,
                               api_path="/pools/shelf/reserve", body=lost_body, timeout_s=8,
                               logical_request=R_LOST, case_id="post-switch",
                               phase="redeliver_cross_switch", pool="shelf", category="write")
        rs = replay_sw.get("response") or {}
        checks.add("redeliver-cross-switch",
                   "identical request after switch still returns the original receipt",
                   replay_sw.get("http_status") == 200 and rs.get("repeated") is True
                   and rs.get("sequence") == r1.get("sequence")
                   and {k: v for k, v in rs.items() if k != "repeated"} == old_receipt,
                   {"response": rs})

        stale = http_call(timeline, base=args.write_base, api_path="/pools/shelf/switch",
                           body={"epoch": epoch0}, timeout_s=8, logical_request=f"{run_id}-stale-switch",
                           case_id="shelf-switch", phase="stale_epoch_switch", pool="shelf",
                           category="control")
        stale_resp = stale.get("response") or {}
        checks.add("stale-epoch-switch-rejected", "switch with the pre-switch epoch is rejected",
                   stale.get("http_status") == 409 and stale_resp.get("error") == "epoch_changed"
                   and stale_resp.get("epoch") == epoch0 + 1, stale_resp)

        # ---- 4. independent two-station reconciliation --------------------------------
        for pool, cap in (("shelf", SHELF_CAPACITY), ("deep", DEEP_CAPACITY)):
            ledger = fetch_pool_ledger(args.read_base, pool)
            evidence["station_ledger"][pool] = {
                site: {"through": ledger["sites"][site]["through"],
                       "event_count": ledger["sites"][site]["event_count"],
                       "chain_problems": ledger["sites"][site]["chain_problems"],
                       "head_digest": ledger["sites"][site]["head_digest"],
                       "events": ledger["sites"][site]["events"]}
                for site in ("flint", "mica")}
            evidence["ledger_index"][pool] = ledger["receipts"]
            lay = live_layout(args.read_base, pool, alignment=16)
            match, diffs = layout_matches_occupied(lay["extents"], ledger["occupied"])
            confirmed = [r["request"] for r in ledger["receipts"].values()
                         if r.get("action") == "confirm"]
            evidence["reconciliation"][pool] = {
                "capacity": cap,
                "event_count_flint": ledger["sites"]["flint"]["event_count"],
                "event_count_mica": ledger["sites"]["mica"]["event_count"],
                "through_flint": ledger["sites"]["flint"]["through"],
                "through_mica": ledger["sites"]["mica"]["through"],
                "histories_equal": ledger["histories_equal"],
                "chain_ok": ledger["chain_ok"],
                "chain_problems_flint": ledger["sites"]["flint"]["chain_problems"],
                "chain_problems_mica": ledger["sites"]["mica"]["chain_problems"],
                "booked_receipts": len(ledger["receipts"]),
                "accepted_requests": ledger["sites"]["flint"]["request_order"],
                "confirmed_requests": confirmed,
                "layout_match": match, "layout_diffs": diffs,
                "live_extents": lay["extents"],
            }
            checks.add(f"ledger-{pool}",
                        f"{pool}: two station chains identical, hash chain valid, layout recomputes",
                        ledger["histories_equal"] and ledger["chain_ok"] and match,
                        {"histories_equal": ledger["histories_equal"],
                         "chain_problems": ledger["sites"]["flint"]["chain_problems"]
                         + ledger["sites"]["mica"]["chain_problems"], "layout_diffs": diffs,
                         "events": ledger["sites"]["flint"]["event_count"]})

        # ---- 5. performance -------------------------------------------------------------
        perf_concurrency = summarize_perf(timeline.entries)
        # Primary budget population = concurrency worker writes only.
        worker_entries = [e for e in timeline.entries if e.get("case_id") == "concurrency"
                          and e.get("http_status") == 200]
        worker_ms = sorted(float(e["duration_ms"]) for e in worker_entries
                           if e.get("category") == "write")
        perf_worker = {"population": "concurrency worker writes (shelf switch window + deep slots)",
                       "collection_enabled": True, "budget_ms": BUDGET_P99_MS,
                       "overall": {"n": len(worker_ms),
                                   "p50_ms": percentile(worker_ms, 0.50),
                                   "p95_ms": percentile(worker_ms, 0.95),
                                   "p99_ms": percentile(worker_ms, 0.99),
                                   "max_ms": round(worker_ms[-1], 3) if worker_ms else 0},
                       "p99_pass": percentile(worker_ms, 0.99) <= BUDGET_P99_MS if worker_ms else False}
        evidence["performance"] = {"concurrency_workers": perf_worker,
                                   "all_instrumented_writes": perf_concurrency}
        checks.add("p99-budget", "instrumented valid online write p99 <= 250ms with collection on",
                   perf_worker["p99_pass"] and perf_concurrency["p99_pass"],
                   {"worker_p99_ms": perf_worker["overall"]["p99_ms"],
                    "all_writes_p99_ms": perf_concurrency["overall"]["p99_ms"],
                    "n_worker": len(worker_ms)})

        # ---- 6. proxy-side correlation --------------------------------------------------
        proxy_events: list[dict[str, Any]] = []
        if args.proxy_log and os.path.exists(args.proxy_log):
            with open(args.proxy_log, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            proxy_events.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
        drops = [e for e in proxy_events if e.get("phase") == "response_dropped"]
        delayed = [e for e in proxy_events if e.get("phase") == "relayed"
                   and e.get("disposition") == "delayed"]
        request_by_attempt = {e.get("proxy_attempt_id"): e.get("request")
                             for e in proxy_events if e.get("phase") == "received"}
        drop_refs = [{"proxy_attempt_id": d.get("proxy_attempt_id"),
                      "client_attempt_id": d.get("client_attempt_id"),
                      "request": d.get("request")
                      or request_by_attempt.get(d.get("proxy_attempt_id")),
                      "hold_ms": d.get("hold_ms")} for d in drops]
        delay_refs = [{"proxy_attempt_id": e.get("proxy_attempt_id"),
                        "request": e.get("request")
                        or request_by_attempt.get(e.get("proxy_attempt_id")),
                        "delay_ms": e.get("delay_ms"), "relay_ms": e.get("relay_ms")}
                       for e in delayed]
        evidence["transport_correlation"] = {
            "proxy_events_total": len(proxy_events),
            "dropped_responses": drop_refs,
            "delayed_responses": delay_refs,
            "interpretation": "a client timeout with a proxy 'response_dropped' record and a "
                              "matching committed receipt on both stations is transport loss, "
                              "not ledger loss; a delayed-but-relayed response is latency only.",
        }
        checks.add("proxy-correlation", "proxy independently records the dropped and delayed responses",
                   len(drop_refs) >= 1
                   and any(d.get("request") == R_LOST for d in drop_refs)
                   and len(delay_refs) >= 1
                   and any(d.get("request") == R_DELAY for d in delay_refs),
                   {"drops": drop_refs, "delayed": len(delay_refs)})

    except Exception as exc:  # noqa: BLE001
        import traceback
        evidence["fatal_error"] = f"{type(exc).__name__}: {exc}"
        evidence["traceback"] = traceback.format_exc()
        checks.add("runner-exception", "runner completed without exception", False,
                   evidence["fatal_error"])
        print(traceback.format_exc(), flush=True)
    finally:
        evidence["timeline"] = timeline.entries
        evidence["checks"] = checks.items
        status_ok = checks.ok and "fatal_error" not in evidence
        evidence["verdict"] = {"status": "pass" if status_ok else "fail", "pass": status_ok,
                               "failed_checks": [c["id"] for c in checks.items if not c["ok"]],
                               "finished_at": wall_iso()}
        with open(os.path.join(out_dir, "evidence-clean.json"), "w", encoding="utf-8") as fh:
            json.dump(evidence, fh, ensure_ascii=False, indent=2, sort_keys=False)
        render_markdown(evidence, os.path.join(out_dir, "timeline.md"))
        with open(os.path.join(out_dir, "run-report.json"), "w", encoding="utf-8") as fh:
            json.dump({"run_id": run_id, "verdict": evidence["verdict"],
                       "checks": checks.items,
                       "performance": evidence.get("performance"),
                       "scenario_requests": {
                           "lost": evidence.get("scenarios", {})
                           .get("legitimate_lost_redelivery_and_reuse", {})
                           .get("lost_first_send", {}).get("request")},
                       "artifacts": ["evidence-clean.json", "timeline.jsonl", "timeline.md"]},
                      fh, ensure_ascii=False, indent=2)
        timeline.close()
        print(f"[runner] verdict={evidence['verdict']['status']} "
              f"checks={sum(c['ok'] for c in checks.items)}/{len(checks.items)} "
              f"out={out_dir}", flush=True)
    return 0 if checks.ok and "fatal_error" not in evidence else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Spankeel independent black-box verification runner")
    p.add_argument("--out", default=os.environ.get("KEEL_VERIFY_OUT", "/out"))
    p.add_argument("--mode", default=os.environ.get("KEEL_VERIFY_MODE", "independent-container"))
    p.add_argument("--write-base", default=os.environ.get("KEEL_VERIFY_WRITE_BASE", "http://fault-proxy:18120"))
    p.add_argument("--read-base", default=os.environ.get("KEEL_VERIFY_READ_BASE", "http://gateway:8080"))
    p.add_argument("--proxy-control", default=os.environ.get("KEEL_VERIFY_PROXY_CONTROL",
                                                             None))
    p.add_argument("--proxy-log", default=os.environ.get("KEEL_VERIFY_PROXY_LOG", "/out/proxy-timeline.jsonl"))
    p.add_argument("--run-id", default=None)
    p.add_argument("--duration-s", type=float,
                   default=float(os.environ.get("KEEL_VERIFY_DURATION", "12")))
    p.add_argument("--shelf-workers", type=int,
                   default=int(os.environ.get("KEEL_VERIFY_SHELF_WORKERS", "3")))
    p.add_argument("--deep-workers", type=int,
                   default=int(os.environ.get("KEEL_VERIFY_DEEP_WORKERS", "4")))
    p.add_argument("--shelf-interval", type=float,
                   default=float(os.environ.get("KEEL_VERIFY_SHELF_INTERVAL", "0.12")))
    p.add_argument("--deep-interval", type=float,
                   default=float(os.environ.get("KEEL_VERIFY_DEEP_INTERVAL", "0.05")))
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.proxy_control is None:
        args.proxy_control = args.write_base
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
