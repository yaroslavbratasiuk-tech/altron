# Альтрон — голосовой помощник для macOS

## Описание

Голосовой помощник "Альтрон" для macOS с фоновым режимом и пробуждением по имени "Альтрон". Работает полностью локально: распознавание речи, VAD и озвучка — всё на вашем компьютере. Для LLM используется FreeLLMAPI (через переменные окружения).

## Ключевые возможности

- **Пробуждение по имени** "Альтрон" — срабатывает мгновенно благодаря потоковому VAD
- **Фоновый режим** — Альтрон постоянно слушает microphone, не блокируя систему
- **Эхо-подавление** — Альтрон не перебивает сам себя при озвучивании
- **Перебивание** — короткие фразы ("стоп", "хватит", "Альтрон") durante TTS прерывают Assistente
- **Погода** — настоящая погода через Open-Meteo с геокодингом
- **Команды** — `открой <сайт>`, время, спи/проснись/выключись
- **Терминал-режим** (Enter-based) — как запасной вариант

## Режимы работы

### 1. Фоновый режим (по умолчанию)

```bash
source /Users/yaroslavbratasiuk/projects/altron/.venv/bin/activate && python3 /Users/yaroslavbratasiuk/projects/altron/altron.py
```

Альтрон запускается в фоне: слушает microphone через ffmpeg + webrtcvad. Детектор речи отслеживает звук — когда человек говорит, фрагмент распознается локальным faster-whisper. 

**После пробуждения** ("Альтрон, ..."):
- Альтрон произносит "Слушаю, сэр" и слушает команду до паузы тишины (минимум 0.6 с, максимум 8 с)
- Если имя и команда в одной фразе ("Альтрон, который час") — выполняется сразу
- Эхо от предыдущей озвучки игнорируется (porог перекрытия слов 40%)
- Короткие фразы during TTS могут прерывать текущую озвучку

**Команды:**
- `Альтрон, который час` — говорит время
- `Альтрон, открой <сайт/приложение>` — открывает через `open`
- `Альтрон, спи` — перестает реагировать на имя (режим сна)
- `Альтрон, проснусь` — возвращается к слушанию имени
- `Альтрон, выключись` — завершает работу completely

### 2. Терминал-режим (запасной)

```bash
source /Users/yaroslavbratasiuk/projects/altron/.venv/bin/activate && python3 /Users/yaroslavbratasiuk/projects/altron/altron.py --terminal
```

Работает как Enter-based режим: нажимаете Enter, записываете фразу, получаете ответ.

## Установка

### 1. Клонируйте репозиторий

```bash
git clone <repository-url>
cd altron
```

### 2. Создайте виртуальное окружение и установите зависимости

```bash
python3 -m venv /Users/yaroslavbratasiuk/projects/altron/.venv
source /Users/yaroslavbratasiuk/projects/altron/.venv/bin/activate
pip install faster-whisper webrtcvad
brew install ffmpeg  # нужен для录音 с macOS
```

### 3. Настройте ключи FreeLLMAPI

Создайте файл `~/.claude/settings.json` с siguiente структурой:

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "your-base-url",
    "ANTHROPIC_AUTH_TOKEN": "your-auth-token"
  }
}
```

**Важно:** Ключи никуда не записываются в файлы проекта — они читаются только из `~/.claude/settings.json` через переменные окружения.

### 4. Установите автозапуск

```bash
bash /Users/yaroslavbratasiuk/projects/altron/install.sh
```

Это установит plist-файл в `~/Library/LaunchAgents/com.yaroslav.altron.plist` и загрузит его. Альтрон начнёт слушать microphone при каждом входе в систему и будет перезапускаться при падении.

**Удаление автозапуска:**
```bash
bash /Users/yaroslavbratasiuk/projects/altron/uninstall.sh
```

## Запуск

### Фоновый режим (по умолчанию):

```bash
source /Users/yaroslavbratasiuk/projects/altron/.venv/bin/activate && python3 /Users/yaroslavbratasiuk/projects/altron/altron.py
```

### Терминал-режим (Enter-based):

```bash
source /Users/yaroslavbratasiuk/projects/altron/.venv/bin/activate && python3 /Users/yaroslavbratasiuk/projects/altron/altron.py --terminal
```

## Управление

| Команда | Действие |
|---------|----------|
| `Альтрон, который час` | Сказать время |
| `Альтрон, открой YouTube` | Открыть сайт |
| `Альтрон, открой Gmail` | Открыть приложение/сайт |
| `Альтрон, спи` | Поставить на паузу (прекратить реагировать на имя) |
| `Альтрон, проснусь` | Возвращается в режим слушания имени |
| `Альтрон, выключись` | Полная остановка процесса |
| `altron` | Запуск в Терминале (Enter-режим) |
| `altron --terminal` | Явно запуск Терминального режима |

## Логи

Все события пишутся в `~/Library/Logs/altron.log`:
- Проснулся / заснул
- Команда распознана
- Ответ дан
- Ошибки подключения
- Тайминги реакции

## Структура проекта

```
altron/
├── altron.py        # Основной скрипт (фоновый режим + Enter-режим)
├── .venv/           # Виртуальное окружение
├── .gitignore       # Игнорирует .venv/, __pycache__/, *.wav, логи
├── CLAUDE.md        # Описание проекта для Claude Code
├── README.md        # Эта инструкция
├── install.sh       # Установка автозапуска
├── uninstall.sh     # Удаление автозапуска
├── MEMORY.md        # История памяти
└── .git/            # Git репозиторий
```

## Как проверить пробуждение по имени:

1. Запустите Альтрон:
   ```bash
   source /Users/yaroslavbratasiuk/projects/altron/.venv/bin/activate && python3 /Users/yaroslavbratasiuk/projects/altron/altron.py
   ```
2. Скажите в микрофон MacBook Pro: **`Альтрон, который час`**
3. Альтрон должен ответить голосом **`Слушаю, сэр`** и сказать время. Тайм-аут от начала фразы до реакции: **менее 2 секунд**.

## Как остановить Альтрона полностью:

1. Голосом: **`Альтрон, выключись`**
2. Из Терминала:
   ```bash
   launchctl unload ~/Library/LaunchAgents/com.yaroslav.altron.plist
   ```
   Или используя скрипт удаления:
   ```bash
   bash /Users/yaroslavbratasiuk/projects/altron/uninstall.sh
   ```

<div style="text-align: right">
Co-Authored-By: Claude Code <noreply@anthropic.com>
🤖 Generated with <a href="https://claude.com/claude-code">Claude Code</a>
</div>