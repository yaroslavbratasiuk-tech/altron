#!/bin/bash
# Uninstall script for Альтрон auto-stop
set -e

PROJECT_DIR="/Users/yaroslavbratasiuk/projects/altron"

PLIST_NAME="com.yaroslav.altron.plist"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_NAME"
LOG_DIR="$HOME/Library/Logs"
LOG_FILE="$LOG_DIR/altron.log"

echo "🔧 Удаление Альтрона автозапуска..."

# Unload the LaunchAgent
if launchctl list | grep -q "com.yaroslav.altron"; then
    launchctl unload "$PLIST_PATH" 2>/dev/null || true
    echo "⏹️ LaunchAgent выгружен"
else
    echo "⏹️ LaunchAgent не был загружен"
fi

# Remove the plist file
if [ -f "$PLIST_PATH" ]; then
    rm "$PLIST_PATH"
    echo "🗑️ Файл пласти removed: $PLIST_PATH"
else
    echo "ℹ️ Файл пласти не найден: $PLIST_PATH"
fi

# Optionally remove log file
if [ -f "$LOG_FILE" ]; then
    read -p "Удалить файл лога $LOG_FILE? (y/n) " choice
    if [ "$choice" = "y" ]; then
        rm "$LOG_FILE"
        echo "🗑️ Лог удален"
    else
        echo "ℹ️ Лог оставлен"
    fi
fi

echo "✅ Альтрон полностью удален из автозапуска."
