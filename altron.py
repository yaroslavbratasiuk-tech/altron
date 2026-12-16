#!/usr/bin/env python3
"""Альтрон — голосовой помощник для macOS (мгновенное пробуждение по потоковому VAD)."""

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
import warnings

warnings.filterwarnings("ignore")

import webrtcvad
from faster_whisper import WhisperModel

# ── Configuration & Settings ───────────────────────────────────────────────

MODEL_SIZE = "small"
TINY_SIZE = "tiny"
LANGUAGE = "ru"
SYSTEM_PROMPT = (
    "Ты Альтрон, голосовой помощник Ярослава в стиле Джарвиса. "
    "Отвечай коротко, по-русски, с легкой иронией, обращайся 'сэр' иногда. "
    "Ответ будут озвучивать, поэтому без списков, разметки и длинных абзацев — "
    "максимум 2-3 предложения."
)

# Load settings from Claude Code settings.json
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

# Models
whisper_tiny = None
whisper_small = None

# VAD instance (aggressiveness 3)
vad = webrtcvad.Vad(3)

# State
is_running = True
is_asleep = False  # If True, only listens for "Альтрон, проснись"
CONVERSATION_HISTORY = []


def init_models():
    """Загружаем модели Whisper при старте."""
    global whisper_tiny, whisper_small
    try:
        print("📥 Загрузка Whisper tiny (для мгновенного пробуждения)...")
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
    """Находит встроенный микрофон MacBook Pro по имени в avfoundation."""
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


def log_event(event_type, detail=""):
    """Логирует события в ~/Library/Logs/altron.log."""
    log_dir = os.path.expanduser("~/Library/Logs")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "altron.log")
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"[{timestamp}] {event_type}: {detail}\n")


# ── LLM Client & History ─────────────────────────────────────────────────

def call_anthropic_api(user_prompt):
    """Запрос к FreeLLMAPI с историей и тайм-аутом 60с."""
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        return "Извините, сэр, не настроены параметры подключения к FreeLLMAPI."

    url = f"{ANTHROPIC_BASE_URL.rstrip('/')}/v1/messages"
    headers = {
        "content-type": "application/json",
        "x-api-key": ANTHROPIC_AUTH_TOKEN,
        "anthropic-version": "2023-06-01"
    }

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

                if answer.startswith("Safety:") or "Categories:" in answer:
                    if attempt == 0:
                        time.sleep(1)
                        continue
                    return "Извините, сэр, модель отклонила запрос."

                if answer:
                    CONVERSATION_HISTORY.append({"user": user_prompt, "assistant": answer})
                    if len(CONVERSATION_HISTORY) > 10:
                        CONVERSATION_HISTORY.pop(0)
                    return answer
        except Exception:
            if attempt == 0:
                time.sleep(1)
                continue
            return "Извините, сэр, сервер не ответил вовремя."

    return "Извините, сэр, ошибка связи."


def speak_text(text, voice_name="Milena", rate=175):
    """Озвучка через macOS say."""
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


# ── Streaming VAD Audio Capture ──────────────────────────────────────────

def record_speech_stream(mic_index, sample_rate=16000, max_seconds=10, min_speech_seconds=0.5):
    """
    Потоковый захват звука через ffmpeg pipe.
    Читает кадры по 30мс, использует webrtcvad для определения начала и конца речи.
    Останавливает запись после паузы тишины (0.6с) или max_seconds.
    """
    frame_duration_ms = 30  # 30 ms
    frame_size = int(sample_rate * (frame_duration_ms / 1000.0) * 2)  # 2 bytes per sample (PCM 16-bit)

    cmd = [
        "ffmpeg",
        "-f", "avfoundation",
        "-i", f":{mic_index}",
        "-ar", str(sample_rate),
        "-ac", "1",
        "-f", "s16le",
        "-acodec", "pcm_s16le",
        "-loglevel", "quiet",
        "-"
    ]

    try:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except Exception as e:
        print(f"❌ Ошибка запуска ffmpeg потока: {e}", file=sys.stderr)
        return None

    audio_buffer = bytearray()
    speech_frames = 0
    silent_frames = 0
    triggered = False

    # Silence threshold: 0.6 seconds of silence after speech starts
    silence_limit = int(600 / frame_duration_ms)  # ~20 frames of 30ms = 0.6s
    max_total_frames = int(max_seconds * 1000 / frame_duration_ms)
    min_speech_frames = int(min_speech_seconds * 1000 / frame_duration_ms)

    start_time = time.time()
    total_frames_read = 0

    try:
        while total_frames_read < max_total_frames:
            frame = process.stdout.read(frame_size)
            if not frame or len(frame) < frame_size:
                time.sleep(0.01)
                continue

            total_frames_read += 1
            audio_buffer.extend(frame)

            # Check speech with VAD
            try:
                is_speech = vad.is_speech(frame, sample_rate)
            except Exception:
                is_speech = False

            if is_speech:
                triggered = True
                speech_frames += 1
                silent_frames = 0
            else:
                if triggered:
                    silent_frames += 1
                    # If we had enough speech and now have enough silence, stop
                    if speech_frames >= min_speech_frames and silent_frames >= silence_limit:
                        break

            # Safety timeout check (max_seconds)
            if time.time() - start_time >= max_seconds:
                break

    except Exception as e:
        print(f"❌ Ошибка чтения потока: {e}", file=sys.stderr)
    finally:
        try:
            process.terminate()
            process.wait(timeout=1)
        except Exception:
            pass

    # If no speech was triggered or buffer is too small, return None
    if not triggered or len(audio_buffer) < sample_rate * 2 * min_speech_seconds:
        return None

    # Save audio_buffer to a temporary WAV file for Whisper
    import wave
    audio_file = "/tmp/altron_stream.wav"
    try:
        with wave.open(audio_file, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(audio_buffer)
    except Exception:
        return None

    return audio_file


def is_wake_word(text):
    """Проверяет наличие имени Альтрон."""
    if not text:
        return False
    lower = text.lower().strip()
    triggers = ["альтрон", "альтр-on", "ультрон", "алтрон", "элтрон"]
    return any(t in lower for t in triggers)


def is_command_in_text(text):
    """Проверяет наличие команд."""
    if not text:
        return False
    lower = text.lower()
    return any(kw in lower for kw in ["который час", "время", "открой", "стоп", "выход", "пока", "спи", "проснись", "выключись"])


# ── Main Background Loop ─────────────────────────────────────────────────

def background_loop():
    """Основной фоновый цикл мгновенного прослушивания."""
    global is_running, is_asleep

    mic_index = find_builtin_microphone_index()
    print(f"🎙️ Фоновый режим активирован. Микрофон [{mic_index}].")
    log_event("СТАРТ ФОНОВОГО РЕЖИМА")

    init_models()

    print("🤖 Альтрон слушает (скажите 'Альтрон, ...')...")
    sys.stdout.flush()

    while is_running:
        t_start = time.time()

        # Stream capture speech segment
        audio_file = record_speech_stream(mic_index, max_seconds=10, min_speech_seconds=0.4)

        if not audio_file:
            time.sleep(0.05)
            continue

        # Transcribe quickly with tiny model
        text = ""
        try:
            segments, _ = whisper_tiny.transcribe(
                audio_file,
                language=LANGUAGE,
                without_timestamps=True,
                vad_filter=True
            )
            text = " ".join([seg.text for seg in segments]).strip()
        except Exception:
            pass

        if not text:
            continue

        t_end = time.time()
        reaction_time = t_end - t_start
        log_event("РАСПОЗНАНО (tiny)", f"({reaction_time:.2f}s): {text}")

        text_lower = text.lower()

        # Check sleep / wake control commands
        if "альтрон, спи" in text_lower or "альтрон спи" in text_lower:
            is_asleep = True
            speak_text("Засыпаю, сэр.")
            log_event("СОСТОЯНИЕ", "Сон")
            continue

        if "альтрон, проснись" in text_lower or "альтрон проснись" in text_lower:
            is_asleep = False
            speak_text("Я проснулся, сэр.")
            log_event("СОСТОЯНИЕ", "Активен")
            continue

        if "альтрон, выключись" in text_lower or "альтрон выключись" in text_lower:
            speak_text("Выключаюсь, сэр.")
            log_event("ВЫХОД")
            is_running = False
            break

        if is_asleep:
            # If sleeping, ignore everything except wake up
            continue

        # Check wake word
        if is_wake_word(text):
            log_event("ПРОБУЖДЕНИЕ", f"Заняло {reaction_time:.2f} сек")

            # Check if command is included in the same phrase
            # Remove wake word from text
            clean_cmd = text
            for trig in ["альтрон", "ультрон", "алтрон"]:
                clean_cmd = clean_cmd.lower().replace(trig, "").strip(" ,.!?-")

            if clean_cmd and is_command_in_text(clean_cmd):
                # Execute immediately from same phrase
                speak_text("Слушаю, сэр")
                handle_command_text(clean_cmd)
            else:
                # Prompt user for command
                speak_text("Слушаю, сэр")

                # Listen for the actual command stream (up to 8 seconds)
                cmd_audio = record_speech_stream(mic_index, max_seconds=8, min_speech_seconds=0.6)
                if cmd_audio:
                    # Transcribe with small model for better accuracy
                    try:
                        segments, _ = whisper_small.transcribe(
                            cmd_audio,
                            language=LANGUAGE,
                            without_timestamps=True,
                            vad_filter=True
                        )
                        cmd_text = " ".join([seg.text for seg in segments]).strip()
                        if cmd_text:
                            handle_command_text(cmd_text)
                    except Exception as e:
                        print(f"❌ Ошибка команды: {e}", file=sys.stderr)

        time.sleep(0.05)

    print("Альтрон остановлен.")
    log_event("СТОП")


def handle_command_text(text):
    """Обрабатывает распознанную команду."""
    global is_running
    text_lower = text.lower().strip()
    log_event("КОМАНДА", text)

    if "который час" in text_lower or "время" in text_lower:
        ans = format_current_time()
        speak_text(ans)
        log_event("ОТВЕТ", ans)
        return

    if text_lower.startswith("открой"):
        target = text_lower[6:].strip().strip(".,;:")
        if target:
            try:
                subprocess.run(["open", target], capture_output=True, timeout=5)
                speak_text(f"Открываю {target}, сэр.")
                log_event("ОТКРЫТИЕ", target)
            except Exception:
                speak_text(f"Не удалось открыть {target}, сэр.")
        else:
            speak_text("Что открыть, сэр?")
        return

    if any(w in text_lower for w in ["стоп", "выход", "пока", "хватит"]):
        speak_text("До свидания, сэр!")
        log_event("ВЫХОД")
        is_running = False
        return

    # LLM request
    print("💭 Альтрон думает...")
    answer = call_anthropic_api(text)

    sentences = [s.strip() for s in answer.replace("?", ".").replace("!", ".").split(".") if s.strip()]
    answer = ". ".join(sentences[:3])
    if answer and not answer.endswith("."):
        answer += "."

    if answer:
        speak_text(answer)
        log_event("ОТВЕТ МОДЕЛИ", answer[:200])


# ── Terminal Mode (Fallback) ─────────────────────────────────────────────

def terminal_mode():
    """Режим Терминала с Enter."""
    print("=" * 60)
    print("🤖 Альтрон запущен (режим Терминала)")
    print("Нажмите Enter для записи...")
    print("=" * 60)
    sys.stdout.flush()

    init_models()
    mic_index = find_builtin_microphone_index()

    global is_running
    while is_running:
        try:
            import select
            print("\nНажмите Enter для записи...", end="", flush=True)
            select.select([sys.stdin], [], [], 3600)
            sys.stdin.readline()

            audio_file = record_speech_stream(mic_index, max_seconds=10, min_speech_seconds=0.8)
            if not audio_file:
                print("🤔 Запись слишком короткая, повторите...")
                continue

            segments, _ = whisper_small.transcribe(
                audio_file, language=LANGUAGE, without_timestamps=True, vad_filter=True
            )
            text = " ".join([seg.text for seg in segments]).strip()

            if not text:
                print("🤔 Ничего не распознано...")
                continue

            print(f"📝 Вы сказали: '{text}'")
            handle_command_text(text)

        except KeyboardInterrupt:
            break


# ── Main ─────────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Альтрон — голосовой помощник")
    parser.add_argument("--terminal", action="store_true", help="Режим Терминала (Enter-based)")
    args = parser.parse_args()

    if args.terminal:
        terminal_mode()
    else:
        background_loop()


if __name__ == "__main__":
    main()
