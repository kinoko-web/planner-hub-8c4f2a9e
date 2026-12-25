#!/usr/bin/env bash
# Cleanly unload and remove all Planner Hub Mac LaunchAgents.

set -euo pipefail

LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
UID_NUM="$(id -u)"

for label in \
  com.plannerhub.morning \
  com.plannerhub.evening \
  com.plannerhub.night \
  com.plannerhub.discord-bot \
  com.plannerhub.discord-poll; do
  plist="${LAUNCH_AGENTS_DIR}/${label}.plist"
  launchctl bootout "gui/${UID_NUM}/${label}" 2>/dev/null || true
  launchctl unload -w "${plist}" 2>/dev/null || true
  if [[ -f "${plist}" ]]; then
    rm -f "${plist}"
    echo "🗑️  削除しました: ${label}"
  fi
done

echo "✅ すべての Mac 自動実行ジョブを停止・解除しました。"
