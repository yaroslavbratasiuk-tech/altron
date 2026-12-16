#!/usr/bin/env python3
"""Альтрон — голосовой помощник для macOS."""

import os
import sys
import time
import subprocess
import datetime
import json
import urllib.request
import urllib.error
import re

from faster_whisper import WhisperModel


# ── Configuration & Settings ───────────────────────────────────────────────

MODEL_SIZE = "small"
LANGUAGE = "ru"
SYSTEM_PROMPT = (
    "Ты Альтрон, голосовой помощник Ярослава в стиле Джарвиса. "
    "Отвечай коротко, по-русски, с лёгкой иронией, обращайся 'сэр' иногда. "
    "Ответ будут озвучивать, поэтому без списков, разметки и длинных абзацев — "
    "максимум 2-3 предложения."
)

# Load settings from Claude Code settings.json if env vars are missing
def load_claude_settings():
    base_url = os.environ.get("ANTHROPIC_BASE_URL")
    auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN")

    if not base_url or not auth_token:
        settings_path = os.path.expanduser("~/.claude/settings.json")
        try:
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    env = data.get("env", {})
                    if not base_url:
                        base_url = env.get("ANTHROPIC_BASE_URL")
                    if not auth_token:
                        auth_token = env.get("ANTHROPIC_AUTH_TOKEN")
        except Exception as e:
            print(f"⚠️ Ошибка чтения ~/.claude/settings.json: {e}", file=sys.stderr)

    return base_url, auth_token

ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN = load_claude_settings()


# ── Audio Device Detection ─────────────────────────────────────────────────

def find_builtin_microphone_index():
    """Находит индекс встроенного микрофона MacBook Pro в avfoundation."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, text=True
        )
        output = result.stderr

        # Parse audio devices section
        in_audio = False
        for line in output.splitlines():
            if "AVFoundation audio devices:" in line:
                in_audio = True
                continue
            if in_audio:
                # Match line like: [1] Микрофон MacBook Pro  [uid:BuiltInMicrophoneDevice]
                m = re.search(r'\[(\d+)\]\s+(.*)', line)
                if m:
                    idx = m.group(1)
                    name = m.group(2)
                    # Look for builtin microphone or fallback to any suitable mic
                    if "MacBook Pro" in name or "BuiltIn" in name or "Встроенный" in name:
                        print(f"🎙️ Найден микрофон: [{idx}] {name}")
                        return idx
        # Fallback to index 1 or 0 if not found explicitly
        return "1"
    except Exception as e:
        print(f"⚠️ Ошибка поиска микрофона: {e}. Используем индекс 1.", file=sys.stderr)
        return "1"


# ── LLM Client (Anthropic API via urllib) ──────────────────────────────────

def call_anthropic_api(prompt):
    """Делает запрос к FreeLLMAPI в формате Anthropic API."""
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        return "Извините, сэр, не настроены параметры подключения к FreeLLMAPI."

    url = f"{ANTHROPIC_BASE_URL.rstrip('/')}/v1/messages"

    headers = {
        "content-type": "application/json",
        "x-api-key": ANTHROPIC_AUTH_TOKEN,
        "anthropic-version": "2023-06-01"
    }

    payload = {
        "model": "auto",
        "max_tokens": 200,
        "system": SYSTEM_PROMPT,
        "messages": [
            {"role": "user", "content": prompt}
        ]
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            # Extract content from Anthropic messages response
            content_blocks = res_data.get("content", [])
            for block in content_blocks:
                if block.get("type") == "text":
                    return block.get("text", "").strip()
            return "Извините, сэр, пустой ответ от нейросети."
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        print(f"❌ Ошибка API ({e.code}): {err_body}", file=sys.stderr)
        return f"Извините, сэр, ошибка связи с сервером ({e.code})."
    except Exception as e:
        print(f"❌ Ошибка запроса к FreeLLMAPI: {e}", file=sys.stderr)
        return "Извините, сэр, не удалось связаться с мозгом."


def test_connection():
    """Делает тестовый запрос при старте."""
    print("🔌 Проверка подключения к FreeLLMAPI...")
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        print("❌ Ошибка: не найдены ANTHROPIC_BASE_URL или ANTHROPIC_AUTH_TOKEN.")
        return False

    url = f"{ANTHROPIC_BASE_URL.rstrip('/')}/v1/messages"
    headers = {
        "content-type": "application/json",
        "x-api-key": ANTHROPIC_AUTH_TOKEN,
        "anthropic-version": "2023-06-01"
    }
    payload = {
        "model": "auto",
        "max_tokens": 10,
        "messages": [{"role": "user", "content": "ping"}]
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                print("✅ Мозг подключён")
                return True
    except Exception as e:
        print(f"⚠️ Мозг не ответил при проверке: {e}")
        print("💡 Убедитесь, что FreeLLMAPI запущен.")
    return False


# ── Text to Speech & Helpers ───────────────────────────────────────────────

def format_current_time():
    """Возвращает текущее время в человеческом формате."""
    now = datetime.datetime.now()
    return f"Сейчас {now.strftime('%H:%M')}"


def speak_text(text, voice_name="Milena", rate=175):
    """Озвучивает текст через macOS say (скорость 175, голос Milena) и выводит в терминал."""
    print(text)
    try:
        subprocess.run(
            ["say", "-v", voice_name, "-r", str(rate), text],
            capture_output=True, timeout=15
        )
    except Exception:
        try:
            subprocess.run(["say", "-r", str(rate), text], capture_output=True, timeout=15)
        except Exception:
            pass


# ── Audio Recording with Silence Detection ─────────────────────────────────

def record_audio(mic_index):
    """Записывает звук с микрофона до паузы в речи (silencedetect) от 1 до 10 секунд."""
    audio_file = "/tmp/altron_input.wav"
    if os.path.exists(audio_file):
        try:
            os.remove(audio_file)
        except Exception:
            pass

    print("🎤 Слушаю... (говорите, запись остановится по паузе)")
    sys.stdout.flush()

    # Using ffmpeg with silencedetect filter:
    # noise level -30dB, duration 0.8s silence to stop, max duration 10s
    cmd = [
        "ffmpeg",
        "-f", "avfoundation",
        "-i", f":{mic_index}",
        "-t", "10",
        "-ac", "1",
        "-ar", "16000",
        "-af", "silencedetect=noise=-30dB:d=0.8",
        "-y",
        audio_file
    ]

    start_time = time.time()
    try:
        # Run ffmpeg and capture stderr to parse silence detection if needed
        # Or just let it run up to 10s. Since ffmpeg with silencedetect doesn't auto-stop
        # unless we pipe or use timeout, let's run with a timeout or let user press Enter again to stop,
        # OR use a subprocess Popen and kill when silence is detected in stderr.

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )

        # Monitor stderr for silence_start
        audio_stopped = False
        while process.poll() is None:
            # check timeout (max 10s) or min 1s
            elapsed = time.time() - start_time
            if elapsed >= 10:
                process.terminate()
                break
            # non-blocking read of stderr line
            line = process.stderr.readline()
            if "silence_start" in line and elapsed > 1.2:
                # Silence detected after at least 1.2 seconds of speech
                process.terminate()
                break
            time.sleep(0.05)

        process.wait()
    except Exception as e:
        print(f"❌ Ошибка записи: {e}", file=sys.stderr)

    # Check file size and duration
    file_size = 0
    if os.path.exists(audio_file):
        file_size = os.path.getsize(audio_file)

    duration = time.time() - start_time
    print(f"📊 Записано: размер файла {file_size} байт, длительность ~{duration:.1f} сек")

    if file_size < 1000:
        return None
    return audio_file


# ── Main ───────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("🤖 Альтрон запущен (версия 2.0)")
    print("=" * 60)

    # Test connection
    test_connection()

    # Find builtin microphone index
    mic_index = find_builtin_microphone_index()
    print(f"🎙️ Используем микрофон avfoundation index: {mic_index}")

    # Load Whisper model once at startup
    print(f"📥 Загрузка локальной модели Whisper ({MODEL_SIZE})...")
    sys.stdout.flush()
    try:
        whisper_model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
        print("✅ Модель Whisper загружена")
    except Exception as e:
        print(f"❌ Ошибка загрузки Whisper: {e}", file=sys.stderr)
        sys.exit(1)

    print("\nГотов к работе. Нажмите Enter, чтобы начать запись...")
    sys.stdout.flush()

    running = True
    while running:
        try:
            import select
            print("\nНажмите Enter для записи...", end="", flush=True)
            select.select([sys.stdin], [], [], 3600)
            sys.stdin.readline()

            # Record audio
            audio_path = record_audio(mic_index)
            if not audio_path:
                print("🤔 Звук не записан или слишком короткий, повторите...")
                continue

            # Transcribe
            print("🔄 Распознавание речи...")
            segments, _ = whisper_model.transcribe(
                audio_path,
                language=LANGUAGE,
                without_timestamps=True
            )
            text = " ".join([seg.text for seg in segments]).strip()

            if not text:
                print("🤔 Речь не распознана, слушаю снова...")
                continue

            print(f"📝 Вы сказали: '{text}'")
            text_lower = text.lower().strip()

            # 1. Exit commands
            if any(w in text_lower for w in ["стоп", "выход", "пока", "хватит"]):
                speak_text("До свидания, сэр!")
                running = False
                break

            # 2. Time command
            if "который час" in text_lower or "время" in text_lower:
                time_response = format_current_time()
                speak_text(time_response)
                continue

            # 3. Open command
            if text_lower.startswith("открой"):
                target = text_lower[6:].strip().strip(".,;:")
                if target:
                    print(f"🔍 Открываю: {target}")
                    try:
                        subprocess.run(["open", target], capture_output=True, timeout=5)
                        speak_text(f"Открываю {target}, сэр.")
                    except Exception:
                        speak_text(f"Не удалось открыть {target}, сэр.")
                else:
                    speak_text("Что именно открыть, сэр?")
                continue

            # 4. LLM request
            print("💭 Альтрон думает...")
            answer = call_anthropic_api(text)

            # Limit response to 2-3 sentences max, no markdown/lists
            sentences = [s.strip() for s in answer.replace("?", ".").replace("!", ".").split(".") if s.strip()]
            answer = ". ".join(sentences[:3])
            if answer and not answer.endswith("."):
                answer += "."

            speak_text(answer)

        except KeyboardInterrupt:
            print("\n👋 Выход по прерыванию")
            running = False
        except Exception as e:
            print(f"❌ Ошибка в цикле: {e}", file=sys.stderr)
            time.sleep(1)

    print("Альтрон выключен.")


if __name__ == "__main__":
    main()
