#!/usr/bin/env bash
# ==============================================================================
# Mac launchd One-Command Automation Installer
# Installs 4 LaunchAgents under ~/Library/LaunchAgents/:
#   1. com.plannerhub.morning      (Daily 07:30 JST)
#   2. com.plannerhub.evening      (Daily 18:00 JST)
#   3. com.plannerhub.night        (Daily 23:00 JST)
#   4. com.plannerhub.discord-bot  (Always-on real-time 1-line memo intake Bot)
#
# Optional flag:
#   --poll-only   Install 10-minute polling instead of the always-on Discord Bot
# ==============================================================================

set -euo pipefail

MODE="realtime"
if [[ "${1:-}" == "--poll-only" ]]; then
  MODE="poll"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
LOG_DIR="${REPO_ROOT}/data/logs"
UID_NUM="$(id -u)"

mkdir -p "${LAUNCH_AGENTS_DIR}" "${LOG_DIR}" "${REPO_ROOT}/data/state"

if [[ ! -f "${REPO_ROOT}/.env" ]]; then
  echo "⚠️  Warning: ${REPO_ROOT}/.env が見つかりません。先に .env を配置してからご利用ください。"
fi

# Choose Python binary (create .venv for realtime discord.py bot)
if [[ "${MODE}" == "realtime" ]]; then
  echo "📦 リアルタイム Discord Bot 用の仮想環境 (.venv) を準備しています..."
  if [[ ! -d "${REPO_ROOT}/.venv" ]]; then
    python3 -m venv "${REPO_ROOT}/.venv"
  fi
  "${REPO_ROOT}/.venv/bin/pip" install --quiet --upgrade pip
  "${REPO_ROOT}/.venv/bin/pip" install --quiet -r "${REPO_ROOT}/requirements.txt"
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python3"
  echo "✅ 仮想環境と discord.py の準備が完了しました (${PYTHON_BIN})"
else
  PYTHON_BIN="$(command -v python3)"
  echo "ℹ️  ポーリング専用モードで設定します (${PYTHON_BIN})"
fi

load_agent() {
  local label="$1"
  local plist="$2"
  launchctl bootout "gui/${UID_NUM}/${label}" 2>/dev/null || true
  launchctl unload -w "${plist}" 2>/dev/null || true
  if ! launchctl bootstrap "gui/${UID_NUM}" "${plist}" 2>/dev/null; then
    launchctl load -w "${plist}"
  fi
  echo "✅ 登録完了: ${label}"
}

write_scheduled_plist() {
  local label="$1"
  local slot="$2"
  local hour="$3"
  local minute="$4"
  local plist="${LAUNCH_AGENTS_DIR}/${label}.plist"

  cat > "${plist}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${REPO_ROOT}/scripts/run_scheduled_slot.py</string>
    <string>--slot</string>
    <string>${slot}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_ROOT}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>TZ</key>
    <string>Asia/Tokyo</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>${hour}</integer>
    <key>Minute</key>
    <integer>${minute}</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/${slot}.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/${slot}.err.log</string>
</dict>
</plist>
EOF

  load_agent "${label}" "${plist}"
}

# 1-3. Daily scheduled jobs (07:30 / 18:00 / 23:00 JST)
write_scheduled_plist "com.plannerhub.morning" "morning" 7 30
write_scheduled_plist "com.plannerhub.evening" "evening" 18 0
write_scheduled_plist "com.plannerhub.night"   "night"   23 0

# 4. Discord Intake Agent (Realtime Bot OR 10-minute Poller)
if [[ "${MODE}" == "realtime" ]]; then
  # Remove old poller if previously installed
  launchctl bootout "gui/${UID_NUM}/com.plannerhub.discord-poll" 2>/dev/null || true
  rm -f "${LAUNCH_AGENTS_DIR}/com.plannerhub.discord-poll.plist"

  BOT_LABEL="com.plannerhub.discord-bot"
  BOT_PLIST="${LAUNCH_AGENTS_DIR}/${BOT_LABEL}.plist"
  cat > "${BOT_PLIST}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${BOT_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${REPO_ROOT}/scripts/discord_bot.py</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_ROOT}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>TZ</key>
    <string>Asia/Tokyo</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/discord-bot.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/discord-bot.err.log</string>
</dict>
</plist>
EOF
  load_agent "${BOT_LABEL}" "${BOT_PLIST}"
else
  launchctl bootout "gui/${UID_NUM}/com.plannerhub.discord-bot" 2>/dev/null || true
  rm -f "${LAUNCH_AGENTS_DIR}/com.plannerhub.discord-bot.plist"

  POLL_LABEL="com.plannerhub.discord-poll"
  POLL_PLIST="${LAUNCH_AGENTS_DIR}/${POLL_LABEL}.plist"
  cat > "${POLL_PLIST}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${POLL_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${REPO_ROOT}/scripts/discord_poll.py</string>
    <string>--replan</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_ROOT}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>TZ</key>
    <string>Asia/Tokyo</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>StartInterval</key>
  <integer>600</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/discord-poll.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/discord-poll.err.log</string>
</dict>
</plist>
EOF
  load_agent "${POLL_LABEL}" "${POLL_PLIST}"
fi

echo ""
echo "🎉 Mac 自動実行のセットアップが完了しました！"
echo "  - 毎日 07:30 / 18:00 / 23:00 (JST) 自動通知＆Notion同期"
if [[ "${MODE}" == "realtime" ]]; then
  echo "  - Discord 1行メモ リアルタイム即時取り込み＆返信 Bot（常駐起動中）"
else
  echo "  - Discord 1行メモ 10分おき自動取り込み（ポーリング稼働中）"
fi
echo ""
echo "稼働確認: bash scripts/mac_launchd/status_mac_automation.sh"
echo "停止解除: bash scripts/mac_launchd/uninstall_mac_automation.sh"
