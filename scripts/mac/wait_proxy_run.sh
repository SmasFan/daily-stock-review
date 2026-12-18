#!/bin/bash
# LaunchAgent 启动前等待 VPS 固定出口代理可用（服务开机自启时隧道可能还没建立）
PROXY="${PROXY_CHECK_PROXY:-http://127.0.0.1:7899}"
URL="${PROXY_CHECK_URL:-https://fapi.binance.com/fapi/v1/time}"
for i in $(seq 1 90); do
  if /usr/bin/curl -sS -m 5 -x "$PROXY" -o /dev/null "$URL" 2>/dev/null; then
    break
  fi
  sleep 2
done
exec "$@"
