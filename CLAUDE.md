# Альтрон — голосовой помощник

## Описание

Голосовой помощник "Альтрон" для macOS с фоновым режимом и пробуждением по имени "Альтрон".

## Режимы запуска

### Фоновый режим (по умолчании)
```bash
python3 /Users/yaroslavbratasiuk/projects/altron/altron.py
```
Запускает фоновый режим: Альтрон слушает microphone и ждет имя "Альтрон".

### Терминал-режим (Enter-based)
```bash
python3 /Users/yaroslavbratasiuk/projects/altron/altron.py --terminal
```
Запускает режим Терминала: нажимаете Enter, записываете фразу.

## Установка автозапуска

```bash
bash /Users/yaroslavbratasiuk/projects/altron/install.sh
```

## Команды

- `Альтрон, который час` — время
- `Альтрон, открой <сайт>` — открыть
- `Альтрон, спи` — пауза
- `Альтрон, проснусь` — проснуться
- `Альтрон, выключись` — выключить

## Структура

- `altron.py` — основной скрипт
- `install.sh` — установить автозапуск
- `uninstall.sh` — удалить автозапуск
- `~/.claude/settings.json` — ключи FreeLLMAPI
