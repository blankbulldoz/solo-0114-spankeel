# Spankeel 双站回执 · 独立黑盒并发验证报告

- run_id: `rvcfb6150dcbfb`
- 生成时间(UTC): 2026-12-12T06:59:37.292039+00:00
- 执行模式: `native-process`；写入入口 `http://127.0.0.1:18120`；直连核验 `http://127.0.0.1:18114`
- 干净证据裁决: **pass** （32/32 检查通过）
- 验证器对干净证据: **pass**，矛盾 0 项

## 1. 性能（采集开启，有效在线写入）

- 并发 worker 成功写样本 n=2961，p50=4.041 ms，p95=10.955 ms，**p99=17.465 ms**，max=32.321 ms；预算 250 ms → **PASS**
- 全部仪器化成功写（含核心案例/重投）n=2963，p99=17.465 ms
  - `deep`: n=2160 p99=18.019 ms max=32.321 ms
  - `shelf`: n=803 p99=15.384 ms max=19.941 ms

## 2. 合法案例：丢应答 → 超时 → 同号重投找回 → 旧凭证被拒 → 同地址新凭证持有

1. 首次发送请求 `rvcfb6150dcbfb-s1lost`（owner `rvcfb6150dcbfb-oldA`）经故障代理，代理已收到上游 200 但扣下应答；客户端 800 ms 超时，实测 802.386 ms，分类 `timeout`。
2. 同请求号同正文重投 `rvcfb6150dcbfb-s1lost` → `repeated=True`，原回执 sequence=1 site=flint grip=`e0c7ce95f540…` 地址 `[0,40)`。
3. 旧凭证生命周期：confirm `rvcfb6150dcbfb-s2cfmOld`、release `rvcfb6150dcbfb-s3relOld` （grip `e0c7ce95f540…`）。
4. 地址复用：新凭证 reserve `rvcfb6150dcbfb-s4reuse` / confirm `rvcfb6150dcbfb-s5cfmNew`，owner `rvcfb6150dcbfb-newB`，grip=`94cd4983a17d…`，同一地址 `[0,40)`。
5. 旧凭证归还请求 `rvcfb6150dcbfb-s6badRet` → HTTP 409 `invalid_phase`；相关地址 `[0, 40]`，旧 grip `e0c7ce95f540…`，地址上的新 grip `94cd4983a17d…`。
6. 传输延迟探针 `rvcfb6150dcbfb-s8delay`：延迟后成功，耗时 125.589 ms，sequence=6 地址 `[48, 64]`——延迟被识别为传输现象而非丢账。

## 3. 层架换站与深槽并发

- `shelf` 换站：`flint` epoch 1 → `mica` epoch 2，操作号 2，服务端时间 2026-12-12T06:59:38.727991+00:00；换站客户端窗口 [1797058778621267344, 1797058778729740281]。
- 与换站窗口重叠的 shelf 写尝试数：3；shelf 回执代次分布：{'1': 37, '2': 776}。
- 并发：shelf workers=3（周期 267），deep workers=4（周期 720），时长 12.0s，worker 错误 0 个。

## 4. 两站持久回执对账

| 池 | flint 事件 | mica 事件 | 两站相等 | 链校验 | 布局重算 | 入账数 |
|--|--:|--:|:--:|:--:|:--:|--:|
| `shelf` | 813 | 813 | True | True | True | 813 |
| `deep` | 2160 | 2160 | True | True | True | 2160 |

## 5. 含错证据的第一个反例（验证器输出）

### 误归还证据 `evidence-fault-wrongful-return.json`

```json
{
  "class": "wrongful_return",
  "pool": "shelf",
  "request": "rvcfb6150dcbfb-s6badRet",
  "timeline_seq": 10,
  "attempt_id": "A00008",
  "phase": "old_credential_return",
  "http_status_claimed": 200,
  "evidence_claim": {
    "action": "release",
    "sequence": 9000001,
    "response": {
      "request": "rvcfb6150dcbfb-s6badRet",
      "sequence": 9000001,
      "epoch": 1,
      "site": "flint",
      "policy_revision": 1,
      "action": "release",
      "changes": [
        {
          "grip": "e0c7ce95f54045cc9ab570307ce8fa52",
          "owner": "rvcfb6150dcbfb-oldA",
          "lo": 0,
          "hi": 40,
          "alignment": 16,
          "deadline": 1797058897308,
          "phase": "released"
        }
      ],
      "accepted_ms": 0
    }
  },
  "old_credential": {
    "grip": "e0c7ce95f54045cc9ab570307ce8fa52",
    "original_request": "rvcfb6150dcbfb-s1lost",
    "original_sequence": 1,
    "original_owner": "rvcfb6150dcbfb-oldA",
    "original_phase_in_chain": "held"
  },
  "address": [
    0,
    40
  ],
  "reused_by_new_credential": {
    "reuse_reserve": {
      "request": "rvcfb6150dcbfb-s4reuse",
      "sequence": 4,
      "action": "reserve",
      "site": "flint",
      "grip": "94cd4983a17d4a888c6bfb9af340e3be",
      "owner": "rvcfb6150dcbfb-newB",
      "phase": "held",
      "address": [
        0,
        40
      ]
    },
    "reuse_confirm": {
      "request": "rvcfb6150dcbfb-s5cfmNew",
      "sequence": 5,
      "action": "confirm",
      "site": "flint",
      "grip": "94cd4983a17d4a888c6bfb9af340e3be",
      "owner": "rvcfb6150dcbfb-newB",
      "phase": "committed",
      "address": [
        0,
        40
      ]
    },
    "reuse_release": {
      "request": "rvcfb6150dcbfb-s11relNew",
      "sequence": 9,
      "action": "release",
      "site": "flint",
      "grip": "94cd4983a17d4a888c6bfb9af340e3be",
      "owner": "rvcfb6150dcbfb-newB",
      "phase": "released",
      "address": [
        0,
        40
      ]
    },
    "all_address_events": [
      {
        "request": "rvcfb6150dcbfb-s4reuse",
        "sequence": 4,
        "action": "reserve",
        "site": "flint",
        "grip": "94cd4983a17d4a888c6bfb9af340e3be",
        "owner": "rvcfb6150dcbfb-newB",
        "phase": "held",
        "address": [
          0,
          40
        ]
      },
      {
        "request": "rvcfb6150dcbfb-s5cfmNew",
        "sequence": 5,
        "action": "confirm",
        "site": "flint",
        "grip": "94cd4983a17d4a888c6bfb9af340e3be",
        "owner": "rvcfb6150dcbfb-newB",
        "phase": "committed",
        "address": [
          0,
          40
        ]
      },
      {
        "request": "rvcfb6150dcbfb-s11relNew",
        "sequence": 9,
        "action": "release",
        "site": "flint",
        "grip": "94cd4983a17d4a888c6bfb9af340e3be",
        "owner": "rvcfb6150dcbfb-newB",
        "phase": "released",
        "address": [
          0,
          40
        ]
      }
    ]
  },
  "authoritative_reality": "the request has no journal event on either station; the real call was rejected before any state change"
}
```
- 预期清单命中：**True** （期望 wrongful_return / `rvcfb6150dcbfb-s6badRet` / 地址 [0, 40]）

### 漏入账证据 `evidence-fault-missing-confirmed.json`

```json
{
  "class": "missing_confirmed_receipt",
  "pool": "shelf",
  "request": "rvcfb6150dcbfb-s5cfmNew",
  "sequence": 5,
  "origin_site": "flint",
  "receipt_site": "flint",
  "epoch": 1,
  "addresses": [
    [
      0,
      40
    ]
  ],
  "address": [
    0,
    40
  ],
  "grips": [
    "94cd4983a17d4a888c6bfb9af340e3be"
  ],
  "evidence_booked": false,
  "evidence_index_equal": false
}
```
- 预期清单命中：**True** （期望 missing_confirmed_receipt / `rvcfb6150dcbfb-s5cfmNew` / 地址 [0, 40]）

## 6. 全部检查项

- [x] `health` gateway /health reports all databases ready
- [x] `policy-address` shelf policy pinned to address and mirror resumed
- [x] `core-gap` a gap fitting length=40 alignment=16 exists
- [x] `proxy-arm` fault rule armed: drop_response for rvcfb6150dcbfb-s1lost
- [x] `lost-send-timeout` first send times out after response withheld by proxy
- [x] `lost-commit-durable` the lost request is durably readable at the active station
- [x] `redeliver-recovers` identical redelivery returns the original receipt (repeated=true)
- [x] `address-first` first allocation lands at the predicted aligned address
- [x] `confirm-old` original owner confirms the held extent
- [x] `release-old-legit` original credential releases its own committed extent
- [x] `address-reuse` the freed address is reallocated to a new credential
- [x] `confirm-new` new credential confirms the reused address
- [x] `old-credential-rejected` old grip return after reuse is rejected (invalid_phase, old record released)
- [x] `wrong-owner-rejected` old owner cannot return the new credential's extent
- [x] `proxy-arm` fault rule armed: delay_response for rvcfb6150dcbfb-s8delay
- [x] `delay-not-loss` 120ms transport delay still yields the receipt
- [x] `delay-probe-cleanup` delayed extent confirmed and released
- [x] `release-new-legit` new credential releases the reused address
- [x] `converged-pre-switch` both pools replicated before switch
- [x] `proxy-arm` fault rule armed: delay_response for rvcfb6150dcbfb-switch-probe
- [x] `shelf-switch` one online shelf switch flint -> mica epoch 1->2 (switch attempts=1)
- [x] `workers-clean` all concurrent worker cycles completed without HTTP errors
- [x] `switch-window-overlap` shelf write attempts overlap the successful switch window
- [x] `epoch-crossing-writes` shelf writes observed under both pre and post switch epochs
- [x] `converged-post-traffic` both stations converge after concurrency + switch
- [x] `receipt-after-switch` original lost-case receipt remains served after switch with original site/sequence
- [x] `redeliver-cross-switch` identical request after switch still returns the original receipt
- [x] `stale-epoch-switch-rejected` switch with the pre-switch epoch is rejected
- [x] `ledger-shelf` shelf: two station chains identical, hash chain valid, layout recomputes
- [x] `ledger-deep` deep: two station chains identical, hash chain valid, layout recomputes
- [x] `p99-budget` instrumented valid online write p99 <= 250ms with collection on
- [x] `proxy-correlation` proxy independently records the dropped and delayed responses

