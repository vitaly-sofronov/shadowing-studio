#!/usr/bin/env python3
"""Локальная озвучка Kokoro-82M (kokoro-onnx) для Shadowing Studio.

Приложение работает на системном Python (3.15+), а у Kokoro свои требования
(onnxruntime пока без колёс для 3.15), поэтому движок живёт в отдельном
Python 3.12 внутри папки приложения:
    %LOCALAPPDATA%\\ShadowingStudio\\py312   — Python 3.12 (embeddable) + kokoro-onnx
    %LOCALAPPDATA%\\ShadowingStudio\\kokoro  — модель (~326 МБ) и голоса (~28 МБ)

Основное приложение запускает этот файл подпроцессом:
    py312\\python.exe kokoro_tts.py --worker tasks.json
и читает из stdout строки прогресса (PROG / OK / ERR).

Ручная установка/проверка:
    python kokoro_tts.py --install
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

APP_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ShadowingStudio"
PY_DIR = APP_DIR / "py312"
KOKORO_DIR = APP_DIR / "kokoro"
PREVIEW_DIR = KOKORO_DIR / "previews"
MODEL_PATH = KOKORO_DIR / "kokoro-v1.0.onnx"
VOICES_PATH = KOKORO_DIR / "voices-v1.0.bin"

PY_VER = "3.12.10"
PY_URL = f"https://www.python.org/ftp/python/{PY_VER}/python-{PY_VER}-embed-amd64.zip"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
MODEL_URL = ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
             "model-files-v1.0/kokoro-v1.0.onnx")
VOICES_URL = ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
              "model-files-v1.0/voices-v1.0.bin")
MODEL_SIZE = 325532387
VOICES_SIZE = 28214398

# Британские голоса Kokoro v1.0: id → подпись в списке голосов
VOICES = (
    ("bf_emma", "bf_emma (UK, жен.)"),
    ("bf_alice", "bf_alice (UK, жен.)"),
    ("bf_isabella", "bf_isabella (UK, жен.)"),
    ("bf_lily", "bf_lily (UK, жен.)"),
    ("bm_george", "bm_george (UK, муж.)"),
    ("bm_daniel", "bm_daniel (UK, муж.)"),
    ("bm_lewis", "bm_lewis (UK, муж.)"),
    ("bm_fable", "bm_fable (UK, муж.)"),
)
LANG = "en-gb"
PREVIEW_TEXT = "Hello, this is how I sound."
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Cancelled(Exception):
    pass


def voices_list():
    return [label for _vid, label in VOICES]


def voice_id(label_or_id):
    """id голоса по подписи из списка («bf_emma (UK, жен.)») или по самому id."""
    s = str(label_or_id or "").strip()
    for vid, label in VOICES:
        if s == vid or s == label:
            return vid
    first = s.split()[0] if s else ""
    for vid, _label in VOICES:
        if first == vid:
            return vid
    return VOICES[0][0]


def mix_spec(voice, mix=None):
    """Строка-описание голоса: 'bf_emma' или 'bf_emma+bm_george@50' (доля второго, %)."""
    a = voice_id(voice)
    if not mix:
        return a
    b, pct = mix[0], float(mix[1])
    b_id = voice_id(b)
    if b_id == a or pct <= 0:
        return a
    return f"{a}+{b_id}@{int(round(min(100.0, pct)))}"


def parse_spec(spec):
    """'bf_emma' → ('bf_emma', None); 'bf_emma+bm_george@40' → ('bf_emma', ('bm_george', 40.0))."""
    s = str(spec or "").strip()
    if "+" not in s:
        return voice_id(s), None
    left, right = s.split("+", 1)
    if "@" in right:
        b, pct = right.split("@", 1)
    else:
        b, pct = right, "50"
    try:
        p = max(0.0, min(100.0, float(pct)))
    except ValueError:
        p = 50.0
    return voice_id(left), (voice_id(b), p)


def python_exe():
    return PY_DIR / "python.exe"


def _module_present():
    return (PY_DIR / "Lib" / "site-packages" / "kokoro_onnx" / "__init__.py").exists()


def installed():
    """Всё на месте: Python 3.12, kokoro-onnx, модель и файл голосов."""
    return bool(python_exe().exists() and _module_present()
                and MODEL_PATH.exists() and MODEL_PATH.stat().st_size >= MODEL_SIZE
                and VOICES_PATH.exists() and VOICES_PATH.stat().st_size >= VOICES_SIZE)


def preview_path(vid):
    p = PREVIEW_DIR / f"{voice_id(vid)}.wav"
    return p if p.exists() and p.stat().st_size > 0 else None


def _tail(r):
    lines = (r.stderr or r.stdout or "").strip().splitlines()
    return lines[-1] if lines else ""


def _download(url, dest, report, title):
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "ShadowingStudio"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        last = 0.0
        while True:
            buf = r.read(1 << 16)
            if not buf:
                break
            f.write(buf)
            got += len(buf)
            now = time.time()
            if total and now - last > 0.25:
                last = now
                report(f"Скачиваю {title}… {min(100, got * 100 // total)}%",
                       min(1.0, got / total))
    part.replace(dest)


def _run_quiet(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", stdin=subprocess.DEVNULL,
                       creationflags=NO_WINDOW)
    return r


def install(report, cancel=None):
    """Ставит Python 3.12, kokoro-onnx, модель и голоса. report(text, frac)."""
    def step(text, frac=None):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        report(text, frac)

    APP_DIR.mkdir(parents=True, exist_ok=True)
    exe = python_exe()
    if not exe.exists():
        step("Скачиваю Python 3.12 (11 МБ)…", 0.0)
        zpath = APP_DIR / "py312.zip"
        _download(PY_URL, zpath, report, "Python 3.12")
        if cancel is not None and cancel.is_set():
            zpath.unlink(missing_ok=True)
            raise Cancelled()
        step("Распаковываю Python 3.12…", None)
        if PY_DIR.exists():
            shutil.rmtree(PY_DIR, ignore_errors=True)
        PY_DIR.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(PY_DIR)
        zpath.unlink(missing_ok=True)
        # embeddable-сборка не видит pip-пакеты, пока в ._pth не включён import site
        pth = next(PY_DIR.glob("python*._pth"), None)
        if pth is not None:
            txt = pth.read_text(encoding="utf-8")
            pth.write_text(txt.replace("#import site", "import site"), encoding="utf-8")
    if not _module_present():
        step("Устанавливаю pip…", None)
        gp = PY_DIR / "get-pip.py"
        _download(GET_PIP_URL, gp, report, "pip")
        r = _run_quiet([str(exe), str(gp), "--no-warn-script-location"])
        gp.unlink(missing_ok=True)
        if r.returncode != 0:
            raise RuntimeError(_tail(r) or "pip не установился")
        step("Устанавливаю kokoro-onnx (≈100 МБ)…", None)
        r = _run_quiet([str(exe), "-m", "pip", "install", "--disable-pip-version-check",
                        "--no-warn-script-location", "kokoro-onnx"])
        if r.returncode != 0 or not _module_present():
            raise RuntimeError(_tail(r) or "не удалось установить kokoro-onnx")
    if not (VOICES_PATH.exists() and VOICES_PATH.stat().st_size >= VOICES_SIZE):
        step("Скачиваю голоса Kokoro (28 МБ)…", 0.55)
        _download(VOICES_URL, VOICES_PATH, report, "голоса Kokoro")
    if not (MODEL_PATH.exists() and MODEL_PATH.stat().st_size >= MODEL_SIZE):
        step("Скачиваю модель Kokoro (326 МБ)…", 0.75)
        _download(MODEL_URL, MODEL_PATH, report, "модель Kokoro")
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    step("Готовлю превью голосов…", 0.98)
    make_previews(report, cancel)
    if not installed():
        raise RuntimeError("Kokoro не готов после установки")


def make_previews(report=None, cancel=None):
    """Короткие превью британских голосов для списка голосов (один раз)."""
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out = {}
    for vid, _label in VOICES:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        p = PREVIEW_DIR / f"{vid}.wav"
        if p.exists() and p.stat().st_size > 1000:
            out[vid] = p
            continue
        try:
            synthesize([(vid, PREVIEW_TEXT)], vid, 1.0, PREVIEW_DIR, cancel=cancel)
            if p.exists():
                out[vid] = p
        except Cancelled:
            raise
        except Exception as e:
            if report:
                report(f"⚠ превью Kokoro «{vid}»: {e}", None)
    return out


def synthesize(items, voice, speed, out_dir, report=None, cancel=None, mix=None):
    """Озвучивает фразы одним запуском (модель грузится один раз).

    items: [(имя, текст), ...] → в out_dir появятся «имя.wav».
    voice — id/подпись голоса или строка-смесь «bf_emma+bm_george@50»;
    mix — (второй голос, доля %) для смешивания голосов.
    report(i, n, text) — прогресс. Возвращает {имя: длительность, с}.
    """
    if not installed():
        raise RuntimeError("Kokoro не установлен — выберите движок «Kokoro (локально)» "
                           "в настройках и нажмите «Установить…»")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = mix_spec(voice, mix) if mix else str(voice or "")
    a, pmix = parse_spec(spec)
    tasks = {"model": str(MODEL_PATH), "voices": str(VOICES_PATH),
             "voice": a, "lang": LANG, "speed": float(speed),
             "mix": ({"voice": pmix[0], "pct": pmix[1]} if pmix else None),
             "outdir": str(out_dir),
             "items": [{"name": str(n), "text": str(t)} for n, t in items]}
    tf = out_dir / "_kokoro_tasks.json"
    tf.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
    lines = queue.Queue()
    proc = subprocess.Popen(
        [str(python_exe()), str(Path(__file__).resolve()), "--worker", str(tf)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        errors="replace", stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)

    def reader():
        try:
            for line in proc.stdout:
                lines.put(line.rstrip("\r\n"))
        finally:
            lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    res, err = {}, ""
    try:
        while True:
            if cancel is not None and cancel.is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                raise Cancelled()
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                break
            if line.startswith("OK "):
                parts = line.split(" ", 2)
                if len(parts) == 3:
                    try:
                        res[parts[1]] = float(parts[2])
                    except ValueError:
                        pass
            elif line.startswith("PROG "):
                parts = line.split(" ", 3)
                if report and len(parts) >= 3:
                    try:
                        report(int(parts[1]), int(parts[2]),
                               parts[3] if len(parts) > 3 else "")
                    except Exception:
                        pass
            elif line.startswith("ERR "):
                err = line[4:]
        code = proc.wait(timeout=10)
    finally:
        try:
            tf.unlink(missing_ok=True)
        except OSError:
            pass
    if err:
        raise RuntimeError(err)
    if code != 0 or len(res) != len(items):
        raise RuntimeError(f"Kokoro завершился с ошибкой (код {code})")
    return res


# --------------------------------------------------------------------------
# Worker: этот же файл запускается под Python 3.12
# --------------------------------------------------------------------------
def _write_wav(path, samples, sr):
    import numpy as np
    import wave
    a = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes((a * 32767.0).astype("<i2").tobytes())


def _worker(tasks_path):
    tasks = json.loads(Path(tasks_path).read_text(encoding="utf-8"))
    from kokoro_onnx import Kokoro
    k = Kokoro(tasks["model"], tasks["voices"])
    out_dir = Path(tasks["outdir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    items = tasks.get("items") or []
    n = len(items)
    voice = tasks.get("voice") or VOICES[0][0]
    speed = float(tasks.get("speed") or 1.0)
    lang = tasks.get("lang") or LANG
    # Смешивание голосов: стиль-векторы усредняются с долей второго голоса
    mix = tasks.get("mix")
    style = voice
    if mix:
        w = max(0.0, min(100.0, float(mix.get("pct") or 50.0))) / 100.0
        style = (k.get_voice_style(voice) * (1.0 - w)
                 + k.get_voice_style(mix["voice"]) * w)
    for i, it in enumerate(items, 1):
        text = " ".join(str(it.get("text") or "").split())
        print(f"PROG {i} {n} {text[:45]}", flush=True)
        if not text:
            raise ValueError(f"пустой текст для фразы {it.get('name')}")
        samples, sr = k.create(text, voice=style, speed=speed, lang=lang)
        _write_wav(out_dir / f"{it['name']}.wav", samples, sr)
        print(f"OK {it['name']} {len(samples) / float(sr):.3f}", flush=True)
    print("DONE", flush=True)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if "--worker" in argv:
        try:
            _worker(argv[argv.index("--worker") + 1])
            return 0
        except Exception as e:
            print(f"ERR {e}", flush=True)
            return 1
    if "--install" in argv:
        def rep(text, frac=None):
            print(text, flush=True)
        try:
            install(rep)
        except Exception as e:
            print(f"ОШИБКА: {e}", flush=True)
            return 1
        print("KOKORO INSTALL OK", flush=True)
        return 0
    if "--voices" in argv:
        print("\n".join(voices_list()))
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
