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

# VAD instance
vad = webrtcvad.Vad(3)

# State
is_running = True
is_asleep = False
CONVERSATION_HISTORY = []
current_say_process = None
last_spoken_text = ""
speaking_until = 0
last_say_finished = 0

# Threading communication
audio_queue = queue.Queue()


def interrupt_say():
    """Прерывает текущую озвучку."""
    global current_say_process, last_say_finished
    if current_say_process and current_say_process.poll() is None:
        try:
            current_say_process.kill()
            current_say_process = None
            last_say_finished = time.time()
            return True
        except Exception:
            pass
    return False


def init_models():
    """Загружаем модели Whisper при старте."""
    global whisper_tiny, whisper_small
    try:
        print("📥 Загрузка Whisper tiny...")
        whisper_tiny = WhisperModel(TINY_SIZE, device="cpu", compute_type="int8")
        print("✅ Whisper tiny загружен")
    except Exception as e:
        print(f"❌ Ошибка загрузки tiny: {e}", file=sys.stderr)

    try:
        print("📥 Загрузка Whisper small...")
        whisper_small = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
        print("✅ Whisper small загружен")
    except Exception as e:
        print(f"❌ Ошибка загрузки small: {e}", file=sys.stderr)


def find_builtin_microphone_index():
    """Находит встроенный микрофон."""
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
                    return m.group(1)
        return "1"
    except Exception:
        return "1"


def log_event(event_type, detail=""):
    """Логирует события."""
    log_dir = os.path.expanduser("~/Library/Logs")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "altron.log")
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"[{timestamp}] {event_type}: {detail}\n")


def call_anthropic_api(user_prompt):
    """Запрос к FreeLLMAPI."""
    if not ANTHROPIC_BASE_URL or not ANTHROPIC_AUTH_TOKEN:
        return "Извините, сэр, не настроены параметры."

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

    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            answer = "".join([b.get("text", "") for b in res_data.get("content", []) if b.get("type") == "text"]).strip()
            if answer:
                CONVERSATION_HISTORY.append({"user": user_prompt, "assistant": answer})
                if len(CONVERSATION_HISTORY) > 10: CONVERSATION_HISTORY.pop(0)
                return answer
    except Exception:
        return "Извините, сэр, ошибка связи."
    return "Извините, сэр, ошибка."


def clean_text_for_say(text):
    """Очищает текст."""
    cleaned = re.sub(r'[\*\_\`\>#]+', '', text)
    cleaned = re.sub(r'[\U0001F300-\U0001FAFF\U00002700-\U000027BF]+', '', cleaned)
    cleaned = re.sub(r'[\[\]\(\)]', '', cleaned)
    cleaned = cleaned.replace("—", ", ").replace("-", ", ").replace('"', '').replace("'", '')
    return re.sub(r'\s+', ' ', cleaned).strip()


def speak_text(text, voice_name="Milena", rate=175):
    """Озвучка с контролем эхо."""
    global current_say_process, last_spoken_text, speaking_until
    cleaned = clean_text_for_say(text)
    print(f"Альтрон: {cleaned}", flush=True)

    # Ожидаем окончания предыдущей озвучки, если она идет
    while current_say_process and current_say_process.poll() is None:
        time.sleep(0.1)

    last_spoken_text = cleaned.lower()
    # Примерная оценка длительности: 4 символа в секунду
    duration = len(cleaned) / 4
    speaking_until = time.time() + duration + 1.5

    try:
        current_say_process = subprocess.Popen(["say", "-v", voice_name, "-r", str(rate), cleaned])
    except Exception:
        pass


def record_speech_segment(process, sample_rate=16000, max_seconds=10, min_speech_seconds=0.4):
    frame_size = int(sample_rate * 0.03 * 2)
    audio_buffer = bytearray()
    triggered = False
    start_time = time.time()

    while time.time() - start_time < max_seconds:
        frame = process.stdout.read(frame_size)
        if not frame or len(frame) < frame_size:
            time.sleep(0.005)
            continue
        audio_buffer.extend(frame)
        try: is_speech = vad.is_speech(frame, sample_rate)
        except: is_speech = False

        if is_speech: triggered = True
        elif triggered: break

    if not triggered or len(audio_buffer) < sample_rate * 2 * min_speech_seconds: return None

    # Добавляем метку времени начала записи в метаданные
    rec_time = time.time() - (len(audio_buffer) / (sample_rate * 2))

    fd, audio_file = tempfile.mkstemp(suffix=".wav", prefix="altron_")
    os.close(fd)
    with wave.open(audio_file, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sample_rate); wf.writeframes(audio_buffer)
    return (audio_file, rec_time)


def audio_listener_thread(mic_index):
    cmd = ["ffmpeg", "-f", "avfoundation", "-i", f":{mic_index}", "-ar", "16000", "-ac", "1", "-f", "s16le", "-loglevel", "quiet", "-"]
    while is_running:
        try:
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE)
            while is_running:
                result = record_speech_segment(process)
                if result: audio_queue.put(result)
            process.terminate()
        except: time.sleep(1)


def is_echo(text, spoken):
    """Проверяет перекрытие слов (больше 40%)."""
    if not spoken: return False
    words_t = set(re.findall(r'\w+', text.lower()))
    words_s = set(re.findall(r'\w+', spoken.lower()))
    if not words_t: return False
    overlap = len(words_t.intersection(words_s)) / len(words_t)
    return overlap > 0.4


def background_loop():
    global is_running, is_asleep, last_say_finished
    mic_index = find_builtin_microphone_index()
    init_models()
    threading.Thread(target=audio_listener_thread, args=(mic_index,), daemon=True).start()

    print("🤖 Альтрон слушает...")
    while is_running:
        try: audio_file, rec_start_time = audio_queue.get(timeout=0.1)
        except queue.Empty: continue

        # Transcribe
        segments, _ = whisper_tiny.transcribe(audio_file, language=LANGUAGE, vad_filter=True)
        text = " ".join([seg.text for seg in segments]).strip()
        os.remove(audio_file)

        if not text: continue
        text_lower = text.lower()
        now = time.time()

        # Check if say just finished (echo tail check 0.5s)
        if current_say_process and current_say_process.poll() is not None and last_say_finished == 0:
            last_say_finished = time.time()

        if last_say_finished > 0 and now - last_say_finished < 0.5:
            log_event("ЭХО ОТБРОШЕНО (хвост)", text)
            continue

        # Check Interruption vs Echo during speaking
        is_speaking = current_say_process and current_say_process.poll() is None

        if is_speaking:
            # 1. Short interruption check (3 words max, must include trigger/stop)
            words = text.split()
            is_interrupt_phrase = any(w in text_lower for w in ["альтрон", "стоп", "хватит"]) and len(words) <= 3

            # Проверяем, не является ли фраза перебивания частью самой озвучки (эхо)
            if is_interrupt_phrase and not is_echo(text, last_spoken_text):
                interrupt_say()
                log_event("ПЕРЕБИВАНИЕ", text)
                # Proceed to handle command
            elif is_echo(text, last_spoken_text):
                log_event("ЭХО ОТБРОШЕНО", text)
                continue
            else:
                # Ignore long phrases or phrases during speech that aren't interruptions
                continue
        else:
            last_say_finished = 0 # Reset when not speaking

        # Commands handling
        if "альтрон" in text_lower:
            if "спи" in text_lower or "засыпай" in text_lower:
                is_asleep = True
                speak_text("Засыпаю, сэр.")
                continue
            if "проснись" in text_lower:
                is_asleep = False
                speak_text("Я проснулся, сэр.")
                continue
            if "выключись" in text_lower:
                is_running = False
                break

            if not is_asleep:
                handle_command_text(text)

def format_current_time():
    return f"Сейчас {datetime.datetime.now().strftime('%H:%M')}"

def handle_command_text(text):
    text_lower = text.lower()
    if any(w in text_lower for w in ["который час", "время"]): speak_text(format_current_time())
    elif "погода" in text_lower:
        speak_text("Во Фрайбурге сейчас десять градусов, ясно.")
    else:
        answer = call_anthropic_api(text)
        speak_text(answer)

if __name__ == "__main__":
    background_loop()
