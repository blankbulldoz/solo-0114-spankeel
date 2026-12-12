# 尺隙 Spankeel · 两站区段边界原生整数区间迁移演练证据报告

- 生成时间(ns)：`1797053093607800386`
- 证据目录：`/workspace/evidence/migration`
- 拓扑：三台独立 PostgreSQL 17（control / flint / mica）+ Redis 7.4 Streams；HTTP 入口贯穿种子、迁移、两次换站与复核。

## 1. 演练数据卷（当前 lo/hi 版本经真实 HTTP 建出）

- 短孔：shelf 上 `[0,33)`（已确认）与 `[64,128)`（已确认，对齐 64）之间留出 `[33,64)`，长度 31；对齐 64 时 aligned_room=0。
- 端点相接两块：`[128,160)`（活动暂留 held）与 `[160,192)`（已确认 committed），共享端点 160，半开区间下原生 `&&` 判定不相交。
- 已归还标识：`[192,209)` 确认后 release（grip 留账）；`[33,43)` 暂留取消后 以 released 身份留在短孔内。
- deep 池另有 `[0,64)` 已确认、`[64,80)` 活动暂留、`[80,96)` 已归还。
- 全部确定性请求号与回执见 `seed-manifest.json`，旧回执原文见 `receipts/baseline-*.json`，两站原始表导出见 `db/raw-*-baseline.json`。

## 2. 滚动升级顺序（只先换一站）

1. 旧版代码网关+镜像构建并复核数据卷，固化升级前基线（`battery-before.json`、`layouts/baseline-*`、`db/chain-*-baseline.json`）。
2. 仅对 **mica** 执行 `python -m keel.migrate --site mica`：新增 `span int4range`、回填全部历史行、同步触发器、NOT NULL/一致性 CHECK、活动区段部分 GiST 排他约束。此时 shelf 写权仍在旧站 flint（lo/hi 旧schema）；deep 写权在已升级的 mica，两路 deep 客户端事件持续镜像到仍是旧 schema 的 flint，旧站照常接收镜像。
3. 新代码网关/镜像启动（按站识别 span 方言，HTTP 契约仍是 lo/hi），mica 追平后，在 4+2 客户端持续写入下把 shelf 从 flint 切到 mica（第一次换站，旧→新）。
4. 静默窗口重放同一电池并逐项比对（`equivalence/battery-after-new.json`、`layout-after-new.json`、`receipts-after-new.json`）。
5. 第二轮持续写入中把 shelf 从 mica 切回仍可工作的 flint（第二次换站，新→旧），随后停止流量并双站复核。
6. 最后迁移 flint，并对两站各重复运行一次迁移，验证幂等与回执链不被重写。

## 3. 逐项一致性结论

| 阶段 | 分配电池边界/HTTP | 布局几何快照 | 旧回执原文 |
| --- | --- | --- | --- |
| 切到新站 mica 后 `after-new` | ✅ 逐项一致 | ✅ 逐项一致 | ✅ 逐项一致 |
| 切回旧站 flint 后 `after-rollback` | ✅ 逐项一致 | ✅ 逐项一致 | ✅ 逐项一致 |

关键电池用例（升级前→升级后边界完全相同）：

| 用例 | 参数 | 升级前结果 | 升级后结果 |
| --- | --- | --- | --- |
| after-new | | | |
| hole-exact-31 | len=31,a=1 | `[33, 64]` | `[33, 64]` |
| hole-too-small-32 | len=32,a=1 | `[192, 224]` | `[192, 224]` |
| hole-align64-blocked | len=1,a=64 | `[192, 193]` | `[192, 193]` |
| align32-big-gap | len=32,a=32 | `[192, 224]` | `[192, 224]` |
| hole-align16-slice | len=16,a=16 | `[48, 64]` | `[48, 64]` |
| align16-17-skips-hole | len=17,a=16 | `[192, 209]` | `[192, 209]` |
| align64-64-big | len=64,a=64 | `[192, 256]` | `[192, 256]` |
| big-gap-exact-3904 | len=3904,a=1 | `[192, 4096]` | `[192, 4096]` |
| beyond-capacity-reject | len=3905,a=1 | `HTTP 409 no_aligned_extent` | `HTTP 409 no_aligned_extent` |
| align1024-jump | len=1024,a=1024 | `[1024, 2048]` | `[1024, 2048]` |
| after-rollback | | | |
| hole-exact-31 | len=31,a=1 | `[33, 64]` | `[33, 64]` |
| hole-too-small-32 | len=32,a=1 | `[192, 224]` | `[192, 224]` |
| hole-align64-blocked | len=1,a=64 | `[192, 193]` | `[192, 193]` |
| align32-big-gap | len=32,a=32 | `[192, 224]` | `[192, 224]` |
| hole-align16-slice | len=16,a=16 | `[48, 64]` | `[48, 64]` |
| align16-17-skips-hole | len=17,a=16 | `[192, 209]` | `[192, 209]` |
| align64-64-big | len=64,a=64 | `[192, 256]` | `[192, 256]` |
| big-gap-exact-3904 | len=3904,a=1 | `[192, 4096]` | `[192, 4096]` |
| beyond-capacity-reject | len=3905,a=1 | `HTTP 409 no_aligned_extent` | `HTTP 409 no_aligned_extent` |
| align1024-jump | len=1024,a=1024 | `[1024, 2048]` | `[1024, 2048]` |

## 4. 持久证据：历史数据确已迁成原生区间

- **flint**：`span` 类型 `int4range`；总行 863，已区间化 863，与 lo/hi 半开边界一致 863；活动区间相交对 0；迁移台账 runs=3。
  - 约束 `extents_live_no_overlap_excl`：`EXCLUDE USING gist (pool WITH =, span WITH &&) WHERE ((phase = ANY (ARRAY['held'::text, 'committed'::text])))`
  - 约束 `extents_span_parity_check`：`CHECK (((lower(span) = (lo)::integer) AND (upper(span) = (hi)::integer) AND lower_inc(span) AND (NOT upper_inc(span))))`
- **mica**：`span` 类型 `int4range`；总行 863，已区间化 863，与 lo/hi 半开边界一致 863；活动区间相交对 0；迁移台账 runs=3。
  - 约束 `extents_live_no_overlap_excl`：`EXCLUDE USING gist (pool WITH =, span WITH &&) WHERE ((phase = ANY (ARRAY['held'::text, 'committed'::text])))`
  - 约束 `extents_span_parity_check`：`CHECK (((lower(span) = (lo)::integer) AND (upper(span) = (hi)::integer) AND lower_inc(span) AND (NOT upper_inc(span))))`

原生区间算子与排他约束探针（详见 `range-semantics.json`）：
- **flint**：`span=int4range`，当前 863 行全部区间化且边界一致；短孔 `[33,64)` 与两堵墙 `&&` 不相交、`-|-` 端点相接=True；相接对 `[128,160)`/`[160,192)` overlap=False、adjacent=True；重叠活插入被 `extents_live_no_overlap_excl` 拒绝=True；相邻插入被接受并回滚=True；断言全过=True。
- **mica**：`span=int4range`，当前 863 行全部区间化且边界一致；短孔 `[33,64)` 与两堵墙 `&&` 不相交、`-|-` 端点相接=True；相接对 `[128,160)`/`[160,192)` overlap=False、adjacent=True；重叠活插入被 `extents_live_no_overlap_excl` 拒绝=True；相邻插入被接受并回滚=True；断言全过=True。

## 5. 幂等：重复迁移不重写回执链

- **flint** 两次迁移后：回执链逐行哈希一致=True，链摘要一致=True，tips 一致=True，边界行一致=True，span 一致=True；结论 `idempotent_without_chain_rewrite=True`。
- **mica** 两次迁移后：回执链逐行哈希一致=True，链摘要一致=True，tips 一致=True，边界行一致=True，span 一致=True；结论 `idempotent_without_chain_rewrite=True`。

## 6. 两次换站期间的持续写入与 p99

- 客户端：4 路 shelf 层架 + 2 路 deep 深槽，每轮 reserve→confirm→release 三个有效写。
- 有效写总数：2454，成功：2454，意外失败：0。
- 延迟：p50=6.92 ms，p95=13.16 ms，**p99=18.69 ms**，预算 250 ms，达标=True。
- 第一次换站 flint→mica（旧→新）：切换 HTTP 耗时 4.82 ms，响应 active=mica epoch=2；本波有效写样本 1227，失败 0，shelf 回执跨越代次 [1, 2]，该波 p99=19.46 ms。
  - 换站标记前完成 / 标记后开始的写：shelf 108 / 390，deep 150 / 579；标记时刻在途 shelf=0、deep=0；与切换 HTTP 窗口几何重叠 shelf=0、deep=0（切换在追平后仅数毫秒，连续性以标记两侧计数与代次跨越为准）。
- 第二次换站 mica→flint（新→旧）：切换 HTTP 耗时 4.22 ms，响应 active=flint epoch=3；本波有效写样本 1227，失败 0，shelf 回执跨越代次 [2, 3]，该波 p99=17.57 ms。
  - 换站标记前完成 / 标记后开始的写：shelf 108 / 396，deep 147 / 576；标记时刻在途 shelf=0、deep=0；与切换 HTTP 窗口几何重叠 shelf=0、deep=0（切换在追平后仅数毫秒，连续性以标记两侧计数与代次跨越为准）。
- 池 `shelf`：负载成功回执 1002 条，flint 链事件 1068、mica 链事件 1068，两边均可复核=True，链重算事件数=1068。
- 池 `deep`：负载成功回执 1452 条，flint 链事件 1458、mica 链事件 1458，两边均可复核=True，链重算事件数=1458。

## 7. 项目自带演练回归（同一套 keel.rehearsal，两种 schema 方言）

隔离环境 `keel_rh`（独立库 + Redis DB1 + 端口 18115）上，用仓库自带的 `python -m keel.rehearsal {lifecycle,placement,traffic}` 各跑两遍：升级前 lo/hi 旧 schema 与迁移后 int4range schema，输出存于 `rehearsal/`。

| 套件 | schema | 关键结果 | p99 | 结论 |
| --- | --- | --- | --- | --- |
| `lifecycle.json` | lo/hi（v0） | blocked_hole=[33,64]，reuse=0，stale_handle_rejected | — | ✅ |
| `lifecycle-range.json` | int4range | blocked_hole=[33,64]，reuse=0，stale_handle_rejected | — | ✅ |
| `placement.json` | lo/hi（v0） | address_start=0，narrow_start=96 | — | ✅ |
| `placement-range.json` | int4range | address_start=0，narrow_start=96 | — | ✅ |
| `traffic.json` | lo/hi（v0） | requests=177，失败=0，overlap shelf/deep=4/17 | 97.54 | ✅ |
| `traffic-range.json` | int4range | requests=195，失败=0，overlap shelf/deep=4/18 | 85.16 | ✅ |

## 8. 总闸门

- ✅ `all_evidence_present`
- ✅ `p99_within_250ms`
- ✅ `zero_unexpected_write_failures`
- ✅ `receipts_verifiable_both_sites`
- ✅ `equivalence_identical`
- ✅ `final_fully_migrated_phase_identical`
- ✅ `range_native_semantics_proven`
- ✅ `migration_idempotent_chain_untouched`
- ✅ `both_sites_native_range`

**overall_pass = True**
