# 尺隙 · Spankeel

尺隙为采集端分配介质里的对齐区段。客户端申请暂留空间，再确认、取消或归还。两台独立 PostgreSQL 服务保存可切换的存储状态。值班员在浏览器核验两侧并移交单池的分配权，客户端继续使用同一个 HTTP 入口。

## 本地运行

需要 Docker 和 Docker Compose。首次构建会拉取基础镜像及 Python 依赖。运行和演练都使用本地容器与合成输入。

```sh
docker compose up -d --build --wait --wait-timeout 45 gateway mirror
```

浏览器访问 `http://127.0.0.1:18114`。端口可用 `KEEL_PORT` 调整。`/docs` 提供接口字段说明。`docker compose down` 停止这组容器并保留本地卷。

| 服务 | 持久状态与责任 |
| --- | --- |
| `gateway` | HTTP 入口及浏览器静态资源 |
| `control` | 池路由、代次、布局版本、镜像派送设置及操作记录 |
| `flint`、`mica` | 各自保存两个池的回执、分配事件、活动与历史区段 |
| `bus` | AOF 持久化 Redis Streams |
| `mirror` | 派发还未送出的事件，验证顺序并在另一站落地，提交后确认消息 |
| `driver` | 独立 HTTP 并发客户端和双站复核 |

## 客户端路径

层架池为 `shelf`，深槽池为 `deep`。站名为 `flint` 与 `mica`。申请示例为 `POST /api/pools/shelf/reserve`。

```json
{"request":"field-01","owner":"probe-a","length":33,"alignment":16,"hold_seconds":30}
```

回执包含站点、路由代次、布局策略版本、标准确认号和变更区段。随后把回执内的 `grip` 连同同一 `owner`、新 `request` 提交给 `/api/pools/shelf/grips/confirm`。未确认可 `cancel`，已确认可 `release`。`GET /api/pools/shelf/layout?alignment=64` 给出活区段和按指定对齐能容纳的数据量。`POST /api/pools/shelf/sweep` 取 `request` 与 `limit`，按到期时间有界清理；老的确认回执从 `/api/pools/shelf/receipts/{request}` 查阅。回执上的站点记录首次确认时使用的站点，同一次请求号重投沿用原结果。

## 值班路径

网页显示双站确认编号、介质区段和最近操作。策略变更使用当前设置版本。镜像暂缓后当前站继续接受申请。恢复镜像后可以核验候补；切换使用当前路由代次，最多留 120 毫秒等待复制追平，候补不一致时返回 409。已确认的区段与暂留区段都随真实数据一起换站。`/api/pools/{pool}/replicas/{site}/events` 暴露有序持久事件供独立复核。

## 容器演练

在无活动区段的演练环境运行。有使用中的介质池时，可以用单独的 Compose 项目名和端口建立同构环境。

```sh
KEEL_PORT=18115 docker compose -p spankeel-drill up -d --wait --wait-timeout 45 gateway mirror
KEEL_PORT=18115 docker compose -p spankeel-drill run --rm -T --no-deps driver
```

驱动按顺序复核半开区段及对齐、持有期限、布局策略、镜像暂缓、双站追平、交接、回执重投及事件重放。六个并发客户端持续跨越设置发布和换站请求。JSON 输出包括最初请求的失败数、p99、切换窗口内请求数、确认代次分布及两站事件重算。负载演练的 p99 上限为 250 毫秒。三个步骤可用 `python -m keel.rehearsal lifecycle`、`placement` 或 `traffic` 单独运行。运行失败后应检查活动区段与暂停状态，或用另一个隔离环境重演。

自动化测试套件延后。详见 [PROJECT_SPEC.md](PROJECT_SPEC.md) 的持久化与部署边界。

## 独立黑盒并发验证（`verify/`）

`verify/` 是一套**不 import `keel.*`、仅用 Python 标准库**的独立验证交付物，从独立客户端容器（`verify/Dockerfile.client`）经故障代理对真实栈跑用例，并与 flint/mica 两站持久事件逐笔对账。一键复验：

```sh
./verify/run.sh          # 独立 Compose 项目 spankeel-verify，默认重置卷，末尾输出 VERIFICATION GATE: PASSED
```

覆盖：首个应答在代理处丢失→客户端 800ms 超时→同请求号同正文重投找回原回执（同序号/grip/地址）；旧凭证在地址复用后归还被 `409 invalid_phase` 拒绝、旧 owner 持新 grip 被 `409 wrong_owner` 拒绝；一次 `shelf` 层架换站（flint→mica，epoch 1→2）且换站窗口有写重叠、换站前后代次均有写入；`deep` 深槽 4 worker 与 shelf 3 worker 并发；采集开启时有效在线写 p99 远低于 250ms；120ms 传输延迟探针证明延迟不等于丢账。

产物在 `verify/out/`：`evidence-clean.json` + `timeline.jsonl`/`timeline.md`（完整客户端时间线）+ `proxy-timeline.jsonl`（代理侧时间线）；两份同格式含错证据 `evidence-fault-wrongful-return.json`（误归还）与 `evidence-fault-missing-confirmed.json`（已确认回执漏入账）；`check-report-*.json` 是独立验证器 `keel_verify.check` 对干净/含错证据（在线两站与离线 truth 两种权威）的审计，分别给出第一个反例的请求号与地址；人读汇总见 `verify/out/VERIFICATION-REPORT.md`。格式、判据与分步命令见 [`verify/README.md`](verify/README.md)。

本沙箱无 Docker 运行时，`verify/out/` 中随附的实跑证据由同一套 `keel_verify` 代码以独立进程对本机用户态启动的三台 PostgreSQL 15 与 Redis 7（二进制由 Debian 包解包，DSN/端口见 `verify/README.md` 的手动方式）执行，`execution.mode` 标记为 `native-process`；容器化入口 `verify/run.sh` 为等价的标准复验路径。
