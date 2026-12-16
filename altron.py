#!/usr/bin/env python3
"""Альтрон — голосовой помощник для macOS."""

import os
import sys
import time
import subprocess
import datetime
import signal
import json
import signal

from faster_whisper import WhisperModel
from openai import OpenAI


# ── Configuration ──────────────────────────────────────────────────────────

MODEL_SIZE = "small"
LANGUAGE = "ru"
SYSTEM_PROMPT = (
    "Ты Альтрон, голосовой помощник Ярослава в стиле Джарвиса. "
    "Отвечай коротко, по-русски, с лёгкой иронией, обращайся 'сэр' иногда. "
    "Ответ будут озвучивать, поэтому без списков, разметки и длинных абзацев — "
    "максимум 2-3 предложения."
)

# Try to get Anthropic API settings from environment
ANTHROPIC_BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "")
ANTHROPIC_AUTH_TOKEN = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")

client = None
if ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN:
    client = OpenAI(base_url=ANTHROPIC_BASE_URL, api_key=ANTHROPIC_AUTH_TOKEN)
else:
    print("⚠️  ANTHROPIC_BASE_URL и ANTHROPIC_AUTH_TOKEN не установлены", file=sys.stderr)
    print("   Установите переменные окружения для работы FreeLLMAPI", file=sys.stderr)


# ── Helper functions ───────────────────────────────────────────────────────

def format_time():
    """Возвращает formatted текущее время."""
    return datetime.datetime.now().strftime("который %H:%M")


def speak_text(text, voice_name="Aleksandr"):
    """Озвучивает текст через macOS say и выводит в терминал."""
    # Print to terminal
    print(text)
    # Speak using macOS say command
    # Use a Russian voice if available, otherwise default
    try:
        # Try to find Russian voice
        result = subprocess.run(
            ["say", "-v", voice_name, text],
            capture_output=True, timeout=10
        )
        if result.returncode != 0:
            # Fallback to default voice
            subprocess.run(["say", text], capture_output=True, timeout=10)
    except Exception:
        try:
            subprocess.run(["say", text], capture_output=False, timeout=10)
        except Exception:
            pass


def listen_and_recognize():
    """Records audio from microphone and recognizes speech using faster-whisper."""
    print("🎤 Слушаю... (говорьте фразу)")
    sys.stdout.flush()

    # Record audio using ffmpeg with avfoundation
    # Record for up to 5 seconds of silence detection, or until user stops
    record_cmd = [
        "ffmpeg",
        "-f", "avfoundation",
        "-i", ":0",  # default audio input
        "-t", "5",   # max 5 seconds
        "-ac", "1",  # mono
        "-ar", "16000",  # 16kHz
        "-y",
        "/tmp/altron_input.wav"
    ]

    try:
        subprocess.run(record_cmd, capture_output=True, timeout=10)
    except subprocess.TimeoutExpired:
        pass
    except Exception as e:
        print(f"❌ Ошибка записи: {e}", file=sys.stderr)
        return None

    # Check if file was created and has content
    try:
        file_size = os.path.getsize("/tmp/altron_input.wav")
        if file_size < 1000:
            print("🔇 Тишина не распознана (too small)", file=sys.stderr)
            return None
    except Exception:
        return None

    # Transcribe with faster-whisper
    try:
        model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
        segments, info = model.transcribe(
            "/tmp/altron_input.wav",
            language=LANGUAGE,
            without_timestamps=True
        )

        text = ""
        for segment in segments:
            text += segment.text + " "

        text = text.strip()
        return text if text else None

    except Exception as e:
        print(f"❌ Ошибка распознавания: {e}", file=sys.stderr)
        return None


# ── Command handlers ───────────────────────────────────────────────────────

def handle_open_command(text):
    """Обрабатывает команду 'открой <приложение/сайт>'."""
    text_lower = text.lower()
    # Remove "открой" prefix
    for prefix in ["открой", "откройте"]:
        if text_lower.startswith(prefix):
            target = text_lower[len(prefix):].strip()
            target = target.strip(".,;:")
            if target:
                print(f"🔍 Открываю: {target}")
                try:
                    subprocess.run(["open", target], capture_output=True, timeout=5)
                except Exception:
                    pass
                return True
    return False


def handle_time_command():
    """Обрабатывает команду 'который час'."""
    time_str = format_time()
    speak_text(time_str)
    return True


def handle_stop_command():
    """Обрабатывает команды 'стоп' или 'выход'."""
    speak_text("До свидания, сэр!")
    return False  # Signal to exit


# ── Main loop ──────────────────────────────────────────────────────────────

def main():
    """Основной цикл голосового помощника."""
    print("=" * 60)
    print("🤖 Альтрон запущен")
    print("Нажмите Enter, чтобы начать запись...")
    print("Для выхода скажите 'стоп' или 'выход'")
    print("=" * 60)
    sys.stdout.flush()

    running = True

    while running:
        try:
            # Wait for Enter key press
            # Use select to wait for stdin input without blocking forever
            import select
            print("\nНажмите Enter для записи...", end="", flush=True)
            # Wait for Enter
            select.select([sys.stdin], [], [], 5)
            line = sys.stdin.readline()

            # Record and recognize
            text = listen_and_recognize()

            if not text:
                # No speech recognized or error
                print("🤔 Ничего не распознано, слушаю снова...")
                continue

            print(f"📝 Вы сказали: '{text}'")
            text_lower = text.lower().strip()

            # Check for exit commands first
            if text_lower in ["стоп", "выход", "пока"]:
                running = handle_stop_command()
                continue

            # Check for time command
            if "который час" in text_lower or "час" in text_lower:
                handle_time_command()
                continue

            # Check for open command
            if text_lower.startswith("открой"):
                handle_open_command(text_lower)
                continue

            # Otherwise, send to LLM
            print("💭 Альтрон думает...")
            if client:
                try:
                    response = client.chat.completions.create(
                        model="auto",
                        messages=[
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": text_lower}
                        ],
                        max_tokens=200,
                        temperature=0.7,
                    )
                    answer = response.choices[0].message.content.strip()
                except Exception as e:
                    print(f"❌ Ошибка API: {e}", file=sys.stderr)
                    answer = "Извините, сэр, произошла ошибка при общении."
            else:
                answer = "Извините, сэр, настройки API не найдены."

            # Limit response to 2-3 sentences
            # Simple heuristic: split by period and take first 2-3 meaningful sentences
            sentences = [s.strip() for s in answer.replace("?", ".").replace("!", "").split(".") if s.strip()]
            answer = ". ".join(sentences[:3])
            if not answer.endswith("."):
                answer += "."

            # Speak and print
            speak_text(answer)

        except KeyboardInterrupt:
            print("\n👋 Выход по прерыванию")
            running = False
        except Exception as e:
            print(f"❌ Неожиданная ошибка: {e}", file=sys.stderr)
            import traceback
            traceback.print_exc(file=sys.stderr)
            time.sleep(1)

    print("Альтрон выключен.")


if __name__ == "__main__":
    main()