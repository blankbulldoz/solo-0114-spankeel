"""Render verify/out JSON artifacts into VERIFICATION-REPORT.md."""

from __future__ import annotations

import argparse
import json
import os
from typing import Any


def load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", default=os.environ.get("KEEL_VERIFY_OUT", "/out"))
    args = p.parse_args()
    out = args.out_dir

    ev = load(os.path.join(out, "evidence-clean.json"))
    clean = load(os.path.join(out, "check-report-clean.json")) if os.path.exists(
        os.path.join(out, "check-report-clean.json")) else None
    ret = load(os.path.join(out, "check-report-fault-wrongful-return.json")) if os.path.exists(
        os.path.join(out, "check-report-fault-wrongful-return.json")) else None
    miss = load(os.path.join(out, "check-report-fault-missing-confirmed.json")) if os.path.exists(
        os.path.join(out, "check-report-fault-missing-confirmed.json")) else None

    L: list[str] = []
    L.append("# Spankeel 双站回执 · 独立黑盒并发验证报告")
    L.append("")
    L.append(f"- run_id: `{ev.get('run_id')}`")
    L.append(f"- 生成时间(UTC): {ev.get('generated_at')}")
    ex = ev.get("execution", {})
    L.append(f"- 执行模式: `{ex.get('mode')}`；写入入口 `{ex.get('write_base')}`；"
             f"直连核验 `{ex.get('read_base')}`")
    L.append(f"- 干净证据裁决: **{ev.get('verdict', {}).get('status')}** "
             f"（{sum(c['ok'] for c in ev.get('checks', []))}/{len(ev.get('checks', []))} 检查通过）")
    if clean:
        L.append(f"- 验证器对干净证据: **{clean.get('verdict')}**，"
                 f"矛盾 {clean.get('contradiction_count')} 项")
    L.append("")

    perf = ev.get("performance", {}).get("concurrency_workers", {})
    ov = perf.get("overall", {})
    L.append("## 1. 性能（采集开启，有效在线写入）")
    L.append("")
    L.append(f"- 并发 worker 成功写样本 n={ov.get('n')}，p50={ov.get('p50_ms')} ms，"
             f"p95={ov.get('p95_ms')} ms，**p99={ov.get('p99_ms')} ms**，max={ov.get('max_ms')} ms；"
             f"预算 250 ms → **{'PASS' if perf.get('p99_pass') else 'FAIL'}**")
    allp = ev.get("performance", {}).get("all_instrumented_writes", {}).get("overall", {})
    if allp:
        L.append(f"- 全部仪器化成功写（含核心案例/重投）n={allp.get('n')}，"
                 f"p99={allp.get('p99_ms')} ms")
    for pool, block in ev.get("performance", {}).get("all_instrumented_writes", {}) \
            .get("by_pool", {}).items():
        L.append(f"  - `{pool}`: n={block['n']} p99={block['p99_ms']} ms max={block['max_ms']} ms")
    L.append("")

    fact = ev.get("scenarios", {}).get("legitimate_lost_redelivery_and_reuse", {})
    L.append("## 2. 合法案例：丢应答 → 超时 → 同号重投找回 → 旧凭证被拒 → 同地址新凭证持有")
    L.append("")
    ld = fact.get("lost_first_send", {})
    rd = fact.get("redelivery", {})
    old = fact.get("old_credential_return", {})
    reuse = fact.get("address_reuse_new_credential", {})
    L.append(f"1. 首次发送请求 `{ld.get('request')}`（owner `{ld.get('owner')}`）经故障代理，"
             f"代理已收到上游 200 但扣下应答；客户端 {ld.get('client_timeout_ms')} ms 超时，"
             f"实测 {ld.get('first_duration_ms')} ms，分类 `{ld.get('transport', {}).get('outcome')}`。")
    L.append(f"2. 同请求号同正文重投 `{rd.get('request')}` → `repeated={rd.get('repeated')}`，"
             f"原回执 sequence={rd.get('sequence')} site={rd.get('site')} "
             f"grip=`{str(rd.get('grip'))[:12]}…` 地址 `[{rd.get('address')[0]},{rd.get('address')[1]})`。")
    L.append(f"3. 旧凭证生命周期：confirm `{fact.get('old_credential_legit_lifecycle', {}).get('confirm_request')}`、"
             f"release `{fact.get('old_credential_legit_lifecycle', {}).get('release_request')}` "
             f"（grip `{str(fact.get('old_credential_legit_lifecycle', {}).get('grip'))[:12]}…`）。")
    L.append(f"4. 地址复用：新凭证 reserve `{reuse.get('reserve_request')}` / "
             f"confirm `{reuse.get('confirm_request')}`，owner `{reuse.get('owner')}`，"
             f"grip=`{str(reuse.get('grip'))[:12]}…`，同一地址 "
             f"`[{reuse.get('address')[0]},{reuse.get('address')[1]})`。")
    L.append(f"5. 旧凭证归还请求 `{old.get('request')}` → HTTP {old.get('http_status')} "
             f"`{old.get('error')}`；相关地址 `{old.get('address')}`，旧 grip "
             f"`{str(old.get('old_grip'))[:12]}…`，地址上的新 grip "
             f"`{str(old.get('new_grip_at_address'))[:12]}…`。")
    dly = fact.get("transport_delay_probe", {})
    L.append(f"6. 传输延迟探针 `{dly.get('request')}`：延迟后成功，耗时 {dly.get('duration_ms')} ms，"
             f"sequence={dly.get('sequence')} 地址 `{dly.get('address')}`——延迟被识别为传输现象而非丢账。")
    L.append("")

    sw = ev.get("scenarios", {}).get("shelf_switch", {})
    L.append("## 3. 层架换站与深槽并发")
    L.append("")
    sr = sw.get("switch_response", {})
    L.append(f"- `shelf` 换站：`{sw.get('before', {}).get('active')}` "
             f"epoch {sw.get('before', {}).get('epoch')} → `{sr.get('active')}` epoch {sr.get('epoch')}，"
             f"操作号 {sr.get('number')}，服务端时间 {sr.get('occurred')}；"
             f"换站客户端窗口 {sw.get('client_window_ns')}。")
    L.append(f"- 与换站窗口重叠的 shelf 写尝试数：{len(sw.get('overlapping_write_attempts', []))}；"
             f"shelf 回执代次分布：{sw.get('shelf_receipt_epoch_counts')}。")
    cc = ev.get("concurrency", {})
    L.append(f"- 并发：shelf workers={cc.get('shelf_workers')}（周期 {cc.get('shelf_cycles')}），"
             f"deep workers={cc.get('deep_workers')}（周期 {cc.get('deep_cycles')}），"
             f"时长 {cc.get('duration_s')}s，worker 错误 {len(cc.get('worker_errors', []))} 个。")
    L.append("")

    L.append("## 4. 两站持久回执对账")
    L.append("")
    L.append("| 池 | flint 事件 | mica 事件 | 两站相等 | 链校验 | 布局重算 | 入账数 |")
    L.append("|--|--:|--:|:--:|:--:|:--:|--:|")
    for pool, rec in ev.get("reconciliation", {}).items():
        L.append(f"| `{pool}` | {rec.get('event_count_flint')} | {rec.get('event_count_mica')} | "
                 f"{rec.get('histories_equal')} | {rec.get('chain_ok')} | {rec.get('layout_match')} | "
                 f"{rec.get('booked_receipts')} |")
    L.append("")

    L.append("## 5. 含错证据的第一个反例（验证器输出）")
    L.append("")
    for label, rep, cls in [("误归还证据 `evidence-fault-wrongful-return.json`", ret, "wrongful_return"),
                            ("漏入账证据 `evidence-fault-missing-confirmed.json`", miss,
                             "missing_confirmed_receipt")]:
        L.append(f"### {label}")
        L.append("")
        if not rep:
            L.append("- 报告缺失（尚未运行 check）。")
            L.append("")
            continue
        ce = rep.get("first_counterexamples", {}).get(cls)
        if ce:
            L.append("```json")
            L.append(json.dumps(ce, ensure_ascii=False, indent=2)[:5000])
            L.append("```")
        else:
            L.append(f"- 未检出 {cls}（报告 verdict={rep.get('verdict')}）")
        exp = rep.get("expectation")
        if exp:
            L.append(f"- 预期清单命中：**{exp.get('met')}** "
                     f"（期望 {exp.get('expected_class')} / `{exp.get('expected_request')}` / "
                     f"地址 {exp.get('expected_address')}）")
        L.append("")

    L.append("## 6. 全部检查项")
    L.append("")
    for c in ev.get("checks", []):
        L.append(f"- [{'x' if c['ok'] else ' '}] `{c['id']}` {c['title']}")
    L.append("")
    path = os.path.join(out, "VERIFICATION-REPORT.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
