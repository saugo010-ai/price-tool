#!/bin/bash
# 商品棚の通知の集計を1回作る。爆速通知の logs は読むだけ。
#   LOGS = 爆速通知の logs フォルダ   OUT = ページを出す先
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
LOGS="${LOGS:-$HOME/Applications/mercari-flea-notify/logs}"
OUT="${OUT:-$HERE/out}"
cd "$HERE"
exec python3 -m shelf_stats build --logs "$LOGS" --out "$OUT" "$@"
