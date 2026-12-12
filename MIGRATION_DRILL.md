# 区段边界原生整数区间迁移演练（r006）

本次演练把两台独立 PostgreSQL（`flint`、`mica`）中 `extents.lo / extents.hi` 两个
`BIGINT` 起止边界，逐步迁移为 PostgreSQL 原生整数区间 `span int4range =
int4range(lo, hi, '[)')`，并在真实数据卷上完成“只先换一站 → 旧站继续收镜像 →
持续申请下切到新站 → 切回仍可工作的旧站”的完整闭环。全部判定与原始数据落在
[`evidence/migration/`](evidence/migration/)，总闸门见
[`evidence/migration/summary.json`](evidence/migration/summary.json) 与
[`evidence/migration/REPORT.md`](evidence/migration/REPORT.md)：**9/9 通过，
`overall_pass = true`**。

## 1. 迁移设计（契约不变的表示层迁移）

HTTP 与回执事件的边界契约始终是半开整数 `{lo, hi}`（`[lo, hi)`），本次只改变
PostgreSQL 内部的存储与强制方式，因此旧回执、旧事件、旧客户端逐项不变。

新增/修改的代码：

| 文件 | 作用 |
| --- | --- |
| `sql/migration_range.sql` | 幂等迁移 DDL（可直接 `psql -f` 在每站执行） |
| `keel/migrate.py` | 迁移器与台账 `migration_runs/migration_state`：`add → enforce → cutover` 三阶段，CLI `python -m keel.migrate --site {flint,mica,all}`，可输出每站 JSON 报告 |
| `keel/extent_store.py` | 按连接探测 `span` 列；存在时活动区段读取改由 `lower(span)/upper(span)` 还原 `lo/hi`，返回行形状不变；旧 schema 仍走 `lo,hi` |
| `keel/migration_drill.py` | 演练驱动：`seed / baseline / battery / load / chain-snapshot / chain-diff / finalize-load / battery / verify` |
| `keel/range_evidence.py` | 原生算子与排他约束的持久语义探针（含回滚的重叠/相邻 DML 探针），产出 `range-semantics.json` |
| `scripts/migration_drill_compose.sh` | Docker Compose 一键复现整条演练 |

每个站点的迁移内容（全部可重复执行）：

1. `CREATE EXTENSION btree_gist`；
2. `ALTER TABLE extents ADD COLUMN span int4range`，仅对 `span IS NULL` 的历史行
   回填 `int4range(lo::int, hi::int, '[)')`——重复运行回填行数为 0；
3. 建 `BEFORE INSERT OR UPDATE` 触发器 `extents_span_sync`，使仍只写 `lo/hi` 的
   旧版本写入（以及对端镜像落地）自动维护 `span`，保证滚动升级期间新旧 schema 互通；
4. `span SET NOT NULL` + `extents_span_parity_check`（`lower/upper` 与 `lo/hi` 一致、
   `lower_inc`、`NOT upper_inc`）；
5. 部分 GiST 排他约束
   `extents_live_no_overlap_excl EXCLUDE USING gist (pool WITH =, span WITH &&)
   WHERE (phase IN ('held','committed'))`，用原生 `&&` 强制同池活动区段不相交。
   已 `released/expired` 的历史标识不进谓词，地址可按原语义复用；端点相接
   `[128,160)` 与 `[160,192)` 在半开语义下 `&&` 为假、`-|-` 相邻为真。

迁移只操作 `extents` 与迁移台账，**不触碰 `journal/tips` 回执链**。

## 2. 真实数据卷与关键几何

先用仓库原始版本（未改动的 `keel/` 快照）网关 + 镜像，经真实 HTTP 建卷
（`seed-manifest.json`），两站经 Redis Streams 镜像完全一致：

- 短孔 `[33,64)`：`[0,33)`（33 单元、alignment=1）与 `[64,128)`（64、alignment=64）
  均已确认，中间留下长度 31 的短孔；`alignment=64` 时 `aligned_room=0`，
  `length=31,alignment=1` 可恰好放入 `[33,64)`；
- 两块端点相接占用：`[128,160)`（活动暂留 held）与 `[160,192)`（已确认 committed），
  共享端点 160；
- 已归还标识：`[192,209)` 确认后 release；`[33,43)` 暂留取消后以 `released` 身份
  留在短孔内（验证历史区间也被迁移、且不触发活动排他）；
- deep 池另有 `[0,64)` 已确认、`[64,80)` 暂留、`[80,96)` 已归还；
- 全部确定性请求号的旧回执原文固化在 `receipts/baseline-*.json`，两站原始表导出在
  `db/raw-*-baseline.json`，链清单在 `db/chain-*-baseline.json`。

升级前对 10 个分配用例（含恰好填满短孔、对齐切片、大于空洞拒绝、容量边界等）逐发
真实 reserve/cancel，结果存 `battery-before.json`，作为升级后的逐项 oracle。

## 3. 滚动升级与两次换站（实际执行序列）

默认路由为 `shelf→flint`、`deep→mica`（`sql/control.sql`）。本次按“先升 mica”
安排，使叙事与拓扑完全对齐：

1. 原始版本栈建卷并固化基线（电池、11 个对齐视图快照、18 条旧回执、两站链/表清单）；
2. **只迁移 mica**（第 1 站）：两次执行 `keel.migrate --site mica`，中间/之后做链快照
   与 `chain-diff`；第二次运行 `rows_backfilled=0`、不重建约束，回执链逐行哈希/链摘要/
   tips/边界/span 全部一致（`equivalence/chain-rerun-mica.json`）；
3. 换成区间感知的新代码网关/镜像（按站自适应方言）。此时 shelf 写权仍在**未升级的
   flint（lo/hi 旧 schema）**；deep 写权在已升级的 mica，两路 deep 客户端的事件持续
   镜像到旧站 flint，旧站照常接收并以 `lo/hi` 落地；
4. 启动 4 路 shelf + 2 路 deep 持续客户端（每轮 reserve→confirm→release），追平后把
   shelf **flint→mica（第一次换站，旧站→新站，epoch 1→2）**；
5. 静默窗口重放同一电池与全部对齐视图、重取旧回执：
   `equivalence/battery-after-new.json`、`layout-after-new.json`、
   `receipts-after-new.json` 全部逐项一致（`equivalence/after-new-overall.json`）；
6. 第二轮持续写入中把 shelf **mica→flint（第二次换站，新站→仍可工作的旧站，
   epoch 2→3）**，随后停流、双站复核；
7. 再迁移 flint 并同样重复一次验证幂等
   （`equivalence/chain-rerun-flint.json`，当时链长 2526 事件，哈希全部不变）；
8. 重启栈让 flint 的读路径切到 `lower(span)/upper(span)`，在全区间化的 flint 上跑
   `battery --phase final`，电池/布局/旧回执再次逐项一致；
9. `python -m keel.range_evidence` 与 `python -m keel.migration_drill verify`
   产出 `range-semantics.json` 与 `summary.json`/`REPORT.md`。

## 4. 关键结果（本次真实运行）

- 一致性：`after-new`、`after-rollback`、`final` 三个阶段的 10 个电池用例
  （HTTP 状态/错误码与 `[lo,hi]` 边界）、14+3 个对齐布局几何、18 条种子旧回执
  **逐项相同**；`[33,64)` 与相接对在原生算子下语义不变。
- 持久化：两站 `span` 均为 `int4range`，最终各 863 行全部区间化且与 `lo/hi`
  半开边界一致，活动相交对 0；重叠活插入被
  `extents_live_no_overlap_excl` 以 SQLSTATE `23P01` 拒绝，相邻 `[33,64)` 插入被
  接受并回滚（`range-semantics.json`，探针行零残留）。
- 幂等：两站各跑 2~3 次迁移，重复运行回填 0 行、约束不重建；迁移前后
  `journal` 链逐行 SHA256、链摘要、tips 完全一致。
- 负载与性能：两次换站共 2454 个有效写样本，成功 2454、意外失败 0；
  **p99 = 18.69 ms**（p50 6.92 / p95 13.16），远低于 250 ms 预算；两波 shelf 回执
  分别跨越代次 `[1,2]` 与 `[2,3]`，换站标记两侧均有大量完成/开始的写
  （`load-report.json`、`wave-wave1.json`、`wave-wave2.json`、
  `samples-wave1/2.json`）。
- 双站复核：shelf 1002 条、deep 1452 条负载成功回执，在 flint/mica 的有序持久事件
  流中逐条与响应回执精确相等；`keel.evidence.reconcile` 重算哈希链、序号、活动区段
  与布局全部通过（shelf 1068 事件、deep 1458 事件，两站链等长且相等）。
- 自带回归：在隔离库 `keel_rh`（独立 PostgreSQL 库 + Redis DB1 + 端口 18115）上，
  仓库原有的 `keel.rehearsal lifecycle/placement/traffic` 在 v0 旧 schema 与迁移后
  区间 schema 上各跑一遍，全部退出 0；traffic p99 分别 97.54 ms 与 85.16 ms，
  自带换站重叠指标 shelf/deep = 4/17 与 4/18，产物在 `rehearsal/`。

## 5. 复现

### Docker Compose（仓库标准运行时）

```sh
KEEL_PORT=18114 scripts/migration_drill_compose.sh 8
```

脚本会构建并启动 `gateway mirror`，依次执行 seed → baseline → 迁移 mica 两次并做链
diff → 重启 → 4+2 客户端双换站负载（内含两个一致性窗口与双站回执复核）→ 迁移 flint
两次并 diff → 重启 → final 电池 → 原生语义探针 → 汇总 `evidence/migration/`。
可用 `SUSTAIN` 参数调整每波持续秒数，`KEEL_PORT` 改端口。

单独使用迁移器：

```sh
docker compose run --rm -T --no-deps driver python -m keel.migrate --site mica \
  --evidence-dir /srv/evidence/migration
docker compose run --rm -T --no-deps driver python -m keel.migration_drill \
  chain-diff --site mica --a mig-run1-post --b mig-run2-post
```

仓库自带工作流检查仍按 `.project-runtime.json` 执行，例如：

```sh
docker compose run --rm -T --no-deps driver python -m keel.rehearsal lifecycle
docker compose run --rm -T --no-deps driver python -m keel.rehearsal placement
docker compose run --rm -T --no-deps driver python -m keel.rehearsal traffic
```

### 本机无 Docker 的实际演练方式

本次取证环境没有 Docker 守护进程，因此用用户态 PostgreSQL 17.12 与 Redis 7.4.7
（conda-forge 二进制，arm64）在 `127.0.0.1:5432/5433/5434` 起 control/flint/mica
三个独立集群、`127.0.0.1:6379` 起 Redis（AOF always），Python 3.11 venv 安装
`fastapi==0.115.12 uvicorn==0.34.3 psycopg[binary,pool]==3.2.9 redis==5.2.1`，
以 `KEEL_CONTROL/KEEL_FLINT/KEEL_MICA/KEEL_REDIS/KEEL_URL` 指向本机端点后，按
`scripts/migration_drill_compose.sh` 同样的步骤调用上述模块完成；证据即本目录。

## 6. 证据索引

```
evidence/migration/
├── REPORT.md                     # 人读总报告（9 闸门 + 全部数字）
├── summary.json                  # 机读总判定（gates / p99 / 迁移摘要）
├── seed-manifest.json            # 确定性种子卷与每条边界
├── baseline-summary.json
├── battery-before.json           # 升级前 10 用例真实 HTTP 结果（oracle）
├── battery-{after-new,after-rollback,final}.json
├── equivalence/                  # 电池/布局/旧回执逐项比对 + 两次链幂等 diff + 阶段总判
├── layouts/baseline-*.json 与 {after-new,after-rollback,final}-*.json
├── receipts/baseline-*.json 与各阶段重取的旧回执
├── db/chain-{site}-{label}.json  # 每站每阶段的链哈希清单与边界清单
├── db/raw-{site}-baseline.json   # 基线三表原始导出
├── migration-{flint,mica}-report.json 与 -run{1,2,3}-report.json
├── range-semantics.json          # 原生算子/约束探针结果
├── load-report.json              # 2454 写 p99 + 双站回执交叉复核 + reconcile
├── wave-wave{1,2}.json、samples-wave{1,2}.json
├── rehearsal/                    # 仓库自带六跑（旧/新 schema × 三套件）
└── baseline-src/                  # 建卷所用的迁移前原始源码快照（取证用）
```

## 7. 后续阶段

当前采用“保留 `lo/hi` 边界列 + 原生 `span` 由触发器维护 + 读路径优先走 span”的
兼容形态，保证两站可以不同版本/schema 滚动共存。待两站都完成迁移与观察期后，下一阶段
可把分配/读取完全切到 `span`（用 `lower/upper` 作为唯一边界来源），再评估下线
`lo/hi` 列与同步触发器；届时 `journal` 中既有回执仍保存原始 `lo/hi` 快照，
HTTP 契约与历史回执继续保持不变。
