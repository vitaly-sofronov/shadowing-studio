#!/usr/bin/env python3
"""Урок из готового аудио и текста (без Tkinter).

Конвейер импорта:
  1. Текст (.txt: непустая строка = фраза; или .ss) → документ .ss с фразами.
  2. Речь распознаётся в слова с таймингами: ElevenLabs Scribe, иначе Groq Whisper.
  3. Слова выравниваются с правильным текстом (нечёткое сравнение) → границы фраз,
     доля совпадения и расхождения («не сказано», «лишнее слово»).
  4. Границы уточняются по огибающей громкости (тишина рядом со словом) и фразы
     режутся из оригинала в WAV 44.1 кГц моно — дальше их собирает обычный конвейер.
"""
import array
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import make_shadowing_mp3 as core

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Анализ громкости: 8 кГц моно s16le, кадры по 10 мс
ANALYSIS_SR = 8000
FRAME_SEC = 0.01
# Запасы тишины вокруг фразы и фейды при нарезке
PAD_START = 0.12
PAD_END = 0.22
FADE_IN = 0.01
FADE_OUT = 0.02
MIN_PHRASE_SEC = 0.25
# Распознавание: 16 кГц моно mp3 — маленький файл для STT
STT_SR = 16000
STT_BITRATE = "32k"
STT_CHUNK_SEC = 30 * 60          # длиннее — режем на части (лимиты размера файла)
STT_CHUNK_SEARCH = 10.0          # стык ищем в самом тихом месте ±10 с от метки
ELEVEN_STT_MODELS = ("scribe_v3", "scribe_v2")
GROQ_STT_MODEL = "whisper-large-v3-turbo"

# Лейбл длины урока (показывается в списке плеера)
LENGTH_LABEL_SHORT = 150
LENGTH_LABEL_MEDIUM = 400


class SttError(Exception):
    """Ошибка распознавания речи (ключ, лимит, сеть, формат ответа)."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class CancelledError(Exception):
    """Пользователь нажал «Отменить»."""


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise CancelledError()


# --------------------------------------------------------------------------
# Текст → документ .ss
# --------------------------------------------------------------------------
def decode_text(data):
    """Текст из байтов: utf-8 (с BOM и без), utf-16, cp1251, cp1252."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp1251", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def doc_from_txt(path):
    """Новый .ss-документ из обычного текста: каждая непустая строка — фраза."""
    p = Path(path)
    text = decode_text(p.read_bytes())
    phrases = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not phrases:
        raise ValueError("в текстовом файле нет строк с текстом")
    return {
        "format_version": "1.0",
        "metadata": {
            "title": p.stem,
            "source": "audio + text",
            "date": time.strftime("%Y-%m-%d"),
        },
        "segments": [{"id": f"{i:02d}", "text": t} for i, t in enumerate(phrases, 1)],
    }


def load_doc(path):
    """Читает .ss (JSON) или .txt и возвращает документ .ss (словарь)."""
    p = Path(path)
    if p.suffix.lower() == ".ss":
        try:
            data = json.loads(decode_text(p.read_bytes()))
        except Exception as e:
            raise ValueError(f"не удалось прочитать .ss: {e}") from None
        if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
            raise ValueError("файл .ss без списка segments")
        return data
    return doc_from_txt(p)


def doc_segments(doc):
    """Сегменты с непустым текстом (в порядке документа)."""
    return [seg for seg in (doc.get("segments") or [])
            if isinstance(seg, dict) and str(seg.get("text") or "").strip()]


def finalize_doc(base_doc, kept):
    """Собирает .ss-документ из выбранных фраз (kept: [{"seg", "t0", "t1"}]).

    Сегменты нумеруются заново (01…NN), в каждый пишется audio_time [t0, t1],
    в metadata — word_count и length_label.
    """
    doc = dict(base_doc or {})
    meta = dict(doc.get("metadata") or {})
    segs = []
    for i, k in enumerate(kept or [], 1):
        seg = dict(k["seg"])
        seg["id"] = f"{i:02d}"
        seg["audio_time"] = [round(float(k["t0"]), 3), round(float(k["t1"]), 3)]
        segs.append(seg)
    if not segs:
        raise ValueError("не выбрано ни одной фразы")
    doc["format_version"] = str(doc.get("format_version") or "1.0")
    doc["segments"] = segs
    words = count_words([str(s.get("text") or "") for s in segs])
    if words:
        meta["word_count"] = words
        meta["length_label"] = length_label(words)
    doc["metadata"] = meta
    return doc


# --------------------------------------------------------------------------
# Слова, подсчёт, похожесть
# --------------------------------------------------------------------------
_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def _tokens(text):
    """Слова текста: латиница/цифры (апостроф внутри), в нижнем регистре."""
    return _WORD_RE.findall(str(text or "").lower())


def count_words(texts):
    return sum(len(_tokens(t)) for t in texts or [])


def length_label(words):
    if not words or words <= 0:
        return ""
    if words <= LENGTH_LABEL_SHORT:
        return "short"
    if words <= LENGTH_LABEL_MEDIUM:
        return "medium"
    return "long"


# --------------------------------------------------------------------------
# Разбивка слов STT на фразы (когда готового текста нет)
# --------------------------------------------------------------------------
CHUNK_MIN = 4
CHUNK_TARGET = 16
CHUNK_MAX = 20
CHUNK_PAUSE = 0.7
CHUNK_MAX_AI = 22

_SENT_END_RE = re.compile(r"[.!?…][\"'»)\]]*$")
_COMMA_RE = re.compile(r"[,;:][\"'»)\]]*$")


def is_sentence_end(word):
    """Слово STT заканчивает предложение (. ! ? …)."""
    return bool(_SENT_END_RE.search(str((word or {}).get("text") or "").strip()))


def join_words(words, start, end):
    """Текст фразы из слов STT [start..end] (включительно)."""
    parts = [str(words[k].get("text") or "").strip() for k in range(start, end + 1)]
    s = " ".join(p for p in parts if p)
    s = re.sub(r"\s+([,.!?;:…%)])", r"\1", s)
    s = re.sub(r"([(])\s+", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def _gap_after(words, k):
    """Пауза после слова k (секунды; 0 у последнего слова)."""
    if k + 1 >= len(words):
        return 0.0
    try:
        return float(words[k + 1].get("start")) - float(words[k].get("end"))
    except (TypeError, ValueError):
        return 0.0


def _cut_by_len(s, e):
    out = []
    a = s
    while a <= e:
        b = min(e, a + CHUNK_TARGET - 1)
        out.append((a, b))
        a = b + 1
    return out


def _split_long(words, s, e):
    """Длинный кусок режем по запятым/паузам, иначе ровно по длине."""
    if e - s + 1 <= CHUNK_MAX:
        return [(s, e)]
    seams = set()
    for k in range(s, e):
        txt = str(words[k].get("text") or "").strip()
        if _COMMA_RE.search(txt) or _gap_after(words, k) > 0.35:
            seams.add(k)
    out = []
    a = s
    while e - a + 1 > CHUNK_MAX:
        limit = min(e - 1, a + CHUNK_TARGET - 1)
        cut = None
        for k in range(limit, a + CHUNK_MIN - 2, -1):
            if k in seams:
                cut = k
                break
        if cut is None:
            cut = limit
        out.append((a, cut))
        a = cut + 1
    if a <= e:
        out.append((a, e))
    return out


def _merge_short(spans):
    """Короткие огрызки (1–3 слова) приклеиваем к соседям, если не длиннее максимума."""
    merged = []
    i = 0
    while i < len(spans):
        s, e = spans[i]
        ln = e - s + 1
        if ln < CHUNK_MIN and i + 1 < len(spans):
            ne = spans[i + 1][1]
            if ne - s + 1 <= CHUNK_MAX:
                merged.append((s, ne))
                i += 2
                continue
        if ln < CHUNK_MIN and merged and e - merged[-1][0] + 1 <= CHUNK_MAX:
            merged[-1] = (merged[-1][0], e)
            i += 1
            continue
        merged.append((s, e))
        i += 1
    return merged


_DANGLE_WORDS = {
    "the", "a", "an", "my", "your", "his", "her", "its", "our", "their", "this", "these",
    "those", "of", "to", "in", "on", "at", "by", "for", "with", "from", "into", "about",
    "without", "before", "after", "during", "between", "through", "over", "under",
    "and", "but", "or", "so", "because", "if", "when", "while", "although", "though",
    "since", "unless", "until", "whereas", "whether", "that", "which", "who", "whom",
    "whose", "than", "as", "is", "are", "was", "were", "be", "been", "being", "have",
    "has", "had", "will", "would", "can", "could", "should", "may", "might", "must",
    "do", "does", "did",
}


def polish_chunks(words, chunks, max_len=CHUNK_MAX_AI):
    """Переносит служебное слово с конца фразы в начало следующей.

    Если фраза заканчивается на and/the/to/is… — это почти всегда плохой разрез;
    слово переезжает к следующей фразе (если та не станет длиннее max_len,
    а текущая не превратится в огрызок).
    """
    out = [[int(a), int(b)] for a, b in (chunks or [])]
    for k in range(len(out) - 1):
        while True:
            s, e = out[k]
            if e - s < 2:  # оставляем хотя бы 2 слова
                break
            w = str(words[e].get("text") or "").strip().lower()
            w = w.strip(".,!?;:\"'«»()")
            if w not in _DANGLE_WORDS:
                break
            ne = out[k + 1][1]
            if ne - e + 1 > max_len:
                break
            out[k][1] = e - 1
            out[k + 1][0] = e
    return [(a, b) for a, b in out]


def local_chunks(words):
    """Запасная разбивка слов STT на фразы без нейросети.

    Границы — конец предложения (. ! ? …) или пауза > CHUNK_PAUSE;
    длинные куски режутся по запятым/паузам/длине, короткие склеиваются.
    Возвращает [(start, end)] с 0-based индексами; слова покрыты по порядку.
    """
    n = len(words or [])
    if n == 0:
        return []
    spans = []
    a = 0
    for k in range(n):
        if k == n - 1 or is_sentence_end(words[k]) or _gap_after(words, k) > CHUNK_PAUSE:
            spans.append((a, k))
            a = k + 1
    out = []
    for s, e in spans:
        out.extend(_split_long(words, s, e))
    return polish_chunks(words, _merge_short(out))


def validate_chunks(raw, n):
    """Проверяет ответ DeepSeek {"chunks":[{"start":1,"end":9},…]}.

    Возвращает ([(start0, end0), …], None) или (None, "причина").
    """
    arr = None
    if isinstance(raw, dict):
        arr = raw.get("chunks")
        if arr is None:
            for wrap in ("phrases", "items", "result", "data"):
                if isinstance(raw.get(wrap), list):
                    arr = raw[wrap]
                    break
    elif isinstance(raw, list):
        arr = raw
    if not isinstance(arr, list) or not arr:
        return None, "в ответе нет списка chunks"
    out = []
    expect = 1
    for k, c in enumerate(arr, 1):
        if not isinstance(c, dict):
            return None, f"фрагмент {k} — не объект"
        try:
            a, b = int(c.get("start")), int(c.get("end"))
        except (TypeError, ValueError):
            return None, f"фрагмент {k}: start/end не числа"
        if a > b:
            a, b = b, a
        if a != expect:
            return None, f"фрагмент {k}: ожидалось начало {expect}, а пришло {a}"
        if b > n:
            return None, f"фрагмент {k}: конец {b} за пределами (всего слов {n})"
        if b - a + 1 > CHUNK_MAX_AI:
            return None, f"фрагмент {k}: слишком длинный ({b - a + 1} слов)"
        out.append((a - 1, b - 1))
        expect = b + 1
    if expect != n + 1:
        return None, f"покрыто слов {expect - 1} из {n}"
    if len(out) > max(1, n // 2):
        return None, f"слишком много фрагментов ({len(out)})"
    return out, None


def items_from_chunks(words, chunks):
    """items (как от align_phrases) и summary для фраз по диапазонам слов STT."""
    n = len(words or [])
    items = []
    for a, b in chunks or []:
        if n == 0:
            break
        a = max(0, min(int(a), n - 1))
        b = max(a, min(int(b), n - 1))
        try:
            t0 = min(float(words[k]["start"]) for k in range(a, b + 1))
            t1 = max(float(words[k]["end"]) for k in range(a, b + 1))
        except (KeyError, TypeError, ValueError):
            continue
        wlist = []
        for k in range(a, b + 1):
            try:
                wlist.append((str(words[k].get("text") or ""),
                              round(float(words[k]["start"]), 3),
                              round(float(words[k]["end"]), 3)))
            except (KeyError, TypeError, ValueError):
                continue
        items.append({
            "i": len(items), "text": join_words(words, a, b), "found": True,
            "t0": round(t0, 3), "t1": round(t1, 3), "conf": 1.0,
            "missing": [], "missing_count": 0, "extra": 0, "words": wlist,
        })
    summary = {"total": len(items), "found": len(items), "extra_total": 0}
    return items, summary


def _lev(a, b):
    """Расстояние Левенштейна (слова короткие, поэтому просто)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if not la or not lb:
        return la or lb
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i]
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[lb]


def word_similarity(a, b):
    """Похожесть слов 0…1 (1 — совпадают)."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    return 1.0 - _lev(a, b) / max(len(a), len(b))


# Стоимости шагов выравнивания: точное совпадение дешевле всего,
# похожее слово — почти совпадение, пропуск — среднее, «другое слово» — дорого.
_C_EXACT = 0.0
_C_SIMILAR = 0.35
_C_WEAK = 0.7
_C_MISMATCH = 1.05
_C_GAP = 0.8
SIM_GOOD = 0.66
SIM_WEAK = 0.45


def _pair_cost(a, b):
    if a == b:
        return _C_EXACT, 1.0
    la, lb = len(a), len(b)
    if abs(la - lb) > max(2, max(la, lb) // 2):
        return _C_MISMATCH, 0.0
    sim = 1.0 - _lev(a, b) / max(la, lb)
    if sim >= SIM_GOOD:
        return _C_SIMILAR, sim
    if sim >= SIM_WEAK:
        return _C_WEAK, sim
    return _C_MISMATCH, sim


def _align(ref, stt, cancel=None):
    """Выравнивает слова текста (ref) со словами речи (stt).

    Полоса вокруг пропорциональной диагонали: короткие уроки считаются полным
    проходом, длинные (тысячи слов) — быстро, за счёт ширины полосы.
    Возвращает список длины len(ref): (индекс слова в stt, похожесть) или None.
    """
    m, n = len(ref), len(stt)
    if not m or not n:
        return [None] * m
    inf = float("inf")
    band = max(80, int(0.2 * max(m, n)))
    if m * n <= 2_000_000:
        band = max(m, n)

    def rng(i):
        c = int(round(i * n / m))
        return max(0, c - band), min(n, c + band)

    cache = {}

    def cost_of(a, b):
        key = (a, b)
        res = cache.get(key)
        if res is None:
            res = _pair_cost(a, b)
            cache[key] = res
        return res

    # back[i][j - lo]: 0 — диагональ (пара), 1 — вверх (слово текста пропущено),
    # 2 — влево (лишнее слово речи)
    back = [None] * (m + 1)
    lo0, hi0 = rng(0)
    back[0] = bytearray([2] * (hi0 - lo0 + 1))
    prev_lo, prev_hi = lo0, hi0
    prev = [float(j) * _C_GAP for j in range(lo0, hi0 + 1)]
    cur_lo = cur_hi = 0
    cur = []
    for i in range(1, m + 1):
        if cancel is not None and (i & 63) == 0:
            _check_cancel(cancel)
        lo, hi = rng(i)
        arr = [inf] * (hi - lo + 1)
        bp = bytearray(hi - lo + 1)
        ri = ref[i - 1]
        for j in range(lo, hi + 1):
            best = inf
            move = 1
            if j == 0:
                arr[0 - lo] = float(i) * _C_GAP
                bp[0 - lo] = 1
                continue
            if prev_lo <= j <= prev_hi:
                v = prev[j - prev_lo] + _C_GAP
                if v < best:
                    best, move = v, 1
            if j > lo:
                v = arr[j - 1 - lo] + _C_GAP
                if v < best:
                    best, move = v, 2
            if prev_lo <= j - 1 <= prev_hi:
                c, _sim = cost_of(ri, stt[j - 1])
                v = prev[j - 1 - prev_lo] + c
                if v < best:
                    best, move = v, 0
            arr[j - lo] = best
            bp[j - lo] = move
        back[i] = bp
        prev_lo, prev_hi = lo, hi
        prev = arr
        cur_lo, cur_hi, cur = lo, hi, arr

    # Конец: лучший столбец последней строки + пропуск оставшихся слов речи
    best_j, best_v = cur_hi, inf
    for j in range(cur_lo, cur_hi + 1):
        v = cur[j - cur_lo] + (n - j) * _C_GAP
        if v < best_v:
            best_v, best_j = v, j

    out = [None] * m
    i, j = m, best_j
    while i > 0 and j >= 0:
        lo, hi = rng(i)
        if not (lo <= j <= hi):
            # из полосы не выходим на нормальных данных; на всякий случай — по диагонали
            if j > 0:
                out[i - 1] = (j - 1, word_similarity(ref[i - 1], stt[j - 1]))
            j -= 1
            i -= 1
            continue
        move = back[i][j - lo]
        if move == 0:
            out[i - 1] = (j - 1, word_similarity(ref[i - 1], stt[j - 1]))
            i -= 1
            j -= 1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    return out


def _phrase_words(toks, aligned, stt, t0, t1):
    """Слова фразы с таймингами для ленты под волной.

    aligned — по элементу на слово фразы: (индекс слова STT, похожесть) или None.
    Пропущенные слова получают время линейно между соседними найденными.
    Возвращает [(слово, start, end), …].
    """
    n = len(toks)
    if not n:
        return []
    starts = [None] * n
    ends = [None] * n
    show = list(toks)
    for k in range(n):
        m = aligned[k] if k < len(aligned) else None
        if m is None:
            continue
        try:
            a, b = float(stt[m[0]]["start"]), float(stt[m[0]]["end"])
        except (KeyError, TypeError, ValueError):
            continue
        starts[k], ends[k] = a, max(a, b)
        raw = str(stt[m[0]].get("raw") or "").strip()
        if raw:
            show[k] = raw
    known = [k for k in range(n) if starts[k] is not None]
    if not known:
        a = float(t0 or 0.0)
        b = float(t1 or 0.0)
        step = (b - a) / n if b > a else 0.0
        for k in range(n):
            starts[k] = a + step * k
            ends[k] = a + step * (k + 1)
    else:
        first, last = known[0], known[-1]
        for k in range(0, first):
            starts[k] = ends[k] = starts[first]
        for k in range(last + 1, n):
            starts[k] = ends[k] = ends[last]
        for idx in range(len(known) - 1):
            a_i, b_i = known[idx], known[idx + 1]
            missing_n = b_i - a_i - 1
            if missing_n <= 0:
                continue
            lo = ends[a_i]
            hi = max(lo, starts[b_i])
            for k in range(a_i + 1, b_i):
                pos = k - a_i - 1
                f0 = pos / missing_n
                f1 = (pos + 1) / missing_n
                starts[k] = lo + (hi - lo) * f0
                ends[k] = lo + (hi - lo) * f1
    return [(show[k], round(float(starts[k]), 3), round(float(ends[k]), 3)) for k in range(n)]


def align_phrases(phrases, stt_words, cancel=None):
    """Границы фраз по распознанным словам.

    phrases — тексты фраз; stt_words — [{"text", "start", "end"}].
    Возвращает (items, summary): items по фразе — i, text, found, t0, t1 (сырые
    границы по словам), conf (доля уверенно найденных слов 0…1), missing (слова
    текста, которых нет в речи), extra (лишних слов внутри фразы).
    """
    stt = []
    for w in stt_words or []:
        toks = _tokens(w.get("text") or "")
        if not toks:
            continue
        try:
            a, b = float(w.get("start")), float(w.get("end"))
        except (TypeError, ValueError):
            continue
        if b < a:
            a, b = b, a
        for t in toks:
            stt.append({"tok": t, "start": a, "end": b,
                        "raw": str(w.get("text") or "").strip()})

    phr_tokens = [_tokens(t) for t in phrases]
    ref = []
    for toks in phr_tokens:
        ref.extend(toks)

    matches = _align(ref, [s["tok"] for s in stt], cancel=cancel)

    items = []
    pos = 0
    used = 0
    for pi, text in enumerate(phrases):
        toks = phr_tokens[pi]
        matched = []
        missing = []
        aligned = []
        for k in range(pos, pos + len(toks)):
            m = matches[k] if k < len(matches) else None
            if m is None:
                missing.append(ref[k])
                aligned.append(None)
            else:
                matched.append(m)
                aligned.append(m)
        pos += len(toks)
        good = [j for j, sim in matched if sim >= SIM_GOOD]
        used += len(good)
        item = {"i": pi, "text": str(text), "found": bool(matched), "t0": None, "t1": None,
                "conf": 0.0, "missing": missing[:6], "missing_count": len(missing), "extra": 0}
        if matched:
            js = [j for j, _ in matched]
            item["t0"] = round(min(stt[j]["start"] for j in js), 3)
            item["t1"] = round(max(stt[j]["end"] for j in js), 3)
            total = max(1, len(toks))
            weak = len(matched) - len(good)
            item["conf"] = round(min(1.0, (len(good) + 0.35 * weak) / total), 2)
            item["extra"] = max(0, (max(js) - min(js) + 1) - len(good))
            item["words"] = _phrase_words(toks, aligned, stt, item["t0"], item["t1"])
        items.append(item)
    summary = {
        "total": len(phrases),
        "found": sum(1 for it in items if it["found"]),
        "extra_total": max(0, len(stt) - used),
    }
    return items, summary


# --------------------------------------------------------------------------
# Аудио: декодирование, громкость, уточнение границ, нарезка
# --------------------------------------------------------------------------
def decode_pcm(path, sr=ANALYSIS_SR):
    """Декодирует аудио в моно PCM s16le заданной частоты (для анализа)."""
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
         "-ar", str(sr), "-f", "s16le", "-"],
        capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if r.returncode != 0 or not r.stdout:
        tail = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("ffmpeg не смог прочитать аудио" + (": " + tail[-1] if tail else ""))
    return r.stdout


def rms_envelope(pcm, sr=ANALYSIS_SR, frame=FRAME_SEC):
    """Среднеквадратичная громкость по кадрам (0…1) — по ней ищем тишину."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    step = max(1, int(round(sr * frame)))
    out = []
    total = len(samples)
    for i in range(0, total, step):
        chunk = samples[i:i + step]
        if not chunk:
            break
        s = 0
        for x in chunk:
            s += x * x
        out.append(math.sqrt(s / len(chunk)) / 32768.0)
    return out


def _quietest(env, frame, lo, hi):
    """Время самого тихого кадра в окне [lo, hi] (секунды)."""
    lo = max(0.0, float(lo))
    hi = max(lo, float(hi))
    if not env:
        return lo
    a = max(0, min(len(env) - 1, int(lo / frame)))
    b = max(a, min(len(env) - 1, int(hi / frame)))
    best, best_v = a, env[a]
    for k in range(a + 1, b + 1):
        if env[k] < best_v:
            best, best_v = k, env[k]
    return best * frame


def split_text_at(text, pos):
    """Текст фразы, разрезанный по позиции курсора: (левая часть, правая часть)."""
    s = str(text or "")
    pos = max(0, min(int(pos), len(s)))
    return s[:pos].strip(), s[pos:].strip()


def split_phrase(it, left, right):
    """Две фразы из одной при делении текста на left | right.

    Границы — по таймингам слов (если есть), иначе пропорционально числу слов.
    Возвращает (item_left, item_right) или None, если делить нечего.
    """
    left = str(left or "").strip()
    right = str(right or "").strip()
    if not left or not right:
        return None
    t0, t1 = float(it["t0"]), float(it["t1"])
    words = list(it.get("words") or [])
    k = len(_tokens(left))
    if words and 0 < k < len(words):
        ts = float(words[k][1])
        wl, wr = words[:k], words[k:]
    else:
        total = max(1, len(_tokens(str(it.get("text") or ""))))
        frac = min(max(k, 1), max(1, total - 1)) / total
        ts = t0 + (t1 - t0) * frac
        wl, wr = [], []
        if words:
            wl = [w for w in words if float(w[1]) < ts]
            wr = [w for w in words if float(w[1]) >= ts]
    ts = round(max(t0 + 0.05, min(t1 - 0.05, ts)), 3)

    def part(text, a, b, wlist):
        base = {"i": it.get("i", 0), "text": text, "found": bool(it.get("found")),
                "t0": round(a, 3), "t1": round(b, 3),
                "conf": float(it.get("conf") or 0.0) if it.get("found") else 0.0,
                "missing": [], "missing_count": 0, "extra": 0,
                "on": bool(it.get("on", True)), "words": wlist}
        base["auto"] = {"t0": base["t0"], "t1": base["t1"], "on": base["on"]}
        return base

    return part(left, t0, ts, wl), part(right, ts, t1, wr)


def merge_phrase_items(a, b):
    """Одна фраза из двух соседних: тексты склеиваются, границы — общий диапазон."""
    def ok(x):
        return x.get("t0") is not None and x.get("t1") is not None
    if ok(a) and ok(b):
        t0 = min(float(a["t0"]), float(b["t0"]))
        t1 = max(float(a["t1"]), float(b["t1"]))
    elif ok(a):
        t0, t1 = float(a["t0"]), float(a["t1"])
    elif ok(b):
        t0, t1 = float(b["t0"]), float(b["t1"])
    else:
        t0 = t1 = None
    text = (str(a.get("text") or "").strip() + " " + str(b.get("text") or "").strip()).strip()
    found = bool(a.get("found") or b.get("found"))
    conf = (min(float(a.get("conf") or 0.0), float(b.get("conf") or 0.0))
            if a.get("found") and b.get("found") else 0.0)
    it = {"i": a.get("i", 0), "text": text, "found": found,
          "t0": round(t0, 3) if t0 is not None else None,
          "t1": round(t1, 3) if t1 is not None else None,
          "conf": conf,
          "missing": (list(a.get("missing") or []) + list(b.get("missing") or []))[:6],
          "missing_count": int(a.get("missing_count") or 0) + int(b.get("missing_count") or 0),
          "extra": int(a.get("extra") or 0) + int(b.get("extra") or 0),
          "on": bool(a.get("on") or b.get("on")),
          "words": list(a.get("words") or []) + list(b.get("words") or [])}
    if t0 is not None:
        it["auto"] = {"t0": it["t0"], "t1": it["t1"], "on": it["on"]}
    return it


def refine_times(items, env, frame=FRAME_SEC, duration=None,
                 pad_start=PAD_START, pad_end=PAD_END):
    """Уточняет границы найденных фраз по тишине (огибающей громкости).

    items — результат align_phrases (t0/t1 обновляются на месте).
    """
    total_dur = float(duration) if duration is not None else len(env) * frame
    prev_end = 0.0
    for k, it in enumerate(items):
        if not it.get("found"):
            continue
        w0, w1 = float(it["t0"]), float(it["t1"])
        next_start = total_dur
        for nxt in items[k + 1:]:
            if nxt.get("found"):
                next_start = min(total_dur, float(nxt["t0"]))
                break
        lo_limit = max(0.0, prev_end + 0.02)
        hi_limit = max(lo_limit, next_start - 0.02)
        # Начало: тишина чуть раньше первого слова, не залезая на предыдущую фразу
        s = max(lo_limit, w0 - pad_start)
        if s <= w0:
            win_lo, win_hi = max(lo_limit, s - 0.12), min(w0, s + 0.12)
        else:
            win_lo = win_hi = lo_limit
        t0 = _quietest(env, frame, win_lo, max(win_lo, win_hi))
        # Конец: тишина чуть позже последнего слова, не залезая на следующую фразу
        e = min(hi_limit, w1 + pad_end)
        win_lo, win_hi = max(w1, e - 0.15), min(hi_limit, e + 0.15)
        if win_hi < win_lo:
            win_lo = win_hi = min(hi_limit, max(w1, e))
        t1 = _quietest(env, frame, win_lo, max(win_lo, win_hi))
        t0 = max(0.0, t0)
        t1 = min(max(t1, t0 + MIN_PHRASE_SEC), max(t0 + 0.05, hi_limit))
        if total_dur > 0:
            t1 = min(t1, total_dur)
            t0 = min(t0, max(0.0, total_dur - 0.05))
        it["t0"], it["t1"] = round(t0, 3), round(t1, 3)
        prev_end = t1
    return items


def cut_phrase(src_audio, t0, t1, out_wav, fade_in=FADE_IN, fade_out=FADE_OUT):
    """Вырезает фразу [t0, t1] из оригинала в WAV 44.1 кГц моно с короткими фейдами."""
    a = max(0.0, float(t0))
    b = max(a + 0.05, float(t1))
    dur = b - a
    fi = min(fade_in, dur / 4.0)
    fo = min(fade_out, dur / 4.0)
    af = (f"afade=t=in:st=0:d={fi:.3f},"
          f"afade=t=out:st={max(0.0, dur - fo):.3f}:d={fo:.3f}")
    core.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{dur:.3f}",
              "-i", str(src_audio), "-vn", "-ac", "1", "-ar", str(core.SR),
              "-af", af, "-c:a", "pcm_s16le", str(out_wav)])


def cut_audio(src, t0, t1, out_path, bitrate="160k"):
    """Вырезает фрагмент [t0, t1] из аудио/видео в отдельный mp3 44.1 кГц моно.

    Это рабочий файл для «Урок из аудио и текста»: дальше все тайминги
    считаются от его начала.
    """
    a = max(0.0, float(t0))
    b = max(a + 0.05, float(t1))
    dur = b - a
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    try:
        core.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{dur:.3f}",
                  "-i", str(src), "-vn", "-ac", "1", "-ar", "44100",
                  "-c:a", "libmp3lame", "-b:a", bitrate, "-f", "mp3", str(tmp)])
        os.replace(tmp, out_path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# --------------------------------------------------------------------------
# Распознавание речи (ElevenLabs Scribe → Groq Whisper)
# --------------------------------------------------------------------------
def _multipart(fields, file_path, filename="audio.mp3", mime="audio/mpeg"):
    boundary = "----ssimport" + uuid.uuid4().hex
    parts = []
    for k, v in fields:
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                      f"{v}\r\n").encode("utf-8"))
    parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                  f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode("utf-8"))
    parts.append(Path(file_path).read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _post_multipart(url, headers, fields, file_path, timeout=600):
    body, ctype = _multipart(fields, file_path)
    hdrs = dict(headers)
    hdrs["Content-Type"] = ctype
    hdrs.setdefault("Accept", "application/json")
    hdrs.setdefault("User-Agent", "ShadowingStudio/1.0")
    req = urllib.request.Request(url, data=body, method="POST", headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            raw = e.read().decode("utf-8", "replace")
            info = json.loads(raw)
            d = info.get("detail") if isinstance(info, dict) else None
            if isinstance(d, dict):
                detail = str(d.get("message") or d.get("code") or "")
            elif isinstance(d, list) and d and isinstance(d[0], dict):
                detail = str(d[0].get("msg") or "")
            elif isinstance(d, str):
                detail = d
            if not detail:
                detail = raw.strip()[:200]
        except Exception:
            detail = ""
        raise SttError(f"HTTP {e.code}" + (f": {detail}" if detail else ""), code=e.code) from None
    except urllib.error.URLError as e:
        raise SttError(f"нет связи ({getattr(e, 'reason', e)})") from None
    except Exception as e:
        raise SttError(str(e)) from None


def _words_from_list(items, text_key):
    out = []
    for w in items or []:
        if not isinstance(w, dict):
            continue
        text = str(w.get(text_key) or "").strip()
        if not text:
            continue
        try:
            a, b = float(w.get("start")), float(w.get("end"))
        except (TypeError, ValueError):
            continue
        if b < a:
            a, b = b, a
        out.append({"text": text, "start": a, "end": b})
    return out


def stt_elevenlabs(api_key, audio_mp3, timeout=600):
    """Слова с таймингами через ElevenLabs Scribe (модели v3 → v2)."""
    data = None
    last = None
    for model in ELEVEN_STT_MODELS:
        try:
            data = _post_multipart(
                "https://api.elevenlabs.io/v1/speech-to-text",
                {"xi-api-key": api_key},
                [("model_id", model), ("timestamps_granularity", "word")],
                audio_mp3, timeout=timeout)
            break
        except SttError as e:
            last = e
            if e.code in (401, 402, 429) or e.code is None:
                raise
            continue
    if data is None:
        raise last or SttError("ElevenLabs Scribe недоступен")
    words = []
    for w in data.get("words") or []:
        if not isinstance(w, dict):
            continue
        # type: "word" | "spacing" — нужны только слова
        if str(w.get("type") or "word").lower() != "word":
            continue
        words.extend(_words_from_list([w], "text"))
    return words


def stt_groq(api_key, audio_mp3, timeout=600):
    """Слова с таймингами через Groq Whisper (verbose_json, word timestamps)."""
    data = _post_multipart(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        {"Authorization": "Bearer " + api_key},
        [("model", GROQ_STT_MODEL), ("response_format", "verbose_json"),
         ("timestamp_granularities[]", "word"), ("temperature", "0")],
        audio_mp3, timeout=timeout)
    words = _words_from_list(data.get("words"), "word")
    if not words:
        # запасной путь: сегменты, если слова не пришли
        for seg in data.get("segments") or []:
            if isinstance(seg, dict) and str(seg.get("text") or "").strip():
                try:
                    for t in str(seg["text"]).split():
                        words.append({"text": t, "start": float(seg.get("start") or 0),
                                      "end": float(seg.get("end") or 0)})
                except (TypeError, ValueError):
                    continue
    return words


def _to_stt_audio(src, dst_mp3):
    """Маленький mp3 16 кГц моно для отправки в STT (файл до 5 ГБ у Scribe,
    у Groq лимит размера меньше — поэтому пережимаем)."""
    core.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1",
              "-ar", str(STT_SR), "-c:a", "libmp3lame", "-b:a", STT_BITRATE, str(dst_mp3)])


def _split_stt_audio(mp3, total, env, tmp):
    """Режет длинное аудио на части по тишине (стык — тихий кадр рядом с меткой)."""
    marks = [0.0]
    t = STT_CHUNK_SEC
    while t < total - 60:
        quiet = _quietest(env, FRAME_SEC, max(0.0, t - STT_CHUNK_SEARCH),
                          min(total, t + STT_CHUNK_SEARCH))
        if quiet - marks[-1] > 60:
            marks.append(quiet)
        t += STT_CHUNK_SEC
    marks.append(total)
    parts = []
    for i in range(len(marks) - 1):
        a, b = marks[i], marks[i + 1]
        if b - a < 1.0:
            continue
        part = Path(tmp) / f"stt_{i}.mp3"
        core.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}",
                  "-i", str(mp3), "-c:a", "libmp3lame", "-b:a", STT_BITRATE, str(part)])
        parts.append((part, a, b - a))
    return parts or [(mp3, 0.0, total)]


def _stt_err_text(name, e):
    code = getattr(e, "code", None)
    if code == 401:
        return f"{name}: ключ отклонён (401)"
    if code == 402:
        return f"{name}: закончился бесплатный лимит (402)"
    if code == 429:
        return f"{name}: слишком много запросов (429)"
    if code is None and "нет связи" in str(e):
        return f"{name}: нет связи — проверьте интернет или VPN"
    return f"{name}: {e}"


_NET_ERR_RE = re.compile(
    r"нет связи|ssl|eof|timed out|timeout|connection|reset|remote end closed|handshake|aborted",
    re.I)


def _is_net_err(e):
    """Сетевой ли это обрыв (TLS, таймаут, соединение) — его есть смысл повторить."""
    return getattr(e, "code", None) is None and bool(_NET_ERR_RE.search(str(e)))


def _stt_call(call, part, cancel, say=None, provider="", tries=3):
    """Запрос к STT с повтором при сетевых обрывах (пауза 2 с, затем 4 с)."""
    delay = 2.0
    for attempt in range(1, tries + 1):
        _check_cancel(cancel)
        try:
            return call(part)
        except SttError as e:
            if attempt >= tries or not _is_net_err(e):
                raise
            if say:
                say(f"{provider}: связь прервалась — повторяю ({attempt + 1} из {tries})…")
            if cancel is not None:
                if cancel.wait(delay):
                    raise CancelledError() from None
            else:
                time.sleep(delay)
            delay *= 2
    raise SttError("распознавание не удалось")


def transcribe_words(audio_path, eleven_key="", groq_key="", progress=None, cancel=None):
    """Слова речи с таймингами: ElevenLabs Scribe (если есть ключ), иначе Groq Whisper.

    Возвращает (words, provider), words — [{"text", "start", "end"}].
    """
    def say(msg):
        if progress:
            progress(msg)

    if not eleven_key and not groq_key:
        raise SttError("нужен ключ ElevenLabs или Groq — распознавать речь нечем")
    providers = []
    if eleven_key:
        providers.append(("ElevenLabs Scribe", lambda mp3: stt_elevenlabs(eleven_key, mp3)))
    if groq_key:
        providers.append(("Groq Whisper", lambda mp3: stt_groq(groq_key, mp3)))

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mp3 = tmp / "stt.mp3"
        say("Готовлю аудио для распознавания…")
        try:
            _to_stt_audio(audio_path, mp3)
            total = core.duration(mp3)
        except Exception as e:
            raise SttError(f"не удалось прочитать аудио ({e})") from None
        if total > STT_CHUNK_SEC:
            say("Длинное аудио — нарезаю на части для распознавания…")
            env = rms_envelope(decode_pcm(mp3))
            parts = _split_stt_audio(mp3, total, env, tmp)
        else:
            parts = [(mp3, 0.0, total)]

        errors = []
        for name, call in providers:
            _check_cancel(cancel)
            words = []
            try:
                for k, (part, offset, _length) in enumerate(parts):
                    _check_cancel(cancel)
                    if len(parts) > 1:
                        say(f"Распознаю речь ({name}): часть {k + 1} из {len(parts)}…")
                    else:
                        say(f"Распознаю речь ({name})…")
                    part_words = _stt_call(call, part, cancel, say=say, provider=name)
                    for w in part_words:
                        w2 = dict(w)
                        w2["start"] = float(w.get("start", 0.0)) + offset
                        w2["end"] = float(w.get("end", 0.0)) + offset
                        words.append(w2)
                if not words:
                    raise SttError("речь не распознана (пустой ответ)")
                return words, name
            except CancelledError:
                raise
            except Exception as e:
                errors.append(_stt_err_text(name, e))
                continue
        raise SttError("Не удалось распознать речь — " + " · ".join(errors))
