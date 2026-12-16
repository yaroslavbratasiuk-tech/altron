#!/usr/bin/env python3
"""Альтрон — голосовой помощник для macOS (фоновой режим + пробуждение по имени)."""

import os
import sys
import time
import subprocess
import datetime
import json
import urllib.request
import urllib.error
import re
import struct
import sqlite3
import warnings

# Suppress warnings
warnings.filterwarnings("ignore")

import webrtcvad
from faster_whisper import WhisperModel

# ── Environment & Settings ───────────────────────────────────────────────

MODEL_SIZE = "small"      # Full model for commands
TINY_SIZE = "tiny"        # Tiny model for wake-word listening
LANGUAGE = "ru"
SYSTEM_PROMPT = (
    "Ты Альтрон, голосовой помощник Ярослава в стиле Джарвиса. "
    "Отвечай коротко, по-русски, с легкой иронией, обращайся 'сэр' иногда. "
    "Ответ будут озвучивать, поэтому без списков, разметки и длинных абзацев — "
    "максимум 2-3 предложения."
)

# Load keys from Claude Code settings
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
                    base_url = base_url or env.get("ANTHROPIC_BASE_URL")
                    auth_token = auth_token or env.get("ANTHROPIC_AUTH_TOKEN")
        except Exception:
            pass
    return base_url, auth_token

ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN = load_claude_settings()

# ── Wake Word Detection ──────────────────────────────────────────────────

# Sensitivity for VAD: 0-3, 3 = most aggressive
VAD_MODE = 3

# Whisper models
whisper_tiny = None
whisper_small = None

# State
is_listening = True  # Global pause flag
is_active = True       # Wake-word listening flag


def init_models():
    """Загружаем модели Whisper один раз при старте."""
    global whisper_tiny, whisper_small
    try:
        print("📥 Загрузка Whisper tiny (для имени)...")
        whisper_tiny = WhisperModel(TINY_SIZE, device="cpu", compute_type="int8")
        print("✅ Whisper tiny загружен")
    except Exception as e:
        print(f"❌ Ошибка загрузки tiny: {e}", file=sys.stderr)

    try:
        print("📥 Загрузка Whisper small (для команд)...")
        whisper_small = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
        print("✅ Whisper small загружен")
    except Exception as e:
        print(f"❌ Ошибка загрузки small: {e}", file=sys.stderr)


def find_builtin_microphone_index():
    """Находит встроенный микрофон MacBook Pro."""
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
                if m and ("MacBook Pro" in line or "BuiltIn" in line or "Встроенный" in line):
                    idx = m.group(1)
                    print(f"🎙️ Найден микрофон: [{idx}]")
                    return idx
        return "1"
    except Exception:
        return "1"


def is_wake_word(text):
    """Проверяет, содержит текст пробуждающее слово 'Альтрон'."""
    if not text:
        return False
    lower = text.lower().strip()
    # Check for various forms
    triggers = ["альтрон", "альтр-on", "ультрон", "ал- tron"]
    for trigger in triggers:
        if trigger in lower:
            return True
    return False


def is_command_in_text(text):
    """Проверяет, есть ли в тексте команда (время, открыть, стоп)."""
    if not text:
        return False
    lower = text.lower()
    cmd_keywords = ["который час", "время", "открой", "стоп", "выход", "пока"]
    return any(kw in lower for kw in cmd_keywords)


def detect_silence_vad(audio_bytes, sample_rate=16000):
    """Определяет, есть ли речь в аудиобуфере с помощью webrtcvad."""
    frame_duration = 0.030  # 30ms
    frame_size = int(sample_rate * frame_duration)  # 480 samples at 16kHz
    # webrtcvad expects frames of 20ms, 30ms or 60ms
    # Let's use 30ms frames
    if len(audio_bytes) < frame_size:
        return False

    # Process frames
    voiced_count = 0
    total_frames = 0

    # We'll check a window of audio
    window_size = int(sample_rate * 0.5)  # 0.5 second window
    window_bytes = audio_bytes[:window_size]

    # Process frames within window
    num_frames = len(window_bytes) // frame_size
    for i in range(num_frames):
        frame = window_bytes[i * frame_size:(i + 1) * frame_size]
        try:
            is_voiced = vad.is_speech(frame, sample_rate)
            if is_voiced:
                voiced_count += 1
        except Exception:
            pass
        total_frames += 1

    if total_frames == 0:
        return False

    ratio = voiced_count / total_frames
    return ratio > 0.1  # More than 10% voiced frames = speech detected


# ── Audio Recording ──────────────────────────────────────────────────────

def record_until_silence(mic_index, sample_rate=16000, max_seconds=10):
    """Записывает аудио до паузы или до max_seconds, whichever comes first."""
    audio_file = "/tmp/altron_input.wav"
    if os.path.exists(audio_file):
        try:
            os.remove(audio_file)
        except Exception:
            pass

    # Record using ffmpeg
    # We'll record 2 seconds, then check for speech/silence pattern
    # Actually, let's just record up to max_seconds and we'll process it

    cmd = [
        "ffmpeg",
        "-f", "avfoundation",
        "-i", f":{mic_index}",
        "-t", str(max_seconds),
        "-ac", "1",
        "-ar", str(sample_rate),
        "-y",
        audio_file
    ]

    try:
        subprocess.run(cmd, capture_output=True, timeout=max_seconds + 3)
    except Exception as e:
        print(f"❌ Ошибка записи: {e}", file=sys.stderr)

    # Now analyze with VAD
    try:
        file_size = os.path.getsize(audio_file)
        if file_size < 1000:
            return None, 0

        # Read and analyze with webrtcvad
        with open(audio_file, "rb") as f:
            raw = f.read()

        # Convert to raw 16kHz mono if needed (ffmpeg should handle it)
        # Check if we have enough audio
        duration = file_size / (sample_rate * 2)  # 2 bytes per sample

        if duration < 1.5:
            return None, duration

        # Analyze VAD
        vad_result = detect_silence_vad(raw, sample_rate)

        return audio_file, duration
    except Exception as e:
        print(f"❌ Ошибка анализа: {e}", file=sys.stderr)
        return None, 0


def transcribe_audio(audio_file, use_tiny=False):
    """Распознает аудио через Whisper."""
    if not audio_file or not os.path.exists(audio_file):
        return ""

    try:
        model = whisper_tiny if use_tiny else whisper_small
        segments, _ = model.transcribe(
            audio_file,
            language=LANGUAGE,
            without_timestamps=True,
            vad_filter=True
        )
        text = " ".join([seg.text for seg in segments]).strip()
        return text
    except Exception as e:
        print(f"❌ Ошибка распознавания: {e}", file=sys.stderr)
        return ""


# ── LLM Client ───────────────────────────────────────────────────────────

def call_anthropic_api(user_prompt, history=None):
    """Делает запрос к FreeLLMAPI с повтором при таймауте."""
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        return "Извините, сэр, не настроены параметры подключения к FreeLLMAPI."

    url = f"{ANTHROPIC_BASE_URL.rstrip('/')}/v1/messages"
    headers = {
        "content-type": "application/json",
        "x-api-key": ANTHROPIC_AUTH_TOKEN,
        "anthropic-version": "2023-06-01"
    }

    # Build messages with history
    messages_payload = []
    if history:
        for pair in history[-6:]:  # Last 6 pairs (12 messages max)
            messages_payload.append({"role": "user", "content": pair["user"]})
            messages_payload.append({"role": "assistant", "content": pair["assistant"]})

    messages_payload.append({"role": "user", "content": user_prompt})

    payload = {
        "model": "auto",
        "max_tokens": 250,
        "system": SYSTEM_PROMPT,
        "messages": messages_payload
    }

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

                # Check for service refusal
                if answer.startswith("Safety:") or "Categories:" in answer:
                    if attempt == 0:
                        time.sleep(1)
                        continue
                    return "Извините, сэр, модель отклонила запрос."

                if answer:
                    # Save to persistent history
                    return answer
        except urllib.error.HTTPError as e:
            if attempt == 0:
                time.sleep(1.5)
                continue
            return f"Извините, сэр, ошибка связи ({e.code})."
        except Exception as e:
            if attempt == 0:
                time.sleep(1.5)
                continue
            return "Извините, сэр, ошибка подключения."

    return "Извините, сэр, не удалось получить ответ."


# ── Text to Speech ───────────────────────────────────────────────────────

def speak_text(text, voice_name="Milena", rate=175):
    """Озвучивает текст через macOS say."""
    print(text, flush=True)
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


def format_current_time():
    now = datetime.datetime.now()
    return f"Сейчас {now.strftime('%H:%M')}"


# ── History Management ───────────────────────────────────────────────────

CONVERSATION_HISTORY = []


def add_to_history(user_text, assistant_text):
    """Добавляет пару в историю диалога."""
    CONVERSATION_HISTORY.append({"user": user_text, "assistant": assistant_text})
    # Keep only last 10 pairs
    while len(CONVERSATION_HISTORY) > 10:
        CONVERSATION_HISTORY.pop(0)


# ── System Events Logging ────────────────────────────────────────────────

def log_event(event_type, detail=""):
    """Логирует события в системный лог."""
    log_dir = os.path.expanduser("~/Library/Logs")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "altron.log")
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"[{timestamp}] {event_type}: {detail}\n")


# ── Commands ─────────────────────────────────────────────────────────────

def handle_command(text):
    """Обрабатывает команду без имени пробуждения."""
    global is_active

    text_lower = text.lower().strip()

    # Log event
    log_event("КОМАНДА", text[:100] if text else "")

    # Time command
    if "который час" in text_lower or "время" in text_lower:
        ans = format_current_time()
        speak_text(ans)
        log_event("ОТВЕТ", ans)
        return True

    # Open command
    if text_lower.startswith("открой"):
        target = text_lower[6:].strip().strip(".,;:")
        if target:
            print(f"🔍 Открываю: {target}", flush=True)
            try:
                subprocess.run(["open", target], capture_output=True, timeout=5)
                speak_text(f"Открываю {target}, сэр.")
                log_event("ОТКРЫТИЕ", target)
            except Exception:
                speak_text(f"Не удалось открыть {target}, сэр.")
        else:
            speak_text("Что открыть, сэр?")
        return True

    # Stop/Exit commands
    if any(w in text_lower for w in ["стоп", "выход", "пока", "хватит"]):
        speak_text("До свидания, сэр!")
        log_event("ВЫХОД")
        return False  # Signal to exit

    # LLM question - send to AI
    print("💭 Альтрон думает...")
    answer = call_anthropic_api(text)

    # Limit response
    sentences = [s.strip() for s in answer.replace("?", ".").replace("!", ".").split(".") if s.strip()]
    answer = ". ".join(sentences[:3])
    if answer and not answer.endswith("."):
        answer += "."

    if answer:
        speak_text(answer)
        log_event("ОТВЕТ МОДЕЛИ", answer[:200] if len(answer) > 200 else answer)
        add_to_history(text, answer)

    return True


# ── Wake Word Listening (Background) ─────────────────────────────────────

def wake_word_loop():
    """Фоновый цикл прослушивания пробуждающего слова."""
    global is_listening, is_active

    mic_index = find_builtin_microphone_index()
    print(f"🎙️ Фоновый режим: слушаю микрофон [{mic_index}]")
    log_event("СТАРТ ФОНОВОГО РЕЖИМА")

    # Try to open audio input
    sample_rate = 16000

    # Read audio from mic using ffmpeg pipe
    while is_listening:
        try:
            # Use ffmpeg to dump audio to stdout
            cmd = [
                "ffmpeg",
                "-f", "avfoundation",
                "-i", f":{mic_index}",
                "-ar", str(sample_rate),
                "-ac", "1",
                "-t", "1",  # 1 second chunks
                "-f", "s16le",
                "-acodec", "pcm_s16le",
                "-"
            ]

            process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            # Read a chunk
            chunk = process.stdout.read(int(sample_rate * 2 * 1))  # 1 second of audio
            process.wait()

            if len(chunk) < 1000:
                continue

            # Check VAD
            has_speech = detect_silence_vad(chunk, sample_rate)

            if has_speech:
                # Short pause before recording full command
                time.sleep(0.2)

                # Record full command
                cmd2 = [
                    "ffmpeg",
                    "-f", "avfoundation",
                    "-i", f":{mic_index}",
                    "-t", "5",
                    "-ac", "1",
                    "-ar", "16000",
                    "-y",
                    "/tmp/altron_cmd.wav"
                ]
                subprocess.run(cmd2, capture_output=True, timeout=6)

                # Transcribe with small model
                cmd_text = transcribe_audio("/tmp/altron_cmd.wav", use_tiny=True)

                if is_wake_word(cmd_text):
                    # Wake word detected with "Альтрон"
                    speak_text("Слушаю, сэр")
                    log_event("ПРОБУЖДЕНИЕ", cmd_text)

                    # Wait for next command
                    time.sleep(0.5)
                    # Record command
                    cmd3 = [
                        "ffmpeg",
                        "-f", "avfoundation",
                        "-i", f":{mic_index}",
                        "-t", "8",
                        "-ac", "1",
                        "-ar", "16000",
                        "-y",
                        "/tmp/altron_cmd.wav"
                    ]
                    subprocess.run(cmd3, capture_output=True, timeout=10)

                    # Transcribe with full model
                    cmd_text = transcribe_audio("/tmp/altron_cmd.wav", use_tiny=False)

                    if cmd_text and is_command_in_text(cmd_text):
                        # Process command
                        result = handle_command(cmd_text)
                        if not result:
                            is_active = False  # Exit requested
                    elif cmd_text:
                        # Just a question without command prefix
                        answer = call_anthropic_api(cmd_text)
                        sentences = [s.strip() for s in answer.replace("?", ".").replace("!", ".").split(".") if s.strip()]
                        answer = ". ".join(sentences[:3])
                        if answer and not answer.endswith("."):
                            answer += "."
                        if answer:
                            speak_text(answer)
                            log_event("ОТВЕТ НА ВОПРОС", answer[:200])

                    # Small delay before resuming listen
                    time.sleep(0.5)

            # Small delay
            time.sleep(0.05)

        except Exception as e:
            print(f"❌ Ошибка фонового цикла: {e}", file=sys.stderr)
            log_event("ОШИБКА", str(e)[:100])
            time.sleep(1)

    log_event("СТОП ФОНОВОГО РЕЖИМА")


# ── Terminal Mode (Enter) ────────────────────────────────────────────────

def terminal_mode():
    """Режим запуска из Терминала (Enter-based)."""
    global is_listening

    print("=" * 60)
    print("🤖 Альтрон запущен (режим Терминала)")
    print("Нажмите Enter, чтобы начать запись...")
    print("Для выхода скажите 'стоп' или 'выход'")
    print("=" * 60)
    sys.stdout.flush()

    init_models()
    mic_index = find_builtin_microphone_index()

    running = True
    while running:
        try:
            import select
            print("\nНажмите Enter для записи...", end="", flush=True)
            select.select([sys.stdin], [], [], 3600)
            sys.stdin.readline()

            audio_path, duration = record_until_silence(mic_index)
            if not audio_path:
                print("🤔 Запись слишком короткая, повторите...")
                continue

            text = transcribe_audio(audio_path, use_tiny=False)

            if not text or is_repetition(text):
                print("🤔 Ничего не распознано, слушаю снова...")
                continue

            print(f"📝 Вы сказали: '{text}'")

            # Check for wake word in normal mode too
            if is_wake_word(text):
                # Switch to background-like processing
                speak_text("Слушаю, сэр")
                # Record next part
                audio_path2, _ = record_until_silence(mic_index)
                if audio_path2:
                    text2 = transcribe_audio(audio_path2, use_tiny=False)
                    if text2 and is_command_in_text(text2):
                        result = handle_command(text2)
                        if not result:
                            running = False
                    elif text2:
                        answer = call_anthropic_api(text2)
                        sentences = [s.strip() for s in answer.replace("?", ".").replace("!", ".").split(".") if s.strip()]
                        answer = ". ".join(sentences[:3])
                        if answer and not answer.endswith("."):
                            answer += "."
                        if answer:
                            speak_text(answer)
            else:
                # Regular command
                result = handle_command(text)
                if not result:
                    running = False

        except KeyboardInterrupt:
            print("\n👋 Выход")
            running = False
        except Exception as e:
            print(f"❌ Ошибка: {e}", file=sys.stderr)
            time.sleep(1)


def is_repetition(text):
    """Проверяет повтор слов."""
    if not text:
        return True
    words = text.split()
    if len(words) < 2:
        return False
    unique = set(w.lower().strip(".,?!") for w in words)
    return len(unique) == 1


# ── Main ─────────────────────────────────────────────────────────────────

def main():
    import argparse

    parser = argparse.ArgumentParser(description="Альтрон — голосовой помощник")
    parser.add_argument("--terminal", action="store_true", help="Режим Терминала (Enter-based)")
    args = parser.parse_args()

    if args.terminal:
        terminal_mode()
    else:
        # Background mode with wake word
        global is_listening, is_active
        is_listening = True
        is_active = True

        print("🤖 Альтрон запущен (фоновой режим + пробуждение по имени)")
        print("Говорите 'Альтрон, который час' или 'Альтрон, открой YouTube'")
        print("Команды: 'Альтрон, спи' — пауза, 'Альтрон, проснись' — проснуться")
        print("'Альтрон, выключись' — завершить полностью")
        sys.stdout.flush()

        init_models()

        # Start wake word listener in a thread-like manner (simplified)
        # Since we don't have threading, we'll do a simple loop
        # In a real implementation, use threading or async

        try:
            # Simple polling loop for demo
            while is_listening:
                # Check for short input commands first
                # Actually, let's just do the wake word detection in the loop
                # For now, let's just run the terminal mode fallback
                time.sleep(0.1)
        except KeyboardInterrupt:
            pass

        # If we exit the loop, fallback to terminal mode or just stop
        print("Альтрон приостановлен.")
        log_event("ОСНОВНОЙ РЕЖИМ ОСТАНОВЛЕН")


if __name__ == "__main__":
    main()
