# 独立黑盒并发验证 · Spankeel（`verify/`）

本目录是一套**独立于应用代码**的黑盒验证交付物：验证客户端只使用 Python 标准库，
只通过 HTTP 与真实部署交互，不 import `keel.*`；所有用例从**独立客户端容器**运行
（镜像 `verify/Dockerfile.client`，与应用镜像 `spankeel:local` 分离），并与两台独立
PostgreSQL 站点（`flint`/`mica`）的持久事件回执逐笔对账。

它对应任务要求的四件事：

1. **保留客户端完整时间线**：首次发送 → 超时 → 同请求号重投 → 层架换站，
   每一次 HTTP 尝试记录尝试号、逻辑请求号、阶段、单调耗时、墙钟纳秒、超时配置、
   传输分类（`http_response` / `timeout` / `connection_error`）、状态码与响应全文；
   同时故障代理独立记录“已收到上游 200 但扣下应答”的传输侧时间线。
2. **一份可复验的合法案例**（`evidence-clean.json`）：
   - 首个 `reserve` 应答在代理处被丢弃，客户端 800 ms 读超时（服务端已在当班站持久提交）；
   - 用**同一请求号、同一正文**重投，得到 `repeated:true` 的原回执（同确认号/序号、
     同 `grip`、同地址）——丢掉的首个应答可由重投找回；
   - 旧凭证（旧 `grip`+旧 owner）先合法 confirm→release；地址随后被**新 owner/新
     grip** 以同一 `[lo,hi)` 持有并 confirm；
   - 再拿旧凭证对该地址发起 release，被 `409 invalid_phase` 拒绝（旧 grip 行停留在
     `released`，主键使它永远无法作用于复用地址上的新占用）；旧 owner 持新 grip 则被
     `409 wrong_owner` 拒绝；
   - 一次**层架池 `shelf` 在线换站**（`flint→mica`，epoch 1→2），换站窗口内有 shelf
     写入在途，换站前后代次都有写入；另有 **`deep` 深槽并发**（4 worker）与 shelf
     并发（3 worker）持续 reserve→confirm→release；
   - 采集（客户端时间线 + 代理 JSONL + 双站拉取）开启时，并发有效在线写入
     **p99 ≤ 250 ms**（实测值见 `out/VERIFICATION-REPORT.md`）；
   - 120 ms 的人为传输延迟探针成功取回回执，证明“传输延迟 ≠ 丢账”；真正的业务拒绝
     （409）在两站链中无对应事件，被正确识别为错误而非丢账。
3. **两份同格式含错证据**（由 `keel_verify.fixtures` 从干净证据确定性变异生成）：
   - `out/evidence-fault-wrongful-return.json`：把“旧凭证归还”那笔真实 `409`
     伪造成 `200` 成功回执。`check.py` 以两站持久链为权威，按时间序给出
     **第一个 `wrongful_return` 反例**：请求号 `…-s6badRet`、地址 `[0,40)`（空池首次
     运行时；以实跑 evidence 为准）、旧 grip 与复用该地址的新 grip；
   - `out/evidence-fault-missing-confirmed.json`：从证据的入账索引中删掉新凭证在复用
     地址上的 **confirm 回执**（两站链中仍完全一致存在）。`check.py` 按序号给出
     **第一个 `missing_confirmed_receipt` 反例**：请求号 `…-s5cfmNew`、地址
     `[0,40)` 与对应 grip/序号。
4. **验证器** `keel_verify.check`：独立重拉两站分页事件，校验序号连续、SHA-256
   父子链、两站历史逐事件相等、请求号唯一、按变更重算活动区段并与 `/layout` 比对；
   审计证据时间线中每一笔成功声明；从原始尝试记录重算 p99；把超时与重投/持久回执
   关联，避免把传输延迟或丢应答误判为漏账。

## 一键复验（Docker）

需要 Docker + Compose（与项目 README 相同的前提）。在仓库根目录：

```sh
./verify/run.sh
```

脚本会：用独立项目 `spankeel-verify` 和专用卷（默认先 `down -v` 保证空池可复现）
启动 `compose.yaml` 的 `control/flint/mica/bus/gateway/mirror` 与本目录的
`fault-proxy`、`verifier` 两个独立客户端容器；在客户端容器内跑完整用例；生成两份含错
证据；并用 `check.py` 分别审计干净证据与两份含错证据（含 `--expect-manifest` 反例
断言）。结束时打印汇总，四个门（runner、干净审计、两个反例检出）全部通过才输出
`VERIFICATION GATE: PASSED`。

常用环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `KEEL_PORT` | `18114` | gateway 宿主端口 |
| `COMPOSE_PROJECT` | `spankeel-verify` | Compose 项目名（独立卷/网络） |
| `RESET_VOLUMES` | `1` | 运行前 `down -v`，保证空池与固定地址 |
| `VERIFY_DURATION` | `12` | 并发阶段秒数（换站后保留约 10s 跨代次流量） |
| `VERIFY_PROXY_PORT` | `18120` | 故障代理宿主端口 |
| `DOWN_AFTER` | `0` | 检查后是否拆除栈与卷 |

所有产物写入 `verify/out/`（容器内 `/out` 挂载）：

| 文件 | 内容 |
| --- | --- |
| `evidence-clean.json` | 完整证据：执行环境、全部时间线、场景事实、两站持久事件、入账索引、对账、性能、检查项、裁决 |
| `timeline.jsonl` | 逐行追加的客户端原始时间线（与 evidence 中 `timeline` 同源） |
| `timeline.md` | 人读时间线与案例事实 |
| `proxy-timeline.jsonl` | 故障代理侧时间线（接收/上游响应/丢弃/转发） |
| `evidence-fault-wrongful-return.json` | 含“误归还”错误的同格式证据 |
| `evidence-fault-missing-confirmed.json` | 含“确认回执漏入账”错误的同格式证据 |
| `fixture-expect-*.json`、`fixture-manifest.json` | 两份含错证据预期的首个反例（类/请求号/地址） |
| `check-report-clean.json` | 验证器对干净证据的审计报告 |
| `check-report-fault-wrongful-return.json` | 误归还反例报告（`first_counterexamples.wrongful_return`） |
| `check-report-fault-missing-confirmed.json` | 漏入账反例报告（`first_counterexamples.missing_confirmed_receipt`） |
| `run-report.json`、`VERIFICATION-REPORT.md` | 运行摘要与最终报告 |

也可以分步手动执行（容器内或本机，Python ≥ 3.10，仅标准库）：

```sh
# 起栈后，从本目录运行（本机直连时替换 base）
cd verify
python3 -m keel_verify.runner --out out \
  --write-base http://127.0.0.1:18120 --read-base http://127.0.0.1:18114 \
  --proxy-control http://127.0.0.1:18120 --proxy-log out/proxy-timeline.jsonl
python3 -m keel_verify.fixtures --in out/evidence-clean.json --out-dir out
python3 -m keel_verify.check --evidence out/evidence-clean.json \
  --base http://127.0.0.1:18114 --out out/check-report-clean.json
python3 -m keel_verify.check --evidence out/evidence-fault-wrongful-return.json \
  --base http://127.0.0.1:18114 \
  --expect-manifest out/fixture-expect-wrongful-return.json \
  --out out/check-report-fault-wrongful-return.json
python3 -m keel_verify.check --evidence out/evidence-fault-missing-confirmed.json \
  --base http://127.0.0.1:18114 \
  --expect-manifest out/fixture-expect-missing-confirmed.json \
  --out out/check-report-fault-missing-confirmed.json
# 栈已停时，也可用干净证据内嵌的两站账本作为权威离线审计：
python3 -m keel_verify.check --evidence out/evidence-fault-missing-confirmed.json \
  --truth out/evidence-clean.json
```

## 证据格式（`spankeel.blackbox-evidence/v1`）

顶层关键字段：`run_id`、`execution`（模式与入口）、`timeline[]`（每次 HTTP 尝试/
标记）、`scenarios`（合法案例的请求号-凭证-地址事实）、`ledger_index`
（`{pool: {request: receipt}}` 证据自己的入账）、`station_ledger`（从两站公开事件
接口分页拉回的完整持久事件）、`reconciliation`（链/布局重算结果）、`performance`
（从时间线重算的 p50/p95/p99）、`transport_correlation`、`checks[]`、`verdict`。

验证器的反例判定原则：

- **权威来源独立**：`check.py` 只信实时两站事件或干净证据中的内嵌账本，不信被审计
  证据自己的 `ledger_index`；
- **成功声明必须入账**：时间线中每笔 2xx 且带 `request` 的写响应，其回执必须与两站
  链中同请求号回执逐字段相等；请求号在两站链中不存在却声称成功，即矛盾；
- **误归还归类**：对 release/cancel 成功声明且请求未入账时，用其 grip 回溯原始
  reserve 回执得到地址，再在事件链中找同一地址的后继 grip/owner/confirm，归类为
  `wrongful_return`；
- **漏入账归类**：按链上序号扫描所有 `action=confirm` 回执，凡证据入账索引缺失或
  不一致的，按序号取第一个为 `missing_confirmed_receipt`；
- **传输延迟/丢应答不是漏账**：超时记录配合其后同请求号 `repeated:true` 重投与两站
  中唯一回执，记为 `timeout_correlation(recovered=true, committed_in_stations=true)`；
  p99 只统计采集路径上成功的有效写，脚本故障的超时尝试与人为延迟探针不混入主样本。

## 文件清单

```
verify/
  run.sh                  # 一键容器化复验 + 门禁
  Dockerfile.client       # 独立验证客户端镜像（仅 stdlib）
  compose.verify.yml      # fault-proxy + verifier 两个独立容器的 overlay
  README.md
  keel_verify/
    __init__.py
    timeline.py           # 时间线采集 + 带分类的 HTTP 调用
    proxy.py              # 故障注入代理（丢首应答/延迟 + 代理侧时间线）
    stations.py           # 两站事件分页、链校验、账本/区段重算
    runner.py             # 合法案例 + 换站 + 深槽并发 + p99 + 证据生成
    fixtures.py           # 两份同格式含错证据 + 预期反例清单
    check.py              # 独立验证器 / 首个反例报告
    summarize.py           # 生成 VERIFICATION-REPORT.md
  out/                    # 实跑产物（证据与报告）
```

## 随附实跑结果（本沙箱，run_id `rvcfb6150dcbfb`）

该沙箱没有 Docker 运行时（无 `docker`/socket），因此 `out/` 中的证据由**同一套
`keel_verify` 代码**以独立进程执行：用户态解包的 PostgreSQL 15.20 ×3（控制/flint/mica，
端口 55432–55434）、Redis 7.0.15（6390，AOF always）、`uvicorn keel.app`（18114）、
`keel.mirror`，以及独立的 `keel_verify.proxy`（18120）与 `keel_verify.runner`；
`evidence-clean.json` 的 `execution.mode` 标记为 `native-process`。在具备 Docker 的
复验环境中，`./verify/run.sh` 会以独立客户端容器执行完全相同的流程并覆盖 `out/`。

本次实跑（两次连续干净运行均 32/32 检查通过，证明可复验）关键数字：

- 合法案例请求号：丢应答首送 `rvcfb6150dcbfb-s1lost`（客户端 800ms 超时，实测
  802.4ms；代理记录上游 200 后扣下应答）→ 同号重投 `repeated=true`，原回执
  sequence=1 / site=flint / grip `e0c7ce95f54045cc9ab570307ce8fa52` / 地址 `[0,40)`；
  新凭证 `…-s4reuse`/`…-s5cfmNew`（owner `…-newB`，grip
  `94cd4983a17d4a888c6bfb9af340e3be`）持有同一 `[0,40)`；
  旧凭证归还 `rvcfb6150dcbfb-s6badRet` → **409 `invalid_phase`**；旧 owner 持新 grip
  `rvcfb6150dcbfb-s7badOwn` → **409 `wrong_owner`**。
- 换站：`shelf` flint/epoch1 → mica/epoch2（一次成功，无重试）；换站窗口与 3 个 shelf
  写尝试重叠（含 600ms 重叠探针）；shelf 回执代次分布 epoch1=37 / epoch2=776。
- 并发：shelf 3 worker 267 周期、deep 4 worker 720 周期，0 错误；两站事件
  shelf 813/813、deep 2160/2160，历史逐事件相等、哈希链与布局重算全部通过。
- 性能（采集开启，2961 个并发 worker 成功写样本）：p50 4.04ms、p95 10.96ms、
  **p99 17.47ms**、max 32.32ms，远低于 250ms 预算（更早一次高负载运行 p99=33.8ms）。
- 含错证据的首个反例（`check-report-*.json`，在线两站与 `--truth` 离线两种权威均命中、
  预期清单 `met=true`）：
  - 误归还：`wrongful_return` → 请求 `rvcfb6150dcbfb-s6badRet`，时间线序 10，
    地址 `[0,40]`，并带出旧 grip 原始申请 `…-s1lost` 与新凭证 `…-s4reuse/…-s5cfmNew`
    在同一地址的复用链；
  - 漏入账：`missing_confirmed_receipt` → 请求 `rvcfb6150dcbfb-s5cfmNew`，
    链序号 5，地址 `[0,40]`，grip `94cd4983…`（证据入账索引中被删除，两站链中仍一致存在）。
