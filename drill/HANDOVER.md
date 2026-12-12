# 层架池换站接班作业单

换站把层架池（`shelf`）的分配权从燧石站（`flint`）交到云母站（`mica`）。等候班组
要的是原持有人刚交还的那段长地址 `[0, 256)`。原持有人只记得按了“归还”，没有看到
响应。本作业单用同一份初始布局和同一份等候单跑两个分支，结论不同，复演步骤相同。

演练环境是独立的双站 Stack：`drill/handover.sh` 用独立 Compose 项目名
`spankeel-handover` 和端口 `18116`，两个数据卷、控制账、Redis 与生产路径隔离。

## 同一初始布局

| 顺序 | 请求号 | 持有人 | 动作 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | `orig-reserve` | `holder-orig` | 申请 256 单元、128 对齐 | `[0, 256)` |
| 2 | `orig-confirm` | `holder-orig` | 确认 | `[0, 256)` 已确认 |
| 3 | `other-reserve` | `holder-other` | 申请同样的长度与对齐 | `[256, 512)` |
| 4 | `other-confirm` | `holder-other` | 确认 | `[256, 512)` 已确认 |

同一份等候单（两分支都用它）：

```json
{"request":"wait-reserve","owner":"holder-wait","length":256,"alignment":128,"hold_seconds":120}
```

确认叫 `wait-confirm`。首选地址 `[0, 256)`；两段备选是 `[256, 512)` 与 `[512, 768)`。

## 分支 A：证据齐备时办完领用

1. 原持有人按归还：`POST /api/pools/shelf/grips/release`，请求号 `orig-release`。
   回执的区段为 `released`，同一 `grip`，这就是“归还已落账”的唯一证明。
2. 等双站一致：`GET /api/pools/shelf/compare` 的 `matched` 为真，记下当时的
   `sequence` 和 `epoch`。
3. 换站：`POST /api/pools/shelf/switch`，带当时的 `epoch`。响应给出
   `from=flint`、`active=mica`、新 `epoch=2` 和接管时的确认号。
4. 换站后先查原请求号：`orig-reserve`、`orig-confirm`、`orig-release` 仍返回
   原回执，`site` 仍是 `flint`、`epoch` 仍是 `1`。原持有人再拿旧 `grip` 动作只会
   得到 `invalid_phase`。
5. 等候班组按同一份等候单申请：`wait-reserve` 拿到 `[0, 256)` 和新的 `grip`，
   再 `wait-confirm` 确认。旧 `grip` 与新 `grip` 不同，旧标识不能作用到新占用。
6. 等双站一致，交出接班包。

接班包（`handover-a` 的 `takeover_packet`）：

- `claimed_range`: `[0, 256)`，`claimed_grip` 是新持有标识；
- `original_release_receipt`: `orig-release` 的回执（原归还证明）；
- `claim_reserve_receipt` / `claim_confirm_receipt`: 等候班组的领用与确认回执；
- `confirmation_positions`: 当时两站的确认位置，如 `{"flint": 7, "mica": 7}`；
- `epoch=2`、`active=mica`，与 `layout` 的 `sequence`、`extent_digest` 同一快照。

## 分支 B：归还没有落账

1. 原持有人按了归还，但请求被拒：`orig-release-missed` 用错持有人，返回
   `wrong_owner`。随后 `GET /api/pools/shelf/receipts/orig-release-missed` 是
   **404 `unknown_request`**——账里根本没有这次归还，原持有人“看到响应”与否都
   不改变这一点。
2. 换站（同上）。首选地址 `[0, 256)` 仍被 **`orig-confirm` 这张未收回的原持有人
   确认**占着，`phase=committed`，双站都一致。它就是挡住首选地址的那张单。
3. 备选地址里，`[256, 512)` 在候补确认之前已被 `other-confirm` 领走，不能兑现；
   `[512, 768)` 现场可兑现。
4. 等候班组申请 `wait-reserve`，按地址优先拿到 `[512, 768)`，`wait-confirm` 确认。
5. 新握手检查：`[256, 512)` 上已有 `other-confirm` 的新握手，它属于另一张单，
   **不是原归还的证明**。拿原持有人身份去动它只会得到 `wrong_owner`；原归还的
   证明只能是 `orig-release` 回执，而这个分支里它不存在。

接班包（`handover-b` 的 `takeover_packet`）：

- `blocker`: 首选 `[0, 256)` 与挡路的 `orig-confirm`（含回执、`grip`、`owner`）；
- `alternatives`: `[256, 512)` 标 `taken_before_standby_confirmation`，
  `[512, 768)` 标 `redeemable_now`；
- `claimed_range`: `[512, 768)`，`claim_confirm_receipt` 为已确认；
- `missing_release_lookup`: `orig-release-missed` 的 404 回执；
- `confirmation_positions`: 接手时两站确认位置。

## 换站窗口与负载口径

深槽池（`deep`）全程跑常规负载：3 个客户端、8 ms 间隔，申请→确认→归还。
换站窗口从 `switch` 请求发出算到接管后 150 ms 稳定期，窗口内两个池的每一次
**首投被接受的写入**都逐条记在 `traffic.writes_in_switch_window`（请求号、
`sequence`、`epoch`、`site`、`phase`、`grip`、区段、延迟）。统计：

- `traffic.p99_ms`：本次全部首投写入的 p99，门槛沿用演练的 **250 ms**；
- `traffic.switch_window.p99_ms`：窗口内写入的 p99，同样不过 250 ms；
- `writes_before_window` / `writes_after_window`：窗口前后各有写入，证明负载
  贯穿“查证到办完接班”的整段时间；
- `sequence_span`：按池列出窗口内的确认号范围，确认号连续、无空洞。

## 接班人独立复查

`handover-audit-a` / `handover-audit-b` 只发只读请求，不需要重跑写入分支：

```
GET /api/pools/shelf/receipts/{request}   # 固定请求号逐个取回执
GET /api/pools/shelf/replicas/flint/events?after=0&limit=100
GET /api/pools/shelf/replicas/mica/events?after=0&limit=100
GET /api/pools/shelf/compare
GET /api/pools/shelf/layout?alignment=128
```

复查会独立重算：两站事件链逐条相同、每条回执与链中同号事件一致、首选/备选地址
的归属与分支结论一致、`orig-release-missed` 仍是 404、挡路确认仍是 `committed`。
输出里的 `checks` 全为真才算接班成立。

## 复演命令

```sh
drill/handover.sh up
drill/handover.sh a
drill/handover.sh audit-a
drill/handover.sh reset
drill/handover.sh b
drill/handover.sh audit-b
drill/handover.sh down
```

`reset` 会 `down -v` 后重建，两个分支因此都从同一初始布局起步。若不想拆环境，
也可以每次分支前跑 `reset`，分支与复查成对执行即可。失败时不要在同一布局上
重跑，先 `reset`。
