#!/usr/bin/env python3
"""Низкоуровневые операции со звуком для Shadowing Studio: ffmpeg и ElevenLabs.

Готовые mp3 собираются в shadowing_gui.py; здесь только примитивы.
"""
import os
import re
import subprocess

# 44.1 кГц: у ElevenLabs звук приходит в 44.1, и без понижения до 24 кГц
# «чистая» копия урока остаётся полноценной по полосе.
SR = 44100

# ElevenLabs: британские голоса (ID из официальной библиотеки)
ELEVEN_VOICES = {
    "Daniel (British, news)": "onwK4e9ZLuTAKqWW03F9",
    "George (British, warm)": "JBFqnCBsd6RMkjVDRZzb",
    "Lily (British, female)": "pFZP5JQG7iQjIQuC4Bku",
    "Alice (British, female)": "Xb7hH8MSUJpSbSDYk0k2",
}

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # чтобы в окне-приложении не мигали консоли


def run(cmd):
    """Запускает ffmpeg. При ошибке в исключение попадает хвост stderr —
    иначе причину сбоя (какой фильтр или файл) не видно в журнале."""
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if r.returncode != 0:
        tail = [ln for ln in (r.stderr or "").strip().splitlines() if ln.strip()][-3:]
        detail = " | ".join(tail) or f"код {r.returncode}"
        raise RuntimeError("ffmpeg: " + detail)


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


def _volume_stats(path):
    """Средняя и пиковая громкость файла по volumedetect (дБ)."""
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect",
         "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    log = r.stderr or ""
    mean = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", log)
    peak = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", log)
    return (float(mean.group(1)) if mean else None,
            float(peak.group(1)) if peak else None)


def normalize_wav(path, target_db=-20.0, max_gain=4.0, peak_db=-1.0):
    """Мягко выравнивает громкость фрагмента: тихие поднимает, громкие опускает.

    Гейн ограничен ±max_gain и запасом до пика peak_db, поэтому клиппинга нет.
    Возвращает применённый гейн в дБ (0 — если правка не нужна или не удалась).
    """
    try:
        mean, peak = _volume_stats(path)
        if mean is None:
            return 0.0
        gain = max(-max_gain, min(max_gain, target_db - mean))
        if peak is not None:
            gain = min(gain, peak_db - peak)
        if abs(gain) < 0.3:
            return 0.0
        tmp = path.with_name(path.name + ".norm.wav")
        run(["ffmpeg", "-y", "-v", "error", "-i", str(path),
             "-af", f"volume={gain:.2f}dB", "-c:a", "pcm_s16le", str(tmp)])
        os.replace(tmp, path)
        return gain
    except Exception:
        return 0.0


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
