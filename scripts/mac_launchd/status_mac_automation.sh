#!/usr/bin/env bash
# Check status and recent logs of Planner Hub Mac LaunchAgents.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
LOG_DIR="${REPO_ROOT}/data/logs"

echo "=== 登録済み LaunchAgents (com.plannerhub.*) ==="
launchctl list | grep "com.plannerhub" || echo "(未登録)"

echo ""
echo "=== リアルタイム Discord Bot ログ (直近15行) ==="
if [[ -f "${LOG_DIR}/discord-bot.log" ]]; then
  tail -n 15 "${LOG_DIR}/discord-bot.log"
else
  echo "(まだログがありません)"
fi

if [[ -s "${LOG_DIR}/discord-bot.err.log" ]]; then
  echo ""
  echo "=== Discord Bot エラーログ (直近15行) ==="
  tail -n 15 "${LOG_DIR}/discord-bot.err.log"
fi
