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

## 介质维护清场

值班员为下次介质维护登记半开区段的清场窗口：`POST /api/pools/shelf/clearances` 提交 `request`、`lo`、`hi`、`start_ms` 与 `end_ms`（毫秒时钟）。登记生效后，窗口内从未腾空的单元不再分配给普通申请，窗口外或已释放腾空的部分照常服务；既有占用按原语义确认、取消或归还，每次释放都会收缩对应窗口的屏障。同一请求号重投登记返回原回执，不同正文交换请求号被拒绝；同范围的新窗口需等旧窗口关闭后再登记。

`GET /api/pools/shelf/clearances/{request}` 查阅窗口状态。维护侧在截止前调用 `POST /api/pools/shelf/maintenance/claim`：窗口内已无活占用时一次取得完整维护区段（`maintenance` 阶段，仅可归还），仍有占用时返回 409 并在 `blocking` 列出挡住维护的持有标识。到截止时刻 `POST /api/pools/shelf/maintenance/claim` 会被拒绝，改用 `POST /api/pools/shelf/maintenance/conclude` 交接：窗口关闭并固化 `vacant` 或 `blocked` 结论与阻挡标识，截止后窗口不再阻挡新申请。清场记录、屏障收缩与交接结论都进入事件链，随镜像复制到候补站，换站后重投登记保持同一份窗口、确认号与结论。值班页可登记窗口、查看阻挡标识并执行承接与截止交接。

## 值班路径

网页显示双站确认编号、介质区段和最近操作。策略变更使用当前设置版本。镜像暂缓后当前站继续接受申请。恢复镜像后可以核验候补；切换使用当前路由代次，最多留 120 毫秒等待复制追平，候补不一致时返回 409。已确认的区段与暂留区段都随真实数据一起换站。`/api/pools/{pool}/replicas/{site}/events` 暴露有序持久事件供独立复核。

## 容器演练

在无活动区段的演练环境运行。有使用中的介质池时，可以用单独的 Compose 项目名和端口建立同构环境。

```sh
KEEL_PORT=18115 docker compose -p spankeel-drill up -d --wait --wait-timeout 45 gateway mirror
KEEL_PORT=18115 docker compose -p spankeel-drill run --rm -T --no-deps driver
```

驱动按顺序复核半开区段及对齐、持有期限、布局策略、镜像暂缓、双站追平、交接、回执重投及事件重放。六个并发客户端持续跨越设置发布和换站请求。JSON 输出包括最初请求的失败数、p99、切换窗口内请求数、确认代次分布及两站事件重算。负载演练的 p99 上限为 250 毫秒。四个步骤可用 `python -m keel.rehearsal lifecycle`、`placement`、`traffic` 或 `clearance` 单独运行。`clearance` 在层架池 `[96,160)` 上执行两次清场演练：一次两笔占用全部提前退出并由维护申请取得完整区段，一次仅退出一笔并在截止交接列出剩余阻挡标识；两次演练都在截止前换站并重投登记，期间保持普通流量与深槽池写入。运行失败后应检查活动区段与暂停状态，或用另一个隔离环境重演。

自动化测试套件延后。详见 [PROJECT_SPEC.md](PROJECT_SPEC.md) 的持久化与部署边界。
