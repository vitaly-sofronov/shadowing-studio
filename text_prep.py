#!/usr/bin/env python3
"""Чтение файлов .ss (JSON) для Shadowing Studio.

Формат .ss:
{
  "format_version": "1.0",
  "metadata": {"title": "...", ...},
  "segments": [
    {"id": "01", "text": "...", "ipa": "...", "wiktionary_ipa": "...",
     "translation": "...", "note": "...", "tts_hint": "..."},
    ...
  ]
}

Только стандартная библиотека.
"""
import codecs
import json
from pathlib import Path


# --------------------------------------------------------------------------
# Чтение файлов
# --------------------------------------------------------------------------
def _decode(data):
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig")
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def read_text_any(path):
    return _decode(Path(path).read_bytes())


# Уровень урока (CEFR) и теги — необязательные подсказки из metadata
LESSON_LEVELS = ("A1", "A2", "B1", "B1+", "B2", "C1", "C2")


def normalize_level(value):
    """Уровень урока: A2 / B1 / B1+ / B2 / C1 … ('' — если значение не подходит)."""
    s = "".join(str(value or "").split()).upper()
    return s if s in LESSON_LEVELS else ""


def normalize_tags(value):
    """Теги урока: до 5 коротких строк в нижнем регистре без повторов."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for t in value:
        t = " ".join(str(t or "").split()).lower().strip(" .,;:#")
        if not t or len(t) > 32 or t in out:
            continue
        out.append(t)
        if len(out) >= 5:
            break
    return out


# --------------------------------------------------------------------------
# Разбор .ss (JSON)
# --------------------------------------------------------------------------
def parse_ss_file(raw_text):
    """Читает JSON-строку. Возвращает (chunks, extras_dict, tts_hints) или (None, None, None)."""
    try:
        data = json.loads(raw_text)
        segments = data.get("segments", [])
        if not segments:
            return None, None, None

        chunks = []
        ipa_dict = {}
        w_ipa_dict = {}
        trans_dict = {}
        note_dict = {}
        tts_dict = {}
        tags_dict = {}
        time_dict = {}

        for i, seg in enumerate(segments, 1):
            # Доп. данные храним по порядковому номеру (01, 02, …), а не по полю id:
            # плеер и субтитры ищут их именно по номеру, поэтому id не должен влиять.
            seg_id = f"{i:02d}"
            chunks.append(seg.get("text", ""))
            if seg.get("ipa"):
                ipa_dict[seg_id] = seg["ipa"]
            if seg.get("wiktionary_ipa"):
                w_ipa_dict[seg_id] = seg["wiktionary_ipa"]
            if seg.get("translation"):
                trans_dict[seg_id] = seg["translation"]
            if seg.get("note"):
                note_dict[seg_id] = seg["note"]
            if seg.get("tts_hint"):
                tts_dict[seg_id] = seg["tts_hint"]
            # audio_tags — тег интонации для ElevenLabs, например "[softly]".
            # Пустая строка означает «как у предыдущего фрагмента».
            tag = str(seg.get("audio_tags") or "").strip()
            if tag:
                tags_dict[seg_id] = tag
            # Урок из готового аудио: границы фразы в исходном файле (секунды)
            at = seg.get("audio_time")
            if isinstance(at, (list, tuple)) and len(at) >= 2:
                try:
                    a, b = float(at[0]), float(at[1])
                    if b > a >= 0:
                        time_dict[seg_id] = (a, b)
                except (TypeError, ValueError):
                    pass

        # Метаданные текста: лейбл длины (short/medium/long) и число слов.
        # В плеере вместо времени и числа фраз показывается этот лейбл.
        meta = data.get("metadata")
        if not isinstance(meta, dict):
            meta = {}
        label = str(meta.get("length_label") or "").strip().lower()
        if label not in ("short", "medium", "long"):
            label = ""
        try:
            words = int(meta.get("word_count") or 0)
        except (TypeError, ValueError):
            words = 0
        summary = " ".join(str(meta.get("summary") or "").split())
        # Исходный аудиофайл урока-импорта (если урок собран из готовой записи)
        source_audio = str(meta.get("source_audio") or "").strip()
        # Уровень (CEFR) и теги урока — подсказки для списка в плеере
        level = normalize_level(meta.get("level"))
        tags = normalize_tags(meta.get("tags"))

        extras = {
            "ipa": ipa_dict,
            "wiktionary_ipa": w_ipa_dict,
            "translation": trans_dict,
            "notes": note_dict,
            "audio_tags": tags_dict,
            "audio_times": time_dict,
            "source_audio": source_audio,
            "length_label": label,
            "word_count": max(0, words),
            "summary": summary,
            "level": level,
            "tags": tags
        }
        return chunks, extras, tts_dict
    except Exception:
        return None, None, None


def load_ss(path):
    """Читает .ss и возвращает (chunks, extras, tts_hints). Бросает ValueError."""
    raw = read_text_any(path)
    if not raw.strip().startswith("{"):
        raise ValueError("файл не в формате .ss (ожидается JSON)")
    chunks, extras, tts_hints = parse_ss_file(raw)
    if not chunks:
        raise ValueError("в файле нет сегментов .ss")
    # source_audio импорт пишет относительно папки .ss (чтобы урок можно было
    # переносить); старые .ss с абсолютным путём оставляем как есть.
    src = str(extras.get("source_audio") or "").strip()
    if src and not Path(src).is_absolute():
        extras["source_audio"] = str((Path(path).resolve().parent / src).resolve())
    return chunks, extras, tts_hints


def describe(chunks):
    if not chunks:
        return "0 отрывков"
    ws = [len(c.split()) for c in chunks]
    return f"{len(chunks)} отрывков, в среднем {sum(ws) / len(ws):.0f} слов (от {min(ws)} до {max(ws)})"
