#!/usr/bin/env python3
"""Плеер для shadowing-аудио: звук + крупная текущая фраза.

* Тайминги фраз берутся из <имя>.timeline.json (его пишет программа при создании аудио).
  Для старых mp3 без такого файла тайминги восстанавливаются по паузам в звуке.
* Звук: mp3 декодируется ffmpeg в память и играется через sounddevice; скорость меняется
  фильтром atempo (высота голоса не меняется).
"""
import bisect
import json
import math
import queue
import re
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

SR = 44100
SPEEDS = [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EPS = 0.005


# --------------------------------------------------------------------------
# Тайминги
# --------------------------------------------------------------------------
def timeline_path(mp3):
    p = Path(mp3)
    return p.with_name(p.stem + ".timeline.json")


def load_timeline(mp3):
    try:
        data = json.loads(timeline_path(mp3).read_text(encoding="utf-8"))
        texts, entries = data["texts"], data["entries"]
        if not texts or not entries:
            return None
        for e in entries:
            float(e["t0"]), float(e["t2"])
            if not 0 <= int(e["i"]) < len(texts):
                return None
        return data
    except Exception:
        return None


def _probe_duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    return float(r.stdout.strip())


def _detect_silences(mp3, min_d=0.6):
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp3), "-af",
         f"silencedetect=noise=-45dB:d={min_d}", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    out, cur = [], None
    for line in r.stderr.splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m:
            cur = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end:\s*([\d.]+)", line)
        if m and cur is not None:
            out.append((cur, float(m.group(1))))
            cur = None
    if cur is not None:
        out.append((cur, None))
    return out


def reconstruct_timeline(mp3, chunks):
    n = len(chunks)
    if n == 0:
        raise ValueError("нет текста отрывков")
    dur = _probe_duration(mp3)
    sil = [(s, dur if e is None else e) for s, e in _detect_silences(mp3)]
    for thr in (1.5, 1.2, 1.0, 0.85, 0.7, 0.6):
        segs, seg_start = [], 0.0
        for s, e in sil:
            if e - s < thr:
                continue
            if s - seg_start > 0.25:
                segs.append((seg_start, s))
            seg_start = e
        if dur - seg_start > 0.25:
            segs.append((seg_start, dur))
        if segs and len(segs) % n == 0 and 1 <= len(segs) // n <= 10:
            reps = len(segs) // n
            entries = []
            for k, (a, b) in enumerate(segs):
                nxt = segs[k + 1][0] if k + 1 < len(segs) else dur
                entries.append({"i": k // reps, "rep": k % reps + 1,
                                "t0": 0.0 if k == 0 else round(a, 3), "t1": round(b, 3), "t2": round(nxt, 3)})
            return {"version": 1, "reconstructed": True, "duration": dur, "texts": list(chunks), 
                    "ipa": {}, "translation": {}, "notes": {}, "entries": entries}
    raise RuntimeError("не удалось сопоставить звук с текстом. Создайте аудио заново (галочка "
                       "«Перезаписывать готовые mp3») — тогда плеер получит точные тайминги.")


# --------------------------------------------------------------------------
# Движок (без интерфейса)
# --------------------------------------------------------------------------
class PlayerCore:
    def __init__(self, mp3, timeline):
        self.mp3 = str(mp3)
        self.entries = timeline["entries"]
        self.texts = timeline["texts"]
        self.ipa = timeline.get("ipa") or {}
        self.wipa = {k: norm_wipa(v) for k, v in (timeline.get("wiktionary_ipa") or {}).items()}
        self.translation = timeline.get("translation") or {}
        self.notes = timeline.get("notes") or {}
        self.t0s = [float(e["t0"]) for e in self.entries]
        self.reps = max(int(e["rep"]) for e in self.entries)
        self.first_of = {}
        for k, e in enumerate(self.entries):
            self.first_of.setdefault(int(e["i"]), k)
        self.total = float(timeline.get("duration") or self.entries[-1]["t2"])
        self.speed = 1.0
        self.pcm = b""
        self.pos = 0
        self.playing = False
        self.finished = False
        self.lock = threading.Lock()

    def render(self, speed):
        cmd = ["ffmpeg", "-v", "error", "-i", self.mp3]
        if abs(speed - 1.0) > 1e-6:
            cmd += ["-filter:a", f"atempo={speed:.4f}"]
        cmd += ["-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
        r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        if r.returncode != 0 or not r.stdout:
            raise RuntimeError("ffmpeg не смог прочитать звук: " + r.stderr.decode("utf-8", "replace")[-200:])
        return r.stdout[: len(r.stdout) // 2 * 2]

    def load(self, speed=1.0):
        pcm = self.render(speed)
        with self.lock:
            self.speed, self.pcm, self.pos = float(speed), pcm, 0

    def set_speed(self, speed):
        speed = float(speed)
        pcm = self.render(speed)
        with self.lock:
            t = self.pos / SR * self.speed
            self.speed, self.pcm = speed, pcm
            self.pos = min(int(t / speed * SR), len(pcm) // 2)
            self.finished = False

    def fill(self, nbytes):
        with self.lock:
            if not self.playing or not self.pcm:
                return bytes(nbytes)
            a = self.pos * 2
            chunk = self.pcm[a:a + nbytes]
            self.pos += len(chunk) // 2
            if self.pos * 2 >= len(self.pcm):
                self.playing, self.finished = False, True
        if len(chunk) < nbytes:
            chunk += bytes(nbytes - len(chunk))
        return chunk

    def t_orig(self):
        return min(self.total, self.pos / SR * self.speed)

    def seek_orig(self, t):
        with self.lock:
            self.pos = max(0, min(len(self.pcm) // 2, int(math.ceil(max(0.0, t) / self.speed * SR))))
            self.finished = False

    def state(self):
        t = self.t_orig()
        k = max(0, bisect.bisect_right(self.t0s, t + EPS) - 1)
        e = self.entries[k]
        t1 = e.get("t1")
        seg_id = str(int(e["i"]) + 1).zfill(2)
        return {
            "k": k, "i": int(e["i"]), "rep": int(e["rep"]), "reps": self.reps, "n": len(self.texts),
            "text": self.texts[int(e["i"])],
            "ipa": self.ipa.get(seg_id, ""),
            "wipa": self.wipa.get(seg_id, ""),
            "translation": self.translation.get(seg_id, ""),
            "note": self.notes.get(seg_id, ""),
            "t": t, "total": self.total, "t0": float(e["t0"]),
            "voiced": None if t1 is None else t < float(t1)
        }

    def seek_chunk(self, i):
        i = max(0, min(i, len(self.texts) - 1))
        k = self.first_of.get(i)
        if k is not None:
            self.seek_orig(self.t0s[k] + EPS)

    def next_chunk(self):
        self.seek_chunk(self.state()["i"] + 1)

    def prev_chunk(self):
        s = self.state()
        again = s["rep"] > 1 or (s["t"] - s["t0"]) > 1.5
        self.seek_chunk(s["i"] if again else s["i"] - 1)

    def to_start(self):
        self.seek_orig(0.0)


# --------------------------------------------------------------------------
# Иконки
# --------------------------------------------------------------------------
def draw_icon(c, kind, cx, cy, color):
    def tri_l(x0, h, w):
        return [x0, cy, x0 + w, cy - h, x0 + w, cy + h]

    def tri_r(x0, h, w):
        return [x0, cy, x0 - w, cy - h, x0 - w, cy + h]

    def poly(pts):
        c.create_polygon(pts, fill=color, outline=color, width=2, joinstyle="round")

    def rect(x0, y0, x1, y1):
        c.create_rectangle(x0, y0, x1, y1, fill=color, outline=color, width=2)

    if kind == "play":
        poly(tri_r(cx + 11, 12, 21))
    elif kind == "pause":
        rect(cx - 10, cy - 11, cx - 4, cy + 11)
        rect(cx + 4, cy - 11, cx + 10, cy + 11)
    elif kind == "back":
        poly(tri_l(cx - 13, 10, 13))
        poly(tri_l(cx, 10, 13))
    elif kind == "fwd":
        poly(tri_r(cx + 13, 10, 13))
        poly(tri_r(cx, 10, 13))
    elif kind == "start":
        rect(cx - 12, cy - 11, cx - 9, cy + 11)
        poly(tri_l(cx - 8, 11, 20))


class IconButton(tk.Canvas):
    def __init__(self, master, kind, command, pal, hint, on_hint, size=60):
        super().__init__(master, width=size, height=size, bg=pal["app"], highlightthickness=1,
                         highlightbackground=pal["app"], highlightcolor=pal["accent"],
                         bd=0, cursor="hand2", takefocus=1)
        self._kind, self._cmd, self._pal, self._hint, self._on_hint, self._sz = kind, command, pal, hint, on_hint, size
        self._active = self._hover = self._down = False
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Return>", self._key_click)
        self.bind("<space>", self._key_click)
        self._draw()

    def _key_click(self, _e=None):
        self._cmd()
        return "break"

    def set_active(self, v):
        v = bool(v)
        if v != self._active:
            self._active = v
            self._draw()

    def _draw(self):
        p = self._pal
        self.configure(bg=p["app"], highlightbackground=p["app"], highlightcolor=p["accent"])
        self.delete("all")
        if self._active:
            bg, fg = (p["accent_h"] if self._hover else p["accent"]), p["white"]
        else:
            bg = p["btn_d"] if self._down else p["btn_h"] if self._hover else p["btn"]
            fg = p["text"]
        self.create_oval(2, 2, self._sz - 2, self._sz - 2, fill=bg, outline="")
        draw_icon(self, self._kind, self._sz / 2, self._sz / 2, fg)

    def _enter(self, _e):
        self._hover = True
        self._on_hint(self._hint)
        self._draw()

    def _leave(self, _e):
        self._hover = self._down = False
        self._on_hint("")
        self._draw()

    def _press(self, _e):
        self._down = True
        self._draw()

    def _release(self, e):
        was = self._down
        self._down = False
        self._draw()
        if was and 0 <= e.x <= self._sz and 0 <= e.y <= self._sz:
            self._cmd()


# --------------------------------------------------------------------------
# Окно плеера
# --------------------------------------------------------------------------
def norm_wipa(s):
    """Убирает внутренние слэши, оставляя одну пару вокруг всей фразы."""
    inner = re.sub(r"\s+", " ", re.sub(r"/+", " ", str(s or ""))).strip()
    return f"/{inner}/" if inner else ""


def fmt_time(t):
    t = max(0, int(t))
    return f"{t // 60:02d}:{t % 60:02d}"


class PlayerWindow(tk.Toplevel):
    FONT = "Segoe UI Semibold"
    _open = []

    def __init__(self, master, mp3, label, pal, settings, save_cb, chunks_cb):
        super().__init__(master)
        self.p = pal
        self.settings = settings
        self.save_cb = save_cb
        self.chunks_cb = chunks_cb
        self.mp3 = str(mp3)
        self.label_text = label
        self.core = None
        self.stream = None
        self.closed = False
        self.q = queue.Queue()
        self.last_k = None
        self.last_cap = None
        self._last_bar = None
        self._themed = []
        self.show_ipa = tk.BooleanVar(value=bool(settings.get("player_show_ipa", False)))
        self.show_wipa = tk.BooleanVar(value=bool(settings.get("player_show_wipa", False)))
        self.show_trans = tk.BooleanVar(value=bool(settings.get("player_show_trans", False)))
        self.show_notes = tk.BooleanVar(value=bool(settings.get("player_show_notes", False)))
        
        try:
            self.font_size = max(16, min(80, int(settings.get("player_font", 30))))
        except (TypeError, ValueError):
            self.font_size = 30
        try:
            self.start_speed = float(settings.get("player_speed", 1.0))
        except (TypeError, ValueError):
            self.start_speed = 1.0
        if not 0.5 <= self.start_speed <= 2.0:
            self.start_speed = 1.0

        self.title(f"Плеер — {label}")
        self.configure(bg=pal["app"])
        self.geometry("940x660")
        self.minsize(700, 520)
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        for key, fn in (("<space>", self.toggle), ("<Left>", self.prev_phrase),
                        ("<Right>", self.next_phrase), ("<Home>", self.to_start)):
            self.bind(key, self._key(fn))
        threading.Thread(target=self._load, daemon=True).start()
        self.after(40, self._tick)
        PlayerWindow._open.append(self)

    def _reg(self, w, **mapping):
        self._themed.append((w, mapping))
        return w

    def _build(self):
        p = self.p

        self._reg(tk.Label(self, text=self.label_text, anchor="w", bd=0,
                           bg=p["app"], fg=p["muted"], font=("Segoe UI", 10)),
                  bg="app", fg="muted").pack(side="top", fill="x", padx=24, pady=(16, 0))

        self.hint = self._reg(tk.Label(self, text=" ", bg=p["app"], fg=p["muted"], font=("Segoe UI", 9)),
                              bg="app", fg="muted")
        self.hint.pack(side="bottom", pady=(0, 10))

        sets = self._reg(tk.Frame(self, bg=p["app"], bd=0), bg="app")
        sets.pack(side="bottom", fill="x", padx=24, pady=(8, 4))
        self._reg(tk.Label(sets, text="Размер текста", anchor="w", bd=0,
                           bg=p["app"], fg=p["muted"], font=("Segoe UI", 10)),
                  bg="app", fg="muted").pack(side="left")
        self.fs_lbl = self._reg(tk.Label(sets, text=str(self.font_size), width=3, anchor="w", bd=0,
                                         bg=p["app"], fg=p["text"], font=("Segoe UI Semibold", 10)),
                                bg="app", fg="text")
        scale = ttk.Scale(sets, from_=16, to=80, orient="horizontal", length=220, command=self._on_font)
        scale.set(self.font_size)
        scale.bind("<ButtonRelease-1>", self._font_released)
        scale.pack(side="left", padx=(10, 6))
        self.fs_lbl.pack(side="left")

        self.ipa_cb = self._reg(tk.Checkbutton(sets, text="IPA", variable=self.show_ipa,
                                               command=self._on_toggle,
                                               bg=p["app"], fg=p["muted"], selectcolor=p["app"],
                                               activebackground=p["app"], activeforeground=p["text"],
                                               font=("Segoe UI", 10)),
                                bg="app", fg="muted", selectcolor="app", activebackground="app",
                                activeforeground="text")
        self.ipa_cb.pack(side="left", padx=(16, 0))

        self.wipa_cb = self._reg(tk.Checkbutton(sets, text="Wiktionary", variable=self.show_wipa,
                                                command=self._on_toggle,
                                                bg=p["app"], fg=p["muted"], selectcolor=p["app"],
                                                activebackground=p["app"], activeforeground=p["text"],
                                                font=("Segoe UI", 10)),
                                 bg="app", fg="muted", selectcolor="app", activebackground="app",
                                 activeforeground="text")
        self.wipa_cb.pack(side="left", padx=(10, 0))
        
        self.trans_cb = self._reg(tk.Checkbutton(sets, text="Перевод", variable=self.show_trans,
                                               command=self._on_toggle,
                                               bg=p["app"], fg=p["muted"], selectcolor=p["app"],
                                               activebackground=p["app"], activeforeground=p["text"],
                                               font=("Segoe UI", 10)),
                                bg="app", fg="muted", selectcolor="app", activebackground="app",
                                activeforeground="text")
        self.trans_cb.pack(side="left", padx=(10, 0))

        self.notes_cb = self._reg(tk.Checkbutton(sets, text="Заметки", variable=self.show_notes,
                                               command=self._on_toggle,
                                               bg=p["app"], fg=p["muted"], selectcolor=p["app"],
                                               activebackground=p["app"], activeforeground=p["text"],
                                               font=("Segoe UI", 10)),
                                bg="app", fg="muted", selectcolor="app", activebackground="app",
                                activeforeground="text")
        self.notes_cb.pack(side="left", padx=(10, 0))

        self.speed_var = tk.StringVar(value=self._speed_text(self.start_speed))
        self.speed_cb = ttk.Combobox(sets, values=[self._speed_text(s) for s in SPEEDS], state="readonly",
                                     width=7, textvariable=self.speed_var)
        self.speed_cb.bind("<<ComboboxSelected>>", self._on_speed)
        self.speed_cb.pack(side="right")
        self._reg(tk.Label(sets, text="Скорость", anchor="w", bd=0,
                           bg=p["app"], fg=p["muted"], font=("Segoe UI", 10)),
                  bg="app", fg="muted").pack(side="right", padx=(0, 10))

        ctr = self._reg(tk.Frame(self, bg=p["app"], bd=0), bg="app")
        ctr.pack(side="bottom", pady=(8, 6))
        self.btn_back = IconButton(ctr, "back", self.prev_phrase, p, "Фраза назад  (←)", self._set_hint)
        self.btn_play = IconButton(ctr, "play", self.play, p, "Воспроизвести  (пробел)", self._set_hint)
        self.btn_pause = IconButton(ctr, "pause", self.pause, p, "Пауза  (пробел)", self._set_hint)
        self.btn_fwd = IconButton(ctr, "fwd", self.next_phrase, p, "Фраза вперёд  (→)", self._set_hint)
        self.btn_start = IconButton(ctr, "start", self.to_start, p, "В начало  (Home)", self._set_hint)
        for b in (self.btn_back, self.btn_play, self.btn_pause, self.btn_fwd, self.btn_start):
            b.pack(side="left", padx=9)

        prog = self._reg(tk.Frame(self, bg=p["app"], bd=0), bg="app")
        prog.pack(side="bottom", fill="x", padx=24, pady=(6, 0))
        self.bar = self._reg(tk.Canvas(prog, height=10, bg=p["app"], highlightthickness=0, bd=0,
                                       cursor="hand2"),
                             bg="app")
        self.bar.pack(fill="x")
        self.bar.bind("<Button-1>", self._bar_click)
        self.time_lbl = self._reg(tk.Label(prog, text="00:00 / 00:00", anchor="e", bd=0,
                                            bg=p["app"], fg=p["muted"], font=("Segoe UI", 10)),
                                   bg="app", fg="muted")
        self.time_lbl.pack(fill="x", pady=(2, 0))

        body = self._reg(tk.Frame(self, bd=0, highlightthickness=1,
                                  bg=p["panel"], highlightbackground=p["border"], highlightcolor=p["border"]),
                         bg="panel", highlightbackground="border", highlightcolor="border")
        body.pack(side="top", fill="both", expand=True, padx=24, pady=(10, 8))
        self.cap = self._reg(tk.Label(body, text="", bd=0, bg=p["panel"], fg=p["muted"], font=("Segoe UI", 10)),
                             bg="panel", fg="muted")
        self.cap.pack(side="bottom", pady=(0, 14))
        
        self.txt = self._reg(tk.Label(body, text="Загрузка…", bd=0, justify="center",
                                       bg=p["panel"], fg=p["text"], font=(self.FONT, self.font_size),
                                       wraplength=600),
                             bg="panel", fg="text")
        self.txt.pack(expand=True, padx=30)
        
        self.ipa_lbl = self._reg(tk.Label(body, text="", bd=0, justify="center",
                                          bg=p["panel"], fg=p["accent_h"],
                                          font=("Segoe UI", max(12, self.font_size - 8))),
                                 bg="panel", fg="accent_h")

        self.wipa_lbl = self._reg(tk.Label(body, text="", bd=0, justify="center",
                                           bg=p["panel"], fg="#20c997",
                                           font=("Segoe UI", max(12, self.font_size - 8))),
                                  bg="panel")
        
        self.trans_lbl = self._reg(tk.Label(body, text="", bd=0, justify="center",
                                            bg=p["panel"], fg=p["muted"],
                                            font=("Segoe UI", max(12, self.font_size - 6))),
                                   bg="panel", fg="muted")
        
        self.notes_lbl = self._reg(tk.Label(body, text="", bd=0, justify="center",
                                            bg=p["panel"], fg=p["muted"],
                                            font=("Segoe UI", max(10, self.font_size - 12))),
                                   bg="panel", fg="muted")
        
        body.bind("<Configure>", self._on_body_resize)

    def _on_body_resize(self, e):
        wl = max(240, e.width - 80)
        for lbl in (self.txt, self.ipa_lbl, self.wipa_lbl, self.trans_lbl, self.notes_lbl):
            lbl.configure(wraplength=wl)

    @staticmethod
    def _speed_text(s):
        return f"{s:g}×"

    def _key(self, fn):
        def handler(e):
            if isinstance(e.widget, (ttk.Combobox, ttk.Scale)):
                return None
            fn()
            return "break"
        return handler

    def _set_hint(self, text):
        self.hint.configure(text=text or " ")

    def _load(self):
        try:
            try:
                import sounddevice  # noqa: F401
            except Exception:
                self.q.put(("error", "Для плеера нужна библиотека sounddevice.\nЗакройте программу и запустите "
                                     "снова при включённом интернете — она установится сама."))
                return
            tl = load_timeline(self.mp3)
            if tl is None:
                self.q.put(("status", "Анализирую звук…"))
                chunks = self.chunks_cb()
                if not chunks:
                    raise RuntimeError("не найден текст отрывков для этого аудио")
                tl = reconstruct_timeline(self.mp3, chunks)
            core = PlayerCore(self.mp3, tl)
            self.q.put(("status", "Загружаю звук…"))
            core.load(self.start_speed)
            self.q.put(("ready", core))
        except Exception as e:  # noqa: BLE001
            self.q.put(("error", f"Не удалось открыть аудио:\n{e}"))

    def _ready(self, core):
        import sounddevice as sd
        try:
            self.stream = sd.RawOutputStream(samplerate=SR, channels=1, dtype="int16", blocksize=1024,
                                             callback=self._audio_cb)
            self.stream.start()
        except Exception as e:  # noqa: BLE001
            self._show_error(f"Не удалось открыть аудиоустройство:\n{e}")
            return
        self.core = core
        core.playing = False
        self.txt.configure(text="")
        self._refresh()

    def _show_error(self, msg):
        self.txt.configure(text=msg, font=("Segoe UI", 12), fg=self.p["muted"])
        self.cap.configure(text="")

    def _audio_cb(self, outdata, frames, _time, _status):
        try:
            core = self.core
            outdata[:] = core.fill(frames * 2) if core else bytes(frames * 2)
        except Exception:  # noqa: BLE001
            outdata[:] = bytes(frames * 2)

    def play(self):
        c = self.core
        if not c:
            return
        if c.finished or c.pos >= len(c.pcm) // 2:
            c.seek_orig(0.0)
        c.playing = True
        self._refresh()

    def pause(self):
        if self.core:
            self.core.playing = False
            self._refresh()

    def toggle(self):
        if self.core:
            self.pause() if self.core.playing else self.play()

    def prev_phrase(self):
        if self.core:
            self.core.prev_chunk()
            self._refresh()

    def next_phrase(self):
        if self.core:
            self.core.next_chunk()
            self._refresh()

    def to_start(self):
        if self.core:
            self.core.to_start()
            self._refresh()

    def _bar_click(self, e):
        c = self.core
        w = self.bar.winfo_width()
        if not c or w <= 1:
            return
        t = max(0.0, min(1.0, e.x / w)) * c.total
        # Перематываем точно в точку клика, а не в начало фразы
        c.seek_orig(t)
        self._refresh()

    def _on_font(self, v):
        if not hasattr(self, "txt"):
            return
        size = int(round(float(v)))
        if size == self.font_size and self.fs_lbl.cget("text") == str(size):
            return
        self.font_size = size
        self.fs_lbl.configure(text=str(size))
        self.txt.configure(font=(self.FONT, size))
        self.ipa_lbl.configure(font=("Segoe UI", max(12, size - 8)))
        self.wipa_lbl.configure(font=("Segoe UI", max(12, size - 8)))
        self.trans_lbl.configure(font=("Segoe UI", max(12, size - 6)))
        self.notes_lbl.configure(font=("Segoe UI", max(10, size - 12)))
        self.settings["player_font"] = size

    def _font_released(self, _e):
        self.save_cb()
        self.focus_set()

    def _on_toggle(self):
        self.settings["player_show_ipa"] = self.show_ipa.get()
        self.settings["player_show_wipa"] = self.show_wipa.get()
        self.settings["player_show_trans"] = self.show_trans.get()
        self.settings["player_show_notes"] = self.show_notes.get()
        self.save_cb()
        self._refresh()

    def _on_speed(self, _e=None):
        self.focus_set()
        if not self.core:
            return
        try:
            sp = float(self.speed_var.get().replace("×", "").replace(",", "."))
        except ValueError:
            return
        if abs(sp - self.core.speed) < 1e-6:
            return
        self.speed_cb.configure(state="disabled")
        self._set_hint("Меняю скорость…")
        threading.Thread(target=self._speed_worker, args=(sp,), daemon=True).start()

    def _speed_worker(self, sp):
        try:
            self.core.set_speed(sp)
            self.q.put(("speed", sp, None))
        except Exception as e:  # noqa: BLE001
            self.q.put(("speed", None, str(e)))

    def _tick(self):
        if self.closed:
            return
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "status":
                    self.txt.configure(text=msg[1])
                elif msg[0] == "ready":
                    self._ready(msg[1])
                elif msg[0] == "error":
                    self._show_error(msg[1])
                elif msg[0] == "speed":
                    self.speed_cb.configure(state="readonly")
                    if msg[1] is not None:
                        self.settings["player_speed"] = msg[1]
                        self.save_cb()
                        self._set_hint("")
                    else:
                        self.speed_var.set(self._speed_text(self.core.speed))
                        self._set_hint("Не удалось сменить скорость: " + str(msg[2])[:80])
        except queue.Empty:
            pass
        if self.core:
            self._refresh()
        # Пока играет — обновляем 25 раз в секунду, на паузе — реже, чтобы не тратить CPU
        self.after(40 if (self.core and self.core.playing) else 150, self._tick)

    def _refresh(self):
        c = self.core
        if not c:
            return
        s = c.state()
        if s["k"] != self.last_k:
            self.last_k = s["k"]
            self.txt.configure(text=s["text"])
            
        if self.show_ipa.get() and s.get("ipa"):
            if not self.ipa_lbl.winfo_ismapped():
                self.ipa_lbl.pack(pady=(6, 0))
            self.ipa_lbl.configure(text=s["ipa"])
        elif self.ipa_lbl.winfo_ismapped():
            self.ipa_lbl.pack_forget()

        if self.show_wipa.get() and s.get("wipa"):
            if not self.wipa_lbl.winfo_ismapped():
                self.wipa_lbl.pack(pady=(6, 0))
            self.wipa_lbl.configure(text=s["wipa"])
        elif self.wipa_lbl.winfo_ismapped():
            self.wipa_lbl.pack_forget()

        if self.show_trans.get() and s.get("translation"):
            if not self.trans_lbl.winfo_ismapped():
                self.trans_lbl.pack(pady=(10, 0))
            self.trans_lbl.configure(text=s["translation"])
        elif self.trans_lbl.winfo_ismapped():
            self.trans_lbl.pack_forget()
            
        if self.show_notes.get() and s.get("note"):
            if not self.notes_lbl.winfo_ismapped():
                self.notes_lbl.pack(pady=(10, 20))
            self.notes_lbl.configure(text=s["note"])
        elif self.notes_lbl.winfo_ismapped():
            self.notes_lbl.pack_forget()

        if c.finished:
            cap = "Конец записи — нажмите ▶, чтобы начать сначала"
        else:
            cap = f"Отрывок {s['i'] + 1} из {s['n']}   ·   повтор {s['rep']} из {s['reps']}"
            if s["voiced"] is not None:
                cap += "   ·   " + ("●  слушайте" if s["voiced"] else "○  повторяйте вслух")
        if cap != self.last_cap:
            self.last_cap = cap
            self.cap.configure(text=cap)
        self.btn_play.set_active(c.playing)
        self.btn_pause.set_active(not c.playing)
        self.time_lbl.configure(text=f"{fmt_time(s['t'])} / {fmt_time(s['total'])}")
        self._draw_bar(s["t"], s["total"])

    def _draw_bar(self, t, total):
        w = max(self.bar.winfo_width(), 2)
        # Не перерисовываем, если ничего не изменилось
        key = (round(t, 2), round(total, 2), w)
        if key == self._last_bar:
            return
        self._last_bar = key
        frac = 0.0 if total <= 0 else max(0.0, min(1.0, t / total))
        self.bar.delete("all")
        self.bar.create_rectangle(0, 3, w, 7, fill=self.p["trough"], outline="")
        if frac > 0:
            self.bar.create_rectangle(0, 3, max(2, w * frac), 7, fill=self.p["accent"], outline="")

    def apply_palette(self, pal):
        self.p = pal
        try:
            self.configure(bg=pal["app"])
        except tk.TclError:
            return
        for w, m in self._themed:
            try:
                w.configure(**{opt: pal[key] for opt, key in m.items()})
            except tk.TclError:
                pass
        for b in (self.btn_back, self.btn_play, self.btn_pause, self.btn_fwd, self.btn_start):
            try:
                b._pal = pal
                b._draw()
            except tk.TclError:
                pass
        if self.core:
            s = self.core.state()
            self._last_bar = None
            self._draw_bar(s["t"], s["total"])

    def close(self):
        self.closed = True
        try:
            if self.core:
                self.core.playing = False
            if self.stream:
                self.stream.stop()
                self.stream.close()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()

    def destroy(self):
        if self in PlayerWindow._open:
            PlayerWindow._open.remove(self)
        super().destroy()