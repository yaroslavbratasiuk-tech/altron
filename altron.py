#!/usr/bin/env python3
"""Альтрон — голосовой помощник для macOS (версия 3.0)."""

import os
import sys
import time
import subprocess
import datetime
import json
import urllib.request
import urllib.error
import re
import warnings

# Suppress RuntimeWarning from faster_whisper / numpy
warnings.filterwarnings("ignore", category=RuntimeWarning)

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
WHISPER_INITIAL_PROMPT = "Альтрон, Ярослав, FreeLLMAPI, Джарвис, сэр"

# Conversation history (last 10 pairs of user-assistant messages)
CONVERSATION_HISTORY = []
MAX_HISTORY_PAIRS = 10


def load_claude_settings():
    """Читает настройки из Claude Code settings.json если переменные не заданы."""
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
        in_audio = False
        for line in output.splitlines():
            if "AVFoundation audio devices:" in line:
                in_audio = True
                continue
            if in_audio:
                m = re.search(r'\[(\d+)\]\s+(.*)', line)
                if m:
                    idx = m.group(1)
                    name = m.group(2)
                    if "MacBook Pro" in name or "BuiltIn" in name or "Встроенный" in name:
                        print(f"🎙️ Найден микрофон: [{idx}] {name}")
                        return idx
        return "1"
    except Exception:
        return "1"


# ── LLM Client (Anthropic API with retry & history) ────────────────────────

def call_anthropic_api(user_prompt):
    """Делает запрос к FreeLLMAPI с историей, таймаутом 60с и автоповтором."""
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        return "Извините, сэр, не настроены параметры подключения к FreeLLMAPI."

    url = f"{ANTHROPIC_BASE_URL.rstrip('/')}/v1/messages"
    headers = {
        "content-type": "application/json",
        "x-api-key": ANTHROPIC_AUTH_TOKEN,
        "anthropic-version": "2023-06-01"
    }

    # Build messages array including conversation history
    messages_payload = []
    for pair in CONVERSATION_HISTORY:
        messages_payload.append({"role": "user", "content": pair["user"]})
        messages_payload.append({"role": "assistant", "content": pair["assistant"]})

    messages_payload.append({"role": "user", "content": user_prompt})

    payload = {
        "model": "auto",
        "max_tokens": 250,
        "system": SYSTEM_PROMPT,
        "messages": messages_payload
    }

    # Retry up to 2 times (1 initial + 1 retry)
    for attempt in range(2):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                res_data = json.loads(response.read().decode("utf-8"))
                content_blocks = res_data.get("content", [])
                answer = ""
                for block in content_blocks:
                    if block.get("type") == "text":
                        answer += block.get("text", "")
                answer = answer.strip()

                # Check if response is a service refusal / safety warning
                if answer.startswith("Safety:") or "Categories:" in answer:
                    print(f"⚠️ Получен служебный отказ модели (попытка {attempt + 1}/2), повторяем...")
                    if attempt == 0:
                        time.sleep(1)
                        continue
                    else:
                        return "Извините, сэр, модель отклонила запрос из-за фильтров безопасности."

                if answer:
                    # Save to history
                    CONVERSATION_HISTORY.append({"user": user_prompt, "assistant": answer})
                    if len(CONVERSATION_HISTORY) > MAX_HISTORY_PAIRS:
                        CONVERSATION_HISTORY.pop(0)
                    return answer

        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            print(f"⚠️ Ошибка API ({e.code}) на попытке {attempt + 1}/2: {err_body}", file=sys.stderr)
            if attempt == 0:
                time.sleep(1.5)
                continue
            return f"Извините, сэр, ошибка связи с сервером ({e.code})."
        except Exception as e:
            print(f"⚠️ Ошибка запроса (таймаут/связь) на попытке {attempt + 1}/2: {e}", file=sys.stderr)
            if attempt == 0:
                time.sleep(1.5)
                continue
            return "Извините, сэр, сервер не ответил вовремя."

    return "Извините, сэр, не удалось получить ответ от мозга."


def test_connection():
    """Тестовый запрос при старте."""
    print("🔌 Проверка подключения к FreeLLMAPI...")
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        print("❌ Ошибка: не найдены ключи подключения.")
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
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                print("✅ Мозг подключён")
                return True
    except Exception as e:
        print(f"⚠️ Мозг не ответил при проверке: {e}")
    return False


# ── Text to Speech & Helpers ───────────────────────────────────────────────

def format_current_time():
    """Возвращает текущее время."""
    now = datetime.datetime.now()
    return f"Сейчас {now.strftime('%H:%M')}"


def speak_text(text, voice_name="Milena", rate=175):
    """Озвучивает текст через macOS say."""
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


def is_repetition(text):
    """Проверяет, состоит ли текст из повторов одного слова (например 'субтитры субтитры')."""
    words = text.split()
    if not words:
        return True
    # If all words are identical or nearly all words repeat the same single word
    unique_words = set(w.lower().strip(".,?!:;") for w in words)
    if len(unique_words) == 1 and len(words) >= 2:
        return True
    return False


# ── Audio Recording with Silence Detection ─────────────────────────────────

def record_audio(mic_index):
    """Записывает звук до паузы (silencedetect) с минимумом 2 секунды и максимумом 10 секунд."""
    audio_file = "/tmp/altron_input.wav"
    if os.path.exists(audio_file):
        try:
            os.remove(audio_file)
        except Exception:
            pass

    print("🎤 Слушаю... (говорите)")
    sys.stdout.flush()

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
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )

        while process.poll() is None:
            elapsed = time.time() - start_time
            if elapsed >= 10:
                process.terminate()
                break
            line = process.stderr.readline()
            # Stop on silence only if at least 2 seconds have passed
            if "silence_start" in line and elapsed >= 2.0:
                process.terminate()
                break
            time.sleep(0.05)

        process.wait()
    except Exception as e:
        print(f"❌ Ошибка записи: {e}", file=sys.stderr)

    file_size = 0
    if os.path.exists(audio_file):
        file_size = os.path.getsize(audio_file)

    duration = time.time() - start_time
    print(f"📊 Записано: размер файла {file_size} байт, длительность ~{duration:.1f} сек")

    if file_size < 1000 or duration < 2.0:
        return None
    return audio_file


# ── Main ───────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("🤖 Альтрон запущен (версия 3.0)")
    print("=" * 60)

    test_connection()

    mic_index = find_builtin_microphone_index()
    print(f"🎙️ Используем микрофон avfoundation index: {mic_index}")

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

            audio_path = record_audio(mic_index)
            if not audio_path:
                print("🤔 Запись слишком короткая или тишина, повторите...")
                continue

            print("🔄 Распознавание речи...")
            segments, _ = whisper_model.transcribe(
                audio_path,
                language=LANGUAGE,
                without_timestamps=True,
                vad_filter=True,
                initial_prompt=WHISPER_INITIAL_PROMPT
            )
            text = " ".join([seg.text for seg in segments]).strip()

            if not text or is_repetition(text):
                print("🤔 Обнаружен повтор или тишина, пропускаю...")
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

            # 4. LLM request with conversation history & timeouts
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
