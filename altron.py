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
import urllib.parse
import re
import struct
import warnings
import threading
import queue
import tempfile
import wave

warnings.filterwarnings("ignore")

import webrtcvad
from faster_whisper import WhisperModel

# ── Configuration & Settings ───────────────────────────────────────────────

MODEL_SIZE = "small"
TINY_SIZE = "tiny"
LANGUAGE = "ru"
SYSTEM_PROMPT = (
    "Ты Альтрон, голосовой помощник Ярослава в стиле Джарвиса. "
    "Отвечай кратко, по-русски, с легкой иронией, обращайся 'сэр' иногда. "
    "Ответ будут озвучивать, поэтому без списков, разметки и длинных абзацев — "
    "максимум 2-3 предложения. "
    "Не используй списки, скобки, кавычки и специальные символы, текст будут озвучивать. "
    "У тебя нет интернета и актуальных данных. Если спрашивают погоду, новости, курсы и подобное — "
    "честно скажи, что не знаешь, не выдумывай факты и названия."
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
current_say_process = None

# ── Echo cancellation state ──────────────────────────────────────────────
last_spoken_text = ""
last_say_finished = 0
# ────────────────────────────────────────────────────────────────────────


# ── LLM Client & History ─────────────────────────────────────────────────

def call_anthropic_api(user_prompt):
    """Запрос к FreeLLMAPI с историей и тайм-аутом 60с с повторными попытками."""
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


def clean_text_for_say(text):
    """Очищает текст от markdown, эмодзи, скобок, специальных символов перед озвучкой."""
    cleaned = text
    cleaned = re.sub(r'[\*\_\`\>#]+', '', cleaned)
    cleaned = re.sub(r'[\U0001F300-\U0001FAFF\U00002700-\U000027BF]+', '', cleaned)
    cleaned = re.sub(r'[\[\]\(\)]', '', cleaned)
    cleaned = cleaned.replace("—", ", ").replace("-", ", ")
    cleaned = cleaned.replace('"', '').replace("'", '')
    cleaned = re.sub(r'\s+, \s+', ', ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned)
    cleaned = cleaned.strip()
    return cleaned


def speak_text(text, voice_name="Milena", rate=175):
    """Озвучка через macOS say с очисткой текста (неблокирующая)."""
    global current_say_process, last_spoken_text, last_say_finished
    cleaned = clean_text_for_say(text)
    print(f"Альтрон: {cleaned}", flush=True)

    # Запоминаем озвучиваемый текст для проверки эхо
    last_spoken_text = cleaned.lower()
    # Примерная оценка длительности
    duration = len(cleaned) / 4 + 1
    last_say_finished = time.time() + duration

    try:
        current_say_process = subprocess.Popen(
            ["say", "-v", voice_name, "-r", str(rate), cleaned]
        )
    except Exception:
        pass


def format_current_time():
    now = datetime.datetime.now()
    return f"Сейчас {now.strftime('%H:%M')}"


# ── Streaming VAD Audio Capture ──────────────────────────────────────────

def record_speech_segment(process, sample_rate=16000, max_seconds=10, min_speech_seconds=0.4):
    """
    Читает из открытого процесса ffmpeg один сегмент речи.
    Ожидает 0.6 секунды тишины после речи перед завершением.
    """
    frame_duration_ms = 30  # 30 ms
    frame_size = int(sample_rate * (frame_duration_ms / 1000.0) * 2)  # 2 bytes per sample (PCM 16-bit)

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
                    # Если уже была речь и набирается 0.6с тишины — прекращаем запись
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


def is_echo(text, spoken):
    """Проверяет перекрытие слов (больше 40%)."""
    if not spoken: return False
    words_t = set(re.findall(r'\w+', text.lower()))
    words_s = set(re.findall(r'\w+', spoken.lower()))
    if not words_t: return False
    overlap = len(words_t.intersection(words_s)) / len(words_t)
    return overlap > 0.4


# ── Main Background Loop ─────────────────────────────────────────────────

def background_loop():
    """Основной фоновый цикл обработки фраз из очереди."""
    global is_running, is_asleep

    mic_index = find_builtin_microphone_index()
    print(f"🎙️ Фоновый режим активирован. Микрофон [{mic_index}].")
    log_event("СТАРТ ФОНОВОГО РЕЖИМА")

    init_models()

    # Запускаем поток-слушатель
    listener = threading.Thread(target=audio_listener_thread, args=(mic_index,), daemon=True)
    listener.start()

    print("🤖 Альтрон слушает (скажите 'Альтрон, ...')...")
    sys.stdout.flush()

    while is_running:
        try:
            audio_file = audio_queue.get(timeout=0.1)
        except queue.Empty:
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
        reaction_time = t_end - time.time()
        log_event("РАСПОЗНАНО (tiny)", f"({reaction_time:.2f}s): {text}")

        text_lower = text.lower()

        # Check Interruption vs Echo
        is_speaking = current_say_process and current_say_process.poll() is None

        if is_speaking:
            # 1. Short interruption check: only short phrases with stop/wake words
            words = text.split()
            is_interrupt_phrase = any(w in text_lower for w in ["альтрон", "стоп", "хватит"]) and len(words) <= 3

            # Check if this echo (overlaps with last spoken > 40%)
            if is_echo(text, last_spoken_text):
                log_event("ЭХО ОТБРОШЕНО", text)
            # Allow short interruption if not echo
            elif is_interrupt_phrase:
                interrupt_say()
                log_event("ПЕРЕБИВАНИЕ", text)
            else:
                # Ignore long phrases during speech
                continue

        # Check sleep / wake control commands
        if "альтрон" in text_lower and ("спи" in text_lower or "засыпай" in text_lower):
            is_asleep = True
            speak_text("Засыпаю, сэр.")
            log_event("СОСТОЯНИЕ", "Сон")
            continue

        if "альтрон" in text_lower and "проснись" in text_lower:
            is_asleep = False
            speak_text("Я проснулся, сэр.")
            log_event("СОСТОЯНИЕ", "Активен")
            continue

        if "альтрон" in text_lower and "выключись" in text_lower:
            speak_text("Выключаюсь, сэр.")
            log_event("ВЫХОД")
            is_running = False
            break

        if is_asleep:
            continue

        # Check wake word
        if is_wake_word(text):
            # Remove wake word from text
            clean_cmd = text
            for trig in ["альтрон", "ультрон", "алтрон", "эльтрон"]:
                clean_cmd = clean_cmd.lower().replace(trig, "").strip(" ,.!?-")

            if clean_cmd:
                # Use small model with initial_prompt and beam_size=5 for better accuracy
                try:
                    segments, _ = whisper_small.transcribe(
                        audio_file,
                        language=LANGUAGE,
                        initial_prompt="Альтрон, Ярослав, Фрайбург, FreeLLMAPI, Джарвис, сэр",
                        beam_size=5,
                        without_timestamps=True,
                        vad_filter=True
                    )
                    cmd_text = " ".join([seg.text for seg in segments]).strip()
                    if cmd_text:
                        handle_command_text(cmd_text)
                except Exception as e:
                    print(f"❌ Ошибка команды: {e}", file=sys.stderr)
            else:
                speak_text("Слушаю, сэр")

        if os.path.exists(audio_file):
            os.remove(audio_file)

    print("Альтрон остановлен.")
    log_event("СТОП")


def get_weather(city_name="Фрайбург"):
    """Запрашивает погоду у Open-Meteo без ключа."""
    import urllib.request
    import json

    try:
        # Геокодинг
        geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(city_name)}&language=ru&count=1"
        geo_req = urllib.request.Request(geo_url, headers={"User-Agent": "Altron"})
        with urllib.request.urlopen(geo_req, timeout=10) as geo_resp:
            geo_data = json.loads(geo_resp.read().decode("utf-8"))

        if not geo_data.get("results"):
            return None

        # Берем первый результат
        result = geo_data["results"][0]
        latitude = result.get("latitude")
        longitude = result.get("longitude")
        name = result.get("name", city_name)

        if latitude is None or longitude is None:
            return None

        # Прогноз
        forecast_url = f"https://api.open-meteo.com/v1/forecast?latitude={latitude}&longitude={longitude}&current=temperature_2m,weather_code,wind_speed_10m&language=ru&hourly=weathercode"
        forecast_req = urllib.request.Request(forecast_url, headers={"User-Agent": "Altron"})
        with urllib.request.urlopen(forecast_req, timeout=10) as forecast_resp:
            forecast_data = json.loads(forecast_resp.read().decode("utf-8"))

        current = forecast_data.get("current", {})
        temperature = current.get("temperature_2m")
        weather_code = current.get("weather_code")
        wind_speed = current.get("wind_speed_10m")

        # Превращаем weather_code в описание
        weather_descriptions = {
            0: "ясно", 1: "в основном ясно", 2: "частично облачно", 3: "облачно",
            45: "туман", 48: "иней", 51: "легкий моросящий дождь", 53: "моросящий дождь",
            55: "сильный моросящий дождь", 56: "легкий ледяной дождь", 57: "сильный ледяной дождь",
            61: "легкий дождь", 63: "дождь", 65: "сильный дождь", 66: "легкий ледяной дождь",
            67: "сильный ледяной дождь", 71: "легкий снег", 73: "снег", 75: "сильный снег",
            77: "снежные зерна", 80: "легкие ливневые дожди", 81: "ливневые дожди",
            82: "сильные ливневые дожди", 85: "легкие ливневые снегопады", 86: "сильные ливневые снегопады",
            95: "гроза", 96: "гроза с градом", 99: "сильная гроза с градом",
        }
        weather_desc = weather_descriptions.get(weather_code, "погода")

        return f"{name}: {temperature}°C, {weather_desc}, ветер {wind_speed} км/ч" if temperature and weather_desc else None
    except Exception as e:
        print(f"❌ Ошибка погоды: {e}", file=sys.stderr)
        return None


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

    # Проверка команды погоды
    cmd = text_lower
    # Убираем фразу пробуждения
    for trig in ["альтрон", "ультрон", "алтрон", "эльтрон"]:
        cmd = cmd.replace(trig, "").strip()

    # Проверяем "погода" или "погода в"
    if "погода" in cmd:
        # Извлекаем город после "в"
        city_part = cmd.replace("погода", "").strip()
        city = "Фрайбург"  # город по умолчанию
        if city_part.startswith("в"):
            city = city_part[1:].strip()
            # Если после "в" ничего нет или это мусор, используем дефолт
            if not city or len(city) > 50:
                city = "Фрайбург"

        weather_result = get_weather(city)
        if weather_result:
            speak_text(weather_result)
            log_event("ПОГОДА", weather_result)
        else:
            speak_text(f"Я не смог найти погоду для {city}, сэр. Честно говорю, не знаю условий.")
            log_event("ПОГОДА ОШИБКА", city)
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
                audio_file,
                language=LANGUAGE,
                initial_prompt="Альтрон, Ярослав, Фрайбург, FreeLLMAPI, Джарвис, сэр",
                beam_size=5,
                without_timestamps=True,
                vad_filter=True
            )
            text = " ".join([seg.text for seg in segments]).strip()

            if not text:
                print("🤔 Ничего не распознано...")
                continue

            print(f"📝 Вы сказали: '{text}'")
            handle_command_text(text)

        except KeyboardInterrupt:
            break


# ── Audio Stream (used by terminal_mode) ─────────────────────────────────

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
