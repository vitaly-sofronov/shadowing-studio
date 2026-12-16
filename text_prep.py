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

        extras = {
            "ipa": ipa_dict,
            "wiktionary_ipa": w_ipa_dict,
            "translation": trans_dict,
            "notes": note_dict,
            "audio_tags": tags_dict,
            "length_label": label,
            "word_count": max(0, words),
            "summary": summary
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
    return chunks, extras, tts_hints


def describe(chunks):
    if not chunks:
        return "0 отрывков"
    ws = [len(c.split()) for c in chunks]
    return f"{len(chunks)} отрывков, в среднем {sum(ws) / len(ws):.0f} слов (от {min(ws)} до {max(ws)})"
