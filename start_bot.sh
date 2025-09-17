#!/bin/bash

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "📍 Working directory: $SCRIPT_DIR"

# Activate virtual environment if present
if [ -f .venv/bin/activate ]; then
  source .venv/bin/activate
fi

# Kill existing process from bot.pid if alive
if [ -f bot.pid ]; then
  OLD_PID=$(cat bot.pid || true)
  if [ -n "${OLD_PID:-}" ] && ps -p "$OLD_PID" > /dev/null 2>&1; then
    echo "🛑 Stopping existing bot PID $OLD_PID"
    kill "$OLD_PID" 2>/dev/null || true
    sleep 2
  fi
fi

# Kill any stray bot.py processes (safety)
PIDS=$(ps aux | grep -i "bot.py" | grep -v grep | awk '{print $2}' | xargs || true)
if [ -n "$PIDS" ]; then
  echo "🧹 Cleaning stray bot.py processes: $PIDS"
  kill $PIDS 2>/dev/null || true
  sleep 2
fi

# Start single instance
nohup python bot.py > bot.log 2>&1 &
NEW_PID=$!
echo $NEW_PID > bot.pid

echo "🚀 Started bot PID $NEW_PID"

# Validate only one instance running
sleep 5
COUNT=$(ps aux | grep -i "bot.py" | grep -v grep | wc -l | tr -d ' ')
ps aux | grep -i "bot.py" | grep -v grep || true

echo "🔎 Detected bot.py process count: $COUNT"
if [ "$COUNT" -ne 1 ]; then
  echo "❌ Validation failed: expected 1 process, found $COUNT"
  exit 1
fi

echo "✅ Validation passed: exactly one bot process running (PID $NEW_PID)" 