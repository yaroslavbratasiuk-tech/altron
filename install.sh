#!/bin/bash
# Install script for Альтрон auto-start
set -e

PROJECT_DIR="/Users/yaroslavbratasiuk/projects/altron"
VENV_DIR="$PROJECT_DIR/.venv"
SCRIPT="$PROJECT_DIR/altron.py"
PLIST_NAME="com.yaroslav.altron.plist"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_NAME"
LAUNCHAGENT_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs"
LOG_FILE="$LOG_DIR/altron.log"

echo "🔧 Установка Альтрона для автозапуска..."

# Create log directory
mkdir -p "$LOG_DIR"

# Create the LaunchAgent plist
cat > "$PLIST_PATH" << PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.yaroslav.altron</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>$SCRIPT</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG_FILE</string>
    <key>StandardErrorPath</key>
    <string>$LOG_FILE</string>
</dict>
</plist>
PLISTEOF

chmod 644 "$PLIST_PATH"

# Load the LaunchAgent
launchctl load "$PLIST_PATH"

echo "✅ Альтрон установлен как LaunchAgent: $PLIST_NAME"
echo "📋 Логи будут писаться в: $LOG_FILE"
echo "▶️ Автозапуск активирован. Альтрон начнёт слушать при следующем входе в систему."
