# Spankeel 独立黑盒并发验证 · 客户端时间线

- run_id: `rvcfb6150dcbfb`
- 生成时间(UTC): 2026-12-12T06:59:37.292039+00:00
- 执行方式: `native-process`
- 写入入口(经故障代理): `http://127.0.0.1:18120`
- 直连核验入口: `http://127.0.0.1:18114`
- 有效在线写入 p99: **17.465 ms** (预算 250 ms, 采集开启) → PASS
- 结论: **pass**

## 1. 关键时间线（首次发送 / 超时 / 重投 / 换站 / 旧凭证归还）

| # | 时间(UTC) | 阶段 | 请求号 | 调用 | 结果 | 耗时ms | 关联 |
|--:|--|--|--|--|--|--:|--|
| 1 | 06:59:37.300 | `ensure_address_policy` | `rvcfb6150dcbfb-policy` | POST /pools/shelf/settings | 200 | 2.682 |  |
| 2 | 06:59:37.305 | `marker:fault_armed` | rvcfb6150dcbfb-s1lost | — | {"case_id": "core-legal", "logical_request": "rvcfb6150dcbfb-s1lost", "rule": "drop_first_response", "client_timeout_ms": 800} | — | |
| 3 | 06:59:37.305 | `lost_first_send` | `rvcfb6150dcbfb-s1lost` | POST /pools/shelf/reserve | **timeout** | 802.386 |  |
| 4 | 06:59:38.108 | `marker:timeout_observed` | rvcfb6150dcbfb-s1lost | — | {"case_id": "core-legal", "logical_request": "rvcfb6150dcbfb-s1lost", "attempt_id": "A00002", "duration_ms": 802.386, "transport": {"outcome": "timeout", "error | — | |
| 5 | 06:59:38.110 | `redeliver_lost` | `rvcfb6150dcbfb-s1lost` | POST /pools/shelf/reserve | 200 | 2.239 | seq=1 site=flint addr=[0,40) grip=e0c7ce95 |
| 6 | 06:59:38.112 | `confirm-old` | `rvcfb6150dcbfb-s2cfmOld` | POST /pools/shelf/grips/confirm | 200 | 3.304 | seq=2 site=flint addr=[0,40) grip=e0c7ce95 |
| 7 | 06:59:38.116 | `release-old-legit` | `rvcfb6150dcbfb-s3relOld` | POST /pools/shelf/grips/release | 200 | 3.406 | seq=3 site=flint addr=[0,40) grip=e0c7ce95 |
| 8 | 06:59:38.120 | `reuse-same-address` | `rvcfb6150dcbfb-s4reuse` | POST /pools/shelf/reserve | 200 | 4.808 | seq=4 site=flint addr=[0,40) grip=94cd4983 |
| 9 | 06:59:38.125 | `confirm-new` | `rvcfb6150dcbfb-s5cfmNew` | POST /pools/shelf/grips/confirm | 200 | 3.709 | seq=5 site=flint addr=[0,40) grip=94cd4983 |
| 10 | 06:59:38.129 | `old_credential_return` | `rvcfb6150dcbfb-s6badRet` | POST /pools/shelf/grips/release | 409 invalid_phase | 2.894 |  |
| 11 | 06:59:38.132 | `old_owner_new_grip` | `rvcfb6150dcbfb-s7badOwn` | POST /pools/shelf/grips/release | 409 wrong_owner | 3.359 |  |
| 12 | 06:59:38.136 | `delay_probe` | `rvcfb6150dcbfb-s8delay` | POST /pools/shelf/reserve | 200 | 125.589 | seq=6 site=flint addr=[48,64) grip=3396260c |
| 15 | 06:59:38.267 | `release-new-legit` | `rvcfb6150dcbfb-s11relNew` | POST /pools/shelf/grips/release | 200 | 1.761 | seq=9 site=flint addr=[0,40) grip=94cd4983 |
| 16 | 06:59:38.303 | `marker:workers_started` |  | — | {"shelf_workers": 3, "deep_workers": 4, "duration_s": 12.0, "shelf_interval": 0.12, "deep_interval": 0.05} | — | |
| 50 | 06:59:38.440 | `marker:switch_window` |  | — | {"phase": "pre-switch-converged", "epoch": 1, "active": "flint", "compare_matched": true, "in_flight": 0, "shelf_reserve_starts": 3} | — | |
| 117 | 06:59:38.621 | `switch_request` | `rvcfb6150dcbfb-switch` | POST /pools/shelf/switch | 200 | 108.473 | switch flint->mica epoch=2 tipseq=37 |
| 205 | 06:59:39.057 | `marker:switch_completed` |  | — | {"case_id": "shelf-switch", "from_site": "flint", "active": "mica", "epoch": 2, "server_occurred": "2026-12-12T06:59:38.727991+00:00", "operation_number": 2, "c | — | |
| 2984 | 06:59:50.303 | `marker:workers_stopped` |  | — | {"worker_cycles": 987, "worker_errors": 0} | — | |
| 2985 | 06:59:50.339 | `redeliver_cross_switch` | `rvcfb6150dcbfb-s1lost` | POST /pools/shelf/reserve | 200 | 1.724 | seq=1 site=flint addr=[0,40) grip=e0c7ce95 |
| 2986 | 06:59:50.341 | `stale_epoch_switch` | `rvcfb6150dcbfb-stale-switch` | POST /pools/shelf/switch | 409 epoch_changed | 1.486 |  |

## 2. 合法案例事实（请求号 / 地址 / 凭证）

### legitimate_lost_redelivery_and_reuse

```json
{
  "address_reuse_new_credential": {
    "address": [
      0,
      40
    ],
    "confirm_request": "rvcfb6150dcbfb-s5cfmNew",
    "grip": "94cd4983a17d4a888c6bfb9af340e3be",
    "owner": "rvcfb6150dcbfb-newB",
    "reserve_request": "rvcfb6150dcbfb-s4reuse"
  },
  "lost_first_send": {
    "body": {
      "alignment": 16,
      "hold_seconds": 120,
      "length": 40,
      "owner": "rvcfb6150dcbfb-oldA",
      "request": "rvcfb6150dcbfb-s1lost"
    },
    "client_attempt": "A00002",
    "client_timeout_ms": 800,
    "first_duration_ms": 802.386,
    "owner": "rvcfb6150dcbfb-oldA",
    "request": "rvcfb6150dcbfb-s1lost",
    "transport": {
      "error": "TimeoutError: timed out",
      "error_type": "TimeoutError",
      "outcome": "timeout"
    }
  },
  "new_credential_cleanup_release": {
    "request": "rvcfb6150dcbfb-s11relNew"
  },
  "old_credential_legit_lifecycle": {
    "address": [
      0,
      40
    ],
    "confirm_request": "rvcfb6150dcbfb-s2cfmOld",
    "grip": "e0c7ce95f54045cc9ab570307ce8fa52",
    "release_request": "rvcfb6150dcbfb-s3relOld"
  },
  "old_credential_return": {
    "address": [
      0,
      40
    ],
    "error": "invalid_phase",
    "error_details": {
      "phase": "released"
    },
    "http_status": 409,
    "new_grip_at_address": "94cd4983a17d4a888c6bfb9af340e3be",
    "new_owner": "rvcfb6150dcbfb-newB",
    "old_grip": "e0c7ce95f54045cc9ab570307ce8fa52",
    "owner": "rvcfb6150dcbfb-oldA",
    "request": "rvcfb6150dcbfb-s6badRet"
  },
  "old_owner_new_grip_probe": {
    "error": "wrong_owner",
    "http_status": 409,
    "request": "rvcfb6150dcbfb-s7badOwn"
  },
  "redelivery": {
    "address": [
      0,
      40
    ],
    "attempt": "A00003",
    "epoch": 1,
    "grip": "e0c7ce95f54045cc9ab570307ce8fa52",
    "repeated": true,
    "request": "rvcfb6150dcbfb-s1lost",
    "sequence": 1,
    "site": "flint"
  },
  "run_id": "rvcfb6150dcbfb",
  "transport_delay_probe": {
    "address": [
      48,
      64
    ],
    "duration_ms": 125.589,
    "request": "rvcfb6150dcbfb-s8delay",
    "sequence": 6
  }
}
```

### shelf_switch

```json
{
  "before": {
    "active": "flint",
    "epoch": 1
  },
  "client_window_ns": [
    1797058778621267344,
    1797058778729740281
  ],
  "http_status": 200,
  "overlap_probe": {
    "address": [
      0,
      16
    ],
    "client_attempt": "A00047",
    "confirm_status": 200,
    "duration_ms": 603.336,
    "epoch_at_reserve": 1,
    "grip": "fcad9e3d93074e7093fb34786df69208",
    "owner": "rvcfb6150dcbfb-swprobe",
    "release_status": 200,
    "request": "rvcfb6150dcbfb-switch-probe",
    "sequence": 19
  },
  "overlapping_write_attempts": [
    {
      "attempt_id": "A00096",
      "ended_ns": 1797058778625924061,
      "http_status": 200,
      "perf_population": true,
      "phase": "worker-release-shelf",
      "request": "rvcfb6150dcbfb-shelf-w1c0003-d",
      "started_ns": 1797058778617244836
    },
    {
      "attempt_id": "A00115",
      "ended_ns": 1797058778731122076,
      "http_status": 200,
      "perf_population": true,
      "phase": "worker-reserve-shelf",
      "request": "rvcfb6150dcbfb-shelf-w0c0004-r",
      "started_ns": 1797058778720660633
    },
    {
      "attempt_id": "A00047",
      "ended_ns": 1797058779044172936,
      "http_status": 200,
      "perf_population": false,
      "phase": "switch-overlap-probe",
      "request": "rvcfb6150dcbfb-switch-probe",
      "started_ns": 1797058778440837128
    }
  ],
  "pool": "shelf",
  "shelf_receipt_epoch_counts": {
    "1": 37,
    "2": 776
  },
  "successful_switch_attempt": "A00099",
  "switch_attempt_count": 1,
  "switch_attempts": [
    {
      "attempt_id": "A00099",
      "error": null,
      "http_status": 200,
      "phase": "switch_request"
    }
  ],
  "switch_request_body": {
    "epoch": 1
  },
  "switch_response": {
    "active": "mica",
    "epoch": 2,
    "from": "flint",
    "number": 2,
    "occurred": "2026-12-12T06:59:38.727991+00:00",
    "sequence": 37
  },
  "worker_cycles": 987,
  "worker_errors": []
}
```

## 3. 双站持久回执对账

- `shelf`: flint 事件 813 / mica 事件 813；两站历史相等=True；链校验通过=True；布局重算一致=True；入账回执 813
- `deep`: flint 事件 2160 / mica 事件 2160；两站历史相等=True；链校验通过=True；布局重算一致=True；入账回执 2160

## 4. 检查项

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

