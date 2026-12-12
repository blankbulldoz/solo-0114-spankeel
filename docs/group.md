# 整组领用与下一班连续区段

## 新入口

- `POST /api/pools/{pool}/group`：一次提交整组探针（`probes` 数组，每支 `length`/`alignment`），按组申请。整组作为一个确认号、一条账目一次落账；任何一支放不下就整单返回 409 `no_group_extent`，不会只写一半。
- `POST /api/pools/{pool}/group` 的 `keep_length` 要求保留一段连续对齐起跑线给下一班；`preferred_lo` 可指出本次确认时布局里看到的那段（见 `forecast`）。组会挑“放得下整组、也放得下保留窗口”的最窄间隙；指定窗口放不下时会自动换一段并回报新的 `kept`。实在没有任何连续窗口时，整组仍一次落账，只是 `group.kept` 为 `null`。
- `POST /api/pools/{pool}/forecast`：用同一组 `probes` 与 `keep_length` 在**同一快照**上复算：整组若现在领会落在哪里（`group`），下一班还能整段领到哪段（`forecast`），以及所有可保留的 `windows`。`preferred_lo` 能把本次确认的布局带回来，复算下一班是否仍是那段。

回执中的 `group` 记录 `kept`（保留起跑线）、`preferred_lo`、`alignment`、`keep_length`、`members`；每支探针仍各有 `grip`，可继续走 `confirm`/`cancel`/`release`，回执也可按 `request` 跨站查回。

## 放置规则

组内按最长优先打包，每支都落在某个间隙内并满足自身对齐；组被放进“能装下整组加保留窗口”的最窄间隙，保留窗口不被打散。逐支领用时仍沿用池策略 `address`/`narrow`，组领用不受“前几支先占走最后一支的空间”影响。

## 两轮对照

同一池、同一对齐（16）、同一组与同一 `keep_length`（112）做两轮，总可用量与碎块数相同（32 个空隙），只把其中一块碎片换了位置：

- 第一轮：逐支按当前策略领用会在第 8 支前失败（`no_aligned_extent`）；整组仍一次领齐 8 支，并且下一班复算到同一段 `[lo, hi)` 连续起跑线。
- 第二轮：同样 8 支整组一次领齐（`group.kept` 为 `null`），但复算显示没有任何可整段领到的连续区段（`windows` 为空）。整组不会半落，坏请求返回 `no_group_extent` 时池内区段数不变。
- 两轮里组办理期间同池另有一笔不涉候选区段的短写入，深槽池同时跑自己的正常流量；两者都照常收到确认号。

## 演练

```sh
docker compose run --rm -T --no-deps driver python -m keel.rehearsal group   # 整组、复算、重复提交
docker compose run --rm -T --no-deps driver python -m keel.rehearsal traffic # 含整组写入与 p99 预算
```

`group` 在工作池里按上面的两轮对照铺 32 个空隙（8 支长度不同的探针），验证逐支一遍领不全的碎局里整组仍能一次领齐并复算出下一班的连续区段，也验证另一碎局只有散开的空量。`traffic` 在层架池的写流量中加入整组申请（另一台写入只写深槽池），p99 仍以 250 毫秒为上限。
