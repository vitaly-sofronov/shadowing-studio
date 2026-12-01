#!/usr/bin/env python3
"""Низкоуровневые операции со звуком для Shadowing Studio: ffmpeg и ElevenLabs.

Готовые mp3 собираются в shadowing_gui.py; здесь только примитивы.
"""
import subprocess

SR = 24000

# ElevenLabs: британские голоса (ID из официальной библиотеки)
ELEVEN_VOICES = {
    "Daniel (British, news)": "onwK4e9ZLuTAKqWW03F9",
    "George (British, warm)": "JBFqnCBsd6RMkjVDRZzb",
    "Lily (British, female)": "pFZP5JQG7iQjIQuC4Bku",
    "Alice (British, female)": "Xb7hH8MSUJpSbSDYk0k2",
}

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # чтобы в окне-приложении не мигали консоли


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)


def duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
        creationflags=NO_WINDOW).stdout
    return float(out.strip())


def to_wav(src, dst):
    run(["ffmpeg", "-y", "-i", str(src), "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(dst)])


def silence_wav(dst, seconds):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=mono",
         "-t", f"{seconds:.4f}", "-c:a", "pcm_s16le", str(dst)])


def tone_wav(dst, text):
    secs = max(0.8, len(text) * 0.06)  # имитация речи для --dry-run
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={SR}",
         "-t", f"{secs:.4f}", "-ac", "1", "-c:a", "pcm_s16le", str(dst)])


def _rate_to_speed(rate):
    """Переводит процент скорости (+10 / -20%) в множитель ElevenLabs (0.7–1.2)."""
    if rate is None:
        return 1.0
    try:
        val = float(str(rate).strip().rstrip("%")) / 100.0
    except ValueError:
        return 1.0
    return max(0.7, min(1.2, 1.0 + val))


def synth_elevenlabs(text, voice_id, api_key, out_mp3, speed=1.0,
                     model_id="eleven_multilingual_v2", use_speed=True):
    """Синтез через ElevenLabs: mp3 пишется напрямую в out_mp3.

    model_id — модель озвучки (v3 понимает теги вроде [softly]).
    use_speed=False — модель не принимает voice_settings.speed (например, v3),
    тогда скорость не передаётся.
    """
    from elevenlabs import VoiceSettings
    from elevenlabs.client import ElevenLabs
    client = ElevenLabs(api_key=api_key)
    speed = max(0.7, min(1.2, float(speed or 1.0)))
    settings = VoiceSettings(speed=speed) if use_speed else None
    audio = client.text_to_speech.convert(
        text=text,
        voice_id=voice_id,
        model_id=model_id or "eleven_multilingual_v2",
        output_format="mp3_44100_128",
        voice_settings=settings,
    )
    with open(out_mp3, "wb") as f:
        for chunk in audio:
            if chunk:
                f.write(chunk)
