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

## 两步搬运

已确认占用可以在不更换持有标识的前提下搬到新地址。搬运只接受 64 对齐的目标，全程为两个已接受操作：

1. `POST /api/pools/shelf/relocations/begin`，正文含 `request`、`owner`、`grip` 与 `target`。目标必须空闲、可容纳原区段且 64 对齐。受理后源地址与目标地址同时占用，目标以 `moving` 区段入账，原 `grip` 仍解析到源地址；搬运在途时该标识的确认、取消、归还一律返回 `relocation_active`，其他客户端也无法申请任一地址。
2. 原持有人调用 `/api/pools/shelf/relocations/complete` 确认搬完，同一 `grip` 随即解析到目标，源地址立即开放给其他人重新申请；或调用 `/api/pools/shelf/relocations/cancel` 放弃搬运，只归还目标，源占用保持已确认。

`grips/release`（及 `cancel`、`confirm`）可带可选 `lo` 把请求绑定到持有的当前地址：搬运完成后旧地址已被新占用复用，重发携带旧 `lo` 的归还请求会收到 `address_mismatch`，新占用不受影响。所有搬运回执走同一条事件链与镜像通道，请求号重投沿用原结果，候补站重放只计数不改写。


## 值班路径

网页显示双站确认编号、介质区段和最近操作。策略变更使用当前设置版本。镜像暂缓后当前站继续接受申请。恢复镜像后可以核验候补；切换使用当前路由代次，最多留 120 毫秒等待复制追平，候补不一致时返回 409。已确认的区段与暂留区段都随真实数据一起换站。`/api/pools/{pool}/replicas/{site}/events` 暴露有序持久事件供独立复核。

## 容器演练

在无活动区段的演练环境运行。有使用中的介质池时，可以用单独的 Compose 项目名和端口建立同构环境。

```sh
KEEL_PORT=18115 docker compose -p spankeel-drill up -d --wait --wait-timeout 45 gateway mirror
KEEL_PORT=18115 docker compose -p spankeel-drill run --rm -T --no-deps driver
```

驱动按顺序复核半开区段及对齐、持有期限、布局策略、镜像暂缓、双站追平、交接、回执重投及事件重放。六个并发客户端持续跨越设置发布和换站请求；`relocation` 步骤用 64 对齐的已确认区段演练两步搬运：两处同时占用、地址争抢、换站确认、按源地址的过期归还被拒、取消只归还目标、回执重投以及并发申请/归还下的写入 p99。JSON 输出包括最初请求的失败数、p99、切换窗口内请求数、确认代次分布及两站事件重算。负载演练的 p99 上限为 250 毫秒。步骤可用 `python -m keel.rehearsal lifecycle`、`placement`、`relocation` 或 `traffic` 单独运行。运行失败后应检查活动区段与暂停状态，或用另一个隔离环境重演。

自动化测试套件延后。详见 [PROJECT_SPEC.md](PROJECT_SPEC.md) 的持久化与部署边界。
