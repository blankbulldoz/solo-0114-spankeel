#!/usr/bin/env bash
# 双站接班演练：两个分支各用一份全新初始布局，各自切一次层架池。
#
#   drill/handover.sh up      # 起独立的演练 Stack（Docker）
#   drill/handover.sh a       # 分支 A：归还有回执，等候班组领回首选地址
#   drill/handover.sh audit-a # 接班人以只读方式独立复查分支 A
#   drill/handover.sh b       # 分支 B：归还根本没落账，领取可兑现的备选地址
#   drill/handover.sh audit-b # 接班人以只读方式独立复查分支 B
#   drill/handover.sh reset   # 丢掉本次演练的卷，恢复同一初始布局
#   drill/handover.sh down
#
# 每个分支开始前必须 reset：分支从同一份初始布局起步，且要求层架池没有活动区段。
set -euo pipefail

PROJECT=${KEEL_DRILL_PROJECT:-spankeel-handover}
export KEEL_PORT=${KEEL_DRILL_PORT:-18116}
COMPOSE=(docker compose -p "$PROJECT")

run() { "${COMPOSE[@]}" run --rm -T --no-deps driver python -m keel.rehearsal "$1"; }

case "${1:-}" in
  up)
    "${COMPOSE[@]}" up -d --wait --wait-timeout 45 gateway mirror
    ;;
  a|b|audit-a|audit-b)
    run "handover-${1}"
    ;;
  reset)
    "${COMPOSE[@]}" down -v
    "${COMPOSE[@]}" up -d --wait --wait-timeout 45 gateway mirror
    ;;
  down)
    "${COMPOSE[@]}" down -v
    ;;
  *)
    echo "usage: $0 {up|a|audit-a|b|audit-b|reset|down}" >&2
    exit 2
    ;;
esac
