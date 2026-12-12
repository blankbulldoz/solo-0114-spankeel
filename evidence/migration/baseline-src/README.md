# 基线源码快照（迁移前的“当前版本”）

这是本次演练开始前 `/workspace` 中未改动的 Spankeel 源码副本（`keel/`、`sql/`、
`web/`、`requirements.txt`、`Dockerfile`、`compose.yaml`）。演练用这份原始代码启动
基线网关与镜像（端口 18114，独立本机 PostgreSQL 17 集群与 Redis 7.4），并通过真实
HTTP 建出 `../seed-manifest.json` 所记录的数据卷、固化 `../battery-before.json` 与
`../layouts/baseline-*`、`../receipts/baseline-*`、`../db/chain-*-baseline.json`。

迁移完成后的实现位于仓库根目录的 `keel/`（新增 `migrate.py`、`migration_drill.py`、
`range_evidence.py`、`sql/migration_range.sql`，`extent_store.py` 增加方言自适应读路径）。
该快照仅作取证与复现用途，不参与镜像构建（Dockerfile 只复制仓库根的 `keel/web/sql`）。
