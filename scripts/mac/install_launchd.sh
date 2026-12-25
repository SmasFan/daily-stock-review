#!/bin/bash
# 安装/卸载 macOS launchd 定时任务（替代 WSL 上的 cron）
#
#   bash scripts/mac/install_launchd.sh install     # 安装并加载全部任务
#   bash scripts/mac/install_launchd.sh install-a-share  # 仅 A 股本地调度
#   bash scripts/mac/install_launchd.sh uninstall   # 停止并删除
#   bash scripts/mac/install_launchd.sh status      # 查看状态
#
# 与 cron 的差别：
#   - 电脑睡眠时 cron 直接丢过任务；launchd 的 StartCalendarInterval 会在唤醒后补跑一次
#   - launchd 崩溃自动重启（serve 用 KeepAlive），日志自动落文件
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AGENT="$HOME/Library/LaunchAgents"
LOGDIR="$ROOT/data/logs"
PY=/usr/bin/python3
ENTRY="$ROOT/scripts/mac/dsr.py"
PREFIX=com.smas.dsr
LOCAL_ARG=""

mkdir -p "$AGENT" "$LOGDIR"

plist_calendar() {  # $1=name  $2=hour  $3=minute
  local name=$1 hour=$2 minute=$3
  cat > "$AGENT/$PREFIX.$name.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$name</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>$ENTRY</string><string>$name</string>$LOCAL_ARG
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>$minute</integer></dict>
    <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>$minute</integer></dict>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>$minute</integer></dict>
    <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>$minute</integer></dict>
    <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>$minute</integer></dict>
  </array>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>$LOGDIR/$name.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/$name.log</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF
}

plist_interval() {  # $1=name  $2=seconds
  local name=$1 secs=$2
  cat > "$AGENT/$PREFIX.$name.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$name</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>$ENTRY</string><string>$name</string>$LOCAL_ARG
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StartInterval</key><integer>$secs</integer>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>$LOGDIR/$name.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/$name.log</string>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
</dict>
</plist>
EOF
}

plist_usclose() {  # 美股指数刷新：每 15min 跑一次，脚本内判美股时段（北京 21:00–06:00）才真正拉数据
  local name=usclose
  cat > "$AGENT/$PREFIX.$name.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$name</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>$ENTRY</string><string>usclose</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StartInterval</key>
  <integer>900</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$LOGDIR/$name.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/$name.log</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF
}

plist_monitor() {  # 量化健康日报：周一~周五 20:30；周报：周日 20:35
  local name=$1 action=$2 hour=$3 minute=$4 weekdays=$5
  cat > "$AGENT/$PREFIX.$name.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$name</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>$ENTRY</string><string>$action</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>$weekdays</array>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>$LOGDIR/$name.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/$name.log</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF
}

plist_awake() {
  cat > "$AGENT/$PREFIX.awake.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.awake</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/caffeinate</string><string>-i</string><string>-s</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$LOGDIR/awake.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/awake.log</string>
</dict>
</plist>
EOF
}

plist_bnproxywatch() {  # 币安假死自愈：每 3min 检测决策停滞→重启引擎重建 ccxt session，连失败才切节点
  local name=bn-proxy-watch
  cat > "$HOME/Library/LaunchAgents/com.smas.$name.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.smas.$name</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>$ROOT/binance-llm-bot/proxy_watch.py</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT/binance-llm-bot</string>
  <key>StartInterval</key><integer>180</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$ROOT/binance-llm-bot/proxy_watch.log</string>
  <key>StandardErrorPath</key><string>$ROOT/binance-llm-bot/proxy_watch.log</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF
}

plist_serve() {
  cat > "$AGENT/$PREFIX.serve.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.serve</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>$ENTRY</string><string>serve</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOGDIR/serve.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/serve.log</string>
</dict>
</plist>
EOF
}

plist_bnstatus() {  # 状态页：30s 写 data/binance_status.json，DSR Bar 顶栏与币安页的数据源
  cat > "$AGENT/$PREFIX.bnstatus.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.bnstatus</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/smas/b/bin/python3</string><string>-u</string><string>$ROOT/binance-llm-bot/status_page.py</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT/binance-llm-bot</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/Users/smas/b/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$LOGDIR/binance_status.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/binance_status.log</string>
</dict>
</plist>
EOF
}

plist_dsrbar() {  # 菜单栏 DSR Bar（构建产物需已在 /Applications/DSR Bar.app）
  cat > "$AGENT/$PREFIX.dsrbar.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.dsrbar</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Applications/DSR Bar.app/Contents/MacOS/DSR Bar</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOGDIR/dsrbar.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/dsrbar.log</string>
</dict>
</plist>
EOF
}

load_one() {
  local label=$1 file="$AGENT/$PREFIX.$1.plist"
  launchctl bootout "gui/$UID/$PREFIX.$label" 2>/dev/null
  if launchctl bootstrap "gui/$UID" "$file" 2>/dev/null; then
    echo "  ✓ 已加载 $label"
  elif launchctl load -w "$file" 2>/dev/null; then
    echo "  ✓ 已加载 $label (load 回退)"
  else
    echo "  ✗ 加载失败 $label"
    return 1
  fi
}

case "${1:-install}" in
  install-a-share)
    LOCAL_ARG="<string>--a-share-local</string>"
    plist_calendar recommend 9 5
    plist_calendar review 15 40
    plist_interval intraday 300
    plist_interval simscan 120
    plist_interval external 10800
    plist_interval a-share-health 300
    failed=0
    for n in recommend review intraday simscan external a-share-health; do
      plutil -lint "$AGENT/$PREFIX.$n.plist" >/dev/null && load_one "$n" || failed=1
    done
    exit "$failed"
    ;;
  install)
    echo "生成 launchd 任务（项目根: ${ROOT}）"
    plist_calendar recommend 9 5
    plist_calendar review 15 40
    plist_interval intraday 300
    plist_interval simscan 120
    plist_interval external 10800
    plist_usclose
    plist_monitor monitor daily 20 "30" "
    <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>6</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>7</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>"
    plist_monitor monweekly monweekly 20 "35" "
    <dict><key>Weekday</key><integer>7</integer><key>Hour</key><integer>20</integer><key>Minute</key><integer>35</integer></dict>"
    plist_awake
    plist_serve
    plist_bnproxywatch
    plist_bnstatus
    plist_dsrbar
    # 原来的裸 http.server 交给 launchd 托管
    pkill -f "http.server 8000" 2>/dev/null
    for n in awake recommend review intraday simscan external usclose monitor monweekly serve bnstatus dsrbar; do load_one "$n"; done
    # 美股模拟盘已合并至币安统一页，清理旧任务（如曾安装）
    launchctl bootout "gui/$UID/$PREFIX.ussim" 2>/dev/null || true
    rm -f "$AGENT/$PREFIX.ussim.plist"
    launchctl bootout "gui/$UID/com.smas.bn-proxy-watch" 2>/dev/null
    launchctl bootstrap "gui/$UID" "$HOME/Library/LaunchAgents/com.smas.bn-proxy-watch.plist" 2>/dev/null && echo "  ✓ 已加载 bn-proxy-watch"
    echo
    echo "完成。日志: $LOGDIR/   统一任务日志: $ROOT/data/auto_run.log"
    echo "页面: http://127.0.0.1:8000/"
    ;;
  uninstall)
    launchctl bootout "gui/$UID/com.smas.bn-proxy-watch" 2>/dev/null; rm -f "$HOME/Library/LaunchAgents/com.smas.bn-proxy-watch.plist"
    for n in awake recommend review intraday simscan external usclose monitor monweekly serve a-share-health; do
      launchctl bootout "gui/$UID/$PREFIX.$n" 2>/dev/null || launchctl unload -w "$AGENT/$PREFIX.$n.plist" 2>/dev/null
      rm -f "$AGENT/$PREFIX.$n.plist"
      echo "  ✓ 已卸载 $PREFIX.$n"
    done
    ;;
  status)
    launchctl list | grep "dsr\." || echo "没有加载中的 dsr 任务"
    echo
    $PY "$ENTRY" status
    ;;
  *)
    echo "用法: $0 {install|install-a-share|uninstall|status}"; exit 1;;
esac
