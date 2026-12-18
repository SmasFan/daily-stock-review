#!/bin/bash
# 安装本机方案 2 的 LaunchAgents（Mac 全栈运行，VPS 只做固定 IP 出口）。
# 用法：bash scripts/mac/install_binance_local.sh
set -e
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BT="$ROOT/binance-llm-bot"
AGENT="$HOME/Library/LaunchAgents"
VPS_HOST="${BN_VPS_HOST:-root@YOUR_VPS_IP}"
TUNNEL_PORT="${BN_TUNNEL_PORT:-7899}"
REMOTE_PROXY_PORT="${BN_REMOTE_PROXY_PORT:-8888}"
PY="${BN_PY:-~/b/bin/python3}"
NODE="${BN_NODE:-~/.local/share/pi-node/current/bin/node}"
mkdir -p "$AGENT"

write_plist() {
  local label="$1" file="$2"
  cat > "$AGENT/$label.plist"
  echo "  ✓ $label.plist"
}

echo "安装 LaunchAgents（ROOT=$ROOT）"

write_plist com.dsr.vpstunnel "$AGENT/com.dsr.vpstunnel.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.dsr.vpstunnel</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/ssh</string><string>-N</string>
    <string>-L</string><string>127.0.0.1:$TUNNEL_PORT:127.0.0.1:$REMOTE_PROXY_PORT</string>
    <string>-o</string><string>BatchMode=yes</string>
    <string>-o</string><string>ExitOnForwardFailure=yes</string>
    <string>-o</string><string>ServerAliveInterval=15</string>
    <string>-o</string><string>ServerAliveCountMax=3</string>
    <string>-o</string><string>StrictHostKeyChecking=accept-new</string>
    <string>$VPS_HOST</string>
  </array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>/tmp/dsr_vpstunnel.log</string>
  <key>StandardErrorPath</key><string>/tmp/dsr_vpstunnel.log</string>
</dict></plist>
EOF

bot_plist() {
  local label="$1" script="$2" logname="$3"; shift 3
  local args=""
  for a in "$@"; do args="$args    <string>$a</string>\n"; done
  write_plist "$label" "$AGENT/$label.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string>
    <string>$ROOT/scripts/mac/wait_proxy_run.sh</string>
    <string>$PY</string><string>-u</string><string>$BT/$script</string>
$(printf '%b' "$args")  </array>
  <key>WorkingDirectory</key><string>$BT</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>~/b/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$BT/$logname</string>
  <key>StandardErrorPath</key><string>$BT/$logname</string>
</dict></plist>
EOF
}

bot_plist com.dsr.bn-arena arena_engine.py arena.log
bot_plist com.dsr.bn-perp perp_sim.py perp.log --loop --interval 900
bot_plist com.dsr.bn-short15m short15m_paper.py short15m.log

write_plist com.dsr.serve7584 "$AGENT/com.dsr.serve7584.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.dsr.serve7584</string>
  <key>ProgramArguments</key><array>
    <string>$NODE</string><string>$ROOT/serve.js</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>~/.local/share/pi-node/current/bin:~/b/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>/tmp/dsr_serve7584.log</string>
  <key>StandardErrorPath</key><string>/tmp/dsr_serve7584.log</string>
</dict></plist>
EOF

write_plist com.dsr.awake "$AGENT/com.dsr.awake.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.dsr.awake</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/caffeinate</string><string>-i</string><string>-m</string><string>-s</string>
  </array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/tmp/dsr_awake.log</string>
  <key>StandardErrorPath</key><string>/tmp/dsr_awake.log</string>
</dict></plist>
EOF

for label in com.dsr.vpstunnel com.dsr.bn-arena com.dsr.bn-perp com.dsr.bn-short15m com.dsr.serve7584 com.dsr.awake; do
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$AGENT/$label.plist"
  echo "  ▶ loaded $label"
done

echo "完成。页面 http://127.0.0.1:7584/binance.html"
echo "密钥请在 $BT/.env 中配置，禁止提交到仓库。"
