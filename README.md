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

### 已确认区段的原地缩短与尾段预约

已确认的探针可在不归还、不换握手指纹的前提下原地缩短：`POST /api/pools/shelf/shorten` 提交原 `grip`、持有人、保留长度 `keep` 与可选的 `booking`。缩短后原区段的起点、`grip` 和持有人都保持不变，释放出的尾段除预约部分外立即回到可分配间隙。携带 `booking` 时按约定把尾段内首个对齐起点的一段记为已接受预约（含领取人、地址与领取期限），普通申请不能占用该段；领取人用原预约请求号经 `GET /api/pools/shelf/bookings/{request}` 查到承诺地址与期限，再以 `POST /api/pools/shelf/claim` 在期限内领取为新的暂留握手指纹。没有已接受预约时，普通申请取得空位后，迟到的旧约定无法翻转该分配。受约束的尾段只保留到领取或到期，到期由有界 `sweep` 清理（预约记为 `voided`）后重新可分配。

## 值班路径

网页显示双站确认编号、介质区段和最近操作。策略变更使用当前设置版本。镜像暂缓后当前站继续接受申请。恢复镜像后可以核验候补；切换使用当前路由代次，最多留 120 毫秒等待复制追平，候补不一致时返回 409。已确认的区段与暂留区段都随真实数据一起换站。`/api/pools/{pool}/replicas/{site}/events` 暴露有序持久事件供独立复核。

## 容器演练

在无活动区段的演练环境运行。有使用中的介质池时，可以用单独的 Compose 项目名和端口建立同构环境。

```sh
KEEL_PORT=18115 docker compose -p spankeel-drill up -d --wait --wait-timeout 45 gateway mirror
KEEL_PORT=18115 docker compose -p spankeel-drill run --rm -T --no-deps driver
```

驱动按顺序复核半开区段及对齐、持有期限、布局策略、镜像暂缓、双站追平、交接、回执重投及事件重放。六个并发客户端持续跨越设置发布和换站请求。JSON 输出包括最初请求的失败数、p99、切换窗口内请求数、确认代次分布及两站事件重算。负载演练的 p99 上限为 250 毫秒。四个步骤可用 `python -m keel.rehearsal lifecycle`、`placement`、`handoffs` 或 `traffic` 单独运行。`handoffs` 用同一布局和同一缩短操作做两轮（仅改变相邻班组是否接受预约），在预约与领取之间切站让接受、第三方领用与到期清理重叠，并以 32 次成对的缩短与接续复演守住 250 毫秒 p99 上限。运行失败后应检查活动区段与暂停状态，或用另一个隔离环境重演。

自动化测试套件延后。详见 [PROJECT_SPEC.md](PROJECT_SPEC.md) 的持久化与部署边界。
