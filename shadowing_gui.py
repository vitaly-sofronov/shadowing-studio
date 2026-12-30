#!/usr/bin/env python3
"""Shadowing Studio — создание shadowing-аудио из файлов .ss.

Запуск: двойной клик по start_app.bat (или: python shadowing_gui.py)
При первом запуске программа сама доустановит недостающее: edge-tts, tkinterdnd2, ffmpeg.
Нужен только Python и рядом файл make_shadowing_mp3.py.
"""
import asyncio
import base64
import copy
import hashlib
import importlib
import importlib.util
import io
import json
import math
import os
import queue
import re
import shutil
import site
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from types import SimpleNamespace

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

BASE = Path(__file__).resolve().parent
APP_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ShadowingStudio"
ERROR_FILE = APP_DIR / "error.log"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def fatal(details):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    text = (f"[{stamp}] Shadowing Studio\n"
            f"Python {sys.version.split()[0]} ({sys.platform})\n"
            f"BASE: {BASE}\n\n{details}")
    for path in (ERROR_FILE, BASE / "error.log"):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            break
        except Exception:
            continue
    try:
        _r = tk.Tk()
        _r.withdraw()
        messagebox.showerror("Shadowing Studio", "Программа не смогла запуститься.\n"
                             "Подробности сохранены в error.log в папке приложения "
                             "(%LOCALAPPDATA%\\ShadowingStudio).\n\n"
                             + details.strip().splitlines()[-1][:300])
    except Exception:
        pass


# Локальные модули лежат рядом с этим файлом. Добавляем его папку в sys.path,
# чтобы программа запускалась из любого рабочего каталога (IDE, ярлык, cmd).
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

try:
    import kokoro_tts
    import make_shadowing_mp3 as core
    import shadow_player as sp
    import ss_import
    import ss_vault
    import text_prep as tp
except Exception:
    fatal(traceback.format_exc())
    sys.exit(1)

SUPPORTED_EXT = (".ss",)
FFMPEG_DIR = APP_DIR / "ffmpeg"
PREVIEW_DIR = APP_DIR / "previews"
SETTINGS_FILE = APP_DIR / "settings.json"
LOG_FILE = APP_DIR / "shadowing.log"
LEGACY_SETTINGS_FILE = BASE / "settings.json"
LEGACY_LOG_FILE = BASE / "shadowing.log"
ELEVEN_KEY_FILE = APP_DIR / "elevenlabs.key"
GITHUB_KEY_FILE = APP_DIR / "github.key"
GROQ_KEY_FILE = APP_DIR / "groq.key"
# Зашифрованный мастер-паролем пакет со всеми токенами (для плееров)
VAULT_FILE = APP_DIR / "vault.json"
VAULT_NAME = "vault.json"
GITHUB_DEFAULT_REPO = "vitaly-sofronov/shadowing-studio"
GITHUB_DEFAULT_BRANCH = "main"
GITHUB_DEFAULT_DIR = "docs"
# Practice: вопросы по уроку и их оценка
DEEPSEEK_KEY_FILE = APP_DIR / "deepseek.key"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"
QUIZ_VERSION = 2

VOICES = [
    "en-GB-RyanNeural", "en-GB-SoniaNeural", "en-GB-ThomasNeural",
    "en-US-GuyNeural", "en-US-JennyNeural", "en-US-AriaNeural",
    "en-AU-WilliamNeural", "en-AU-NatashaNeural",
]
ELEVEN_FALLBACK = dict(core.ELEVEN_VOICES)
# Модели ElevenLabs, проверенные на бесплатном тарифе: id → название.
ELEVEN_MODELS = {
    "eleven_v3": "Eleven v3",
    "eleven_multilingual_v2": "Eleven Multilingual v2",
    "eleven_turbo_v2_5": "Eleven Turbo v2.5",
    "eleven_flash_v2_5": "Eleven Flash v2.5",
    "eleven_turbo_v2": "Eleven Turbo v2",
    "eleven_flash_v2": "Eleven Flash v2",
}
# Модели, которые не принимают voice_settings.speed
ELEVEN_NO_SPEED = {"eleven_v3", "eleven_v3_conversational"}
# Модели, которые понимают теги интонации вида "[softly]"
ELEVEN_TAG_MODELS = {"eleven_v3"}
# Voice Design: модели озвучки превью по описанию (по умолчанию в API — v2;
# v4 точнее передаёт региональный акцент, поэтому пробуем старшие по очереди)
ELEVEN_TTV_MODELS = ("eleven_ttv_v4", "eleven_ttv_v3", "eleven_multilingual_ttv_v2")
# Страница Voice Design в веб-приложении: на free-тарифе голоса создаются только там
ELEVEN_VOICE_DESIGN_URL = ("https://elevenlabs.io/app/voice-library"
                           "?action=create&creationType=voiceDesign")
ENGINES = {"Edge TTS": "edge", "ElevenLabs": "eleven", "Kokoro (локально)": "kokoro"}
DEFAULTS = {
    "theme": "dark", "engine": "Edge TTS", "voice": VOICES[0],
    "kokoro_voice": kokoro_tts.voices_list()[0],
    "kokoro_mix_on": False,
    "kokoro_mix_voice": kokoro_tts.voices_list()[1],
    "kokoro_mix_pct": 50,
    "eleven_voice": next(iter(ELEVEN_FALLBACK)),
    "eleven_voices_cache": {},
    "eleven_previews": {},
    "eleven_model": "eleven_multilingual_v2",
    "eleven_models_cache": {},
    "rate": 0, "repeats": 3, "pause": 20,
    "out": str(BASE / "output"), "open_after": True, "overwrite": False,
    "add_player": True,
    "vlc_out": "",
    "player_out": "",
    "lesson_out": "",
    "player_font": 30, "player_speed": 1.0, "player_show_wipa": False,
    "fav_voices": [],
    "hidden_input_files": [],
    "input_files": [],
    "filter_mode": "Все",
    "search_query": "",
    "win_geometry": "",
    "win_zoomed": False,
    "uploaded_map": {},
    "github_repo": GITHUB_DEFAULT_REPO,
    "github_branch": GITHUB_DEFAULT_BRANCH,
    "github_dir": GITHUB_DEFAULT_DIR,
}

FFMPEG_URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-full_build.zip",
]
PIP_PACKAGES = {
    # Версии те же, что в requirements.txt: установка при первом запуске
    # и ручная установка дают одинаковое окружение.
    "edge_tts": "edge-tts==7.3.1",
    "tkinterdnd2": "tkinterdnd2==0.7.0",
    "sounddevice": "sounddevice==0.5.6",
    "elevenlabs": "elevenlabs==2.79.0",
    "wiktionary_ipa": "wiktionary-ipa==0.1.0",
}
LABELS = {"edge_tts": "edge-tts (озвучка Edge)", "tkinterdnd2": "tkinterdnd2 (перетаскивание файлов)",
          "sounddevice": "sounddevice (воспроизведение в плеере)",
          "elevenlabs": "elevenlabs (озвучка ElevenLabs)",
          "wiktionary_ipa": "wiktionary-ipa (транскрипции)",
          "ffmpeg": "ffmpeg (склейка звука)"}

EDGE_PREVIEW_TEXT = "Hello, this is how I sound."


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Настройки
# --------------------------------------------------------------------------
LEGACY_SETTINGS = ("min_words", "max_words", "resplit", "save_chunks")


def load_settings():
    data = dict(DEFAULTS)
    for path in (SETTINGS_FILE, LEGACY_SETTINGS_FILE):
        try:
            data.update(json.loads(path.read_text(encoding="utf-8")))
            break
        except Exception:
            continue
    for key in LEGACY_SETTINGS:
        data.pop(key, None)  # удаляем ключи старых версий
    return data


def migrate_legacy_files():
    """Переносит настройки и журнал из папки программы в %LOCALAPPDATA%."""
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    for old, new in ((LEGACY_SETTINGS_FILE, SETTINGS_FILE), (LEGACY_LOG_FILE, LOG_FILE),
                     (BASE / "error.log", ERROR_FILE)):
        try:
            if old.exists() and not new.exists():
                shutil.move(str(old), str(new))
        except OSError:
            pass


def rotate_error_log():
    """Старый error.log сохраняет как error.old.log, чтобы не путал при следующем сбое."""
    try:
        if ERROR_FILE.exists():
            old = ERROR_FILE.with_name("error.old.log")
            if old.exists():
                old.unlink()
            ERROR_FILE.replace(old)
    except OSError:
        pass


def cleanup_previews(max_age_days=30):
    """Удаляет старые превью голосов и временные папки предпросмотра урока."""
    try:
        if PREVIEW_DIR.is_dir():
            cutoff = time.time() - max_age_days * 86400
            for p in PREVIEW_DIR.glob("*.mp3"):
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink()
                except OSError:
                    pass
    except Exception:
        pass
    # Папки ss_preview_* от прошлых запусков (в каждой — копия урока)
    try:
        cutoff = time.time() - 2 * 86400
        for d in Path(tempfile.gettempdir()).glob("ss_preview_*"):
            try:
                if d.is_dir() and d.stat().st_mtime < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass
    except Exception:
        pass


def save_settings(data):
    try:
        atomic_write_text(SETTINGS_FILE, json.dumps(data, ensure_ascii=False, indent=2))
        return True
    except Exception as e:
        log_event(f"Не удалось сохранить настройки: {e}")
        return False


def log_event(text):
    """Дописывает строку в журнал в папке приложения (старый журнал — в .old.log)."""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
            old = LOG_FILE.with_name("shadowing.old.log")
            try:
                if old.exists():
                    old.unlink()
                LOG_FILE.replace(old)
            except OSError:
                pass
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {text}\n")
    except Exception:
        pass


def atomic_write_text(path, text, backup=False):
    """Безопасная запись: сначала во временный файл рядом, затем подмена (os.replace).

    backup=True — перед заменой сохраняет предыдущую версию в <имя>.bak.
    Так при сбое питания/зависании на диске остаётся целая старая версия.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if backup and path.exists():
        try:
            shutil.copy2(path, path.with_name(path.name + ".bak"))
        except OSError:
            pass
    os.replace(tmp, path)


def load_eleven_key():
    try:
        if ELEVEN_KEY_FILE.exists():
            return ELEVEN_KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return os.environ.get("ELEVENLABS_API_KEY", "").strip()


def save_eleven_key(key):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(ELEVEN_KEY_FILE, (key or "").strip())
        return True
    except Exception as e:
        log_event(f"Не удалось сохранить ключ ElevenLabs: {e}")
        return False


def load_groq_key():
    try:
        if GROQ_KEY_FILE.exists():
            return GROQ_KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return os.environ.get("GROQ_API_KEY", "").strip()


def save_groq_key(key):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(GROQ_KEY_FILE, (key or "").strip())
        return True
    except Exception as e:
        log_event(f"Не удалось сохранить ключ Groq: {e}")
        return False


def load_deepseek_key():
    try:
        if DEEPSEEK_KEY_FILE.exists():
            return DEEPSEEK_KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def save_deepseek_key(key):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(DEEPSEEK_KEY_FILE, (key or "").strip())
        return True
    except Exception as e:
        log_event(f"Не удалось сохранить ключ DeepSeek: {e}")
        return False


GITHUB_CRED_TARGET = "ShadowingStudio:GitHubToken"
VAULT_PASS_CRED_TARGET = "ShadowingStudio:VaultPass"


def _cred_read_target(target):
    """Читает секрет из Windows Credential Manager. None — нет или не Windows."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                        ("LastWritten", wintypes.FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                        ("Persist", wintypes.DWORD),
                        ("AttributeCount", wintypes.DWORD),
                        ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR),
                        ("UserName", wintypes.LPWSTR)]

        advapi = ctypes.windll.advapi32
        ptr = ctypes.POINTER(CREDENTIAL)()
        ok = advapi.CredReadW(target, 1, 0, ctypes.byref(ptr))
        if not ok:
            return None
        try:
            size = ptr.contents.CredentialBlobSize
            raw = ctypes.string_at(ptr.contents.CredentialBlob, size)
            return raw.decode("utf-8", "ignore").strip()
        finally:
            advapi.CredFree(ptr)
    except Exception:
        return None


def _cred_write_target(target, token, comment, user):
    """Кладёт секрет в Windows Credential Manager. False — не получилось."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                        ("LastWritten", wintypes.FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                        ("Persist", wintypes.DWORD),
                        ("AttributeCount", wintypes.DWORD),
                        ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR),
                        ("UserName", wintypes.LPWSTR)]

        advapi = ctypes.windll.advapi32
        blob = (token or "").encode("utf-8")
        buf = ctypes.create_string_buffer(blob, len(blob))
        cred = CREDENTIAL()
        cred.Type = 1                      # CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = comment
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
        cred.Persist = 2                   # CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = user
        return bool(advapi.CredWriteW(ctypes.byref(cred), 0))
    except Exception:
        return False


def _cred_delete_target(target):
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.advapi32.CredDeleteW(target, 1, 0)
    except Exception:
        pass


def _cred_read():
    return _cred_read_target(GITHUB_CRED_TARGET)


def _cred_write(token):
    return _cred_write_target(GITHUB_CRED_TARGET, token,
                              "Shadowing Studio: GitHub token", "github")


def load_github_key():
    # Сначала хранилище Windows: токен не лежит открытым текстом в папке проекта
    key = _cred_read()
    if key:
        return key
    try:
        if GITHUB_KEY_FILE.exists():
            return GITHUB_KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return os.environ.get("GITHUB_TOKEN", "").strip()


def save_github_key(key):
    key = (key or "").strip()
    if not key:
        # Пустой токен — стираем сохранённый
        _cred_delete_target(GITHUB_CRED_TARGET)
        try:
            if GITHUB_KEY_FILE.exists():
                GITHUB_KEY_FILE.unlink()
        except Exception:
            pass
        return True
    if _cred_write(key):
        # Старый файл с токеном больше не нужен
        try:
            if GITHUB_KEY_FILE.exists():
                GITHUB_KEY_FILE.unlink()
        except Exception:
            pass
        return True
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(GITHUB_KEY_FILE, key)
        return True
    except Exception as e:
        log_event(f"Не удалось сохранить ключ GitHub: {e}")
        return False


def load_vault_pass():
    """Мастер-пароль vault.json: Windows Credential Manager или переменная окружения."""
    key = _cred_read_target(VAULT_PASS_CRED_TARGET)
    if key:
        return key
    return os.environ.get("SS_VAULT_PASS", "").strip()


def save_vault_pass(passphrase):
    passphrase = (passphrase or "").strip()
    if not passphrase:
        _cred_delete_target(VAULT_PASS_CRED_TARGET)
        return True
    return _cred_write_target(VAULT_PASS_CRED_TARGET, passphrase,
                              "Shadowing Studio: master password (vault.json)", "vault")


# --- Общий vault.json: все токены под одним мастер-паролем -----------------
def cloud_vault_keys(saved=None):
    """Ключи, которые уезжают в зашифрованный vault.json для плеера."""
    s = saved if isinstance(saved, dict) else load_settings()
    return {
        "github": load_github_key(),
        "github_repo": s.get("github_repo") or GITHUB_DEFAULT_REPO,
        "github_branch": s.get("github_branch") or GITHUB_DEFAULT_BRANCH,
        "github_dir": (s.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/"),
        "deepseek": load_deepseek_key(),
        "groq": load_groq_key(),
        "elevenlabs": load_eleven_key(),
    }


def build_cloud_vault(passphrase, saved=None):
    """Собирает зашифрованный vault.json из сохранённых на компьютере ключей."""
    return ss_vault.build_vault_bytes(cloud_vault_keys(saved), passphrase)


def save_local_vault(vault_bytes):
    # Байты как есть: без перевода переводов строк (иначе файл не сравнить с GitHub)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = VAULT_FILE.with_name(VAULT_FILE.name + ".tmp")
    tmp_path.write_bytes(vault_bytes)
    os.replace(tmp_path, VAULT_FILE)
    return VAULT_FILE


def rebuild_local_vault(saved=None):
    """Пересобирает локальный vault.json, если мастер-пароль уже сохранён.

    Нужен после смены любого ключа в «старых» диалогах, чтобы файл для
    плеера не отставал. False — пароля нет или ключи не изменились.
    """
    passphrase = load_vault_pass()
    if not passphrase:
        return False
    try:
        data = build_cloud_vault(passphrase, saved)
        if VAULT_FILE.exists() and VAULT_FILE.read_bytes() == data:
            return False
        save_local_vault(data)
        return True
    except Exception as e:
        log_event(f"Не удалось пересобрать vault.json: {e}")
        return False


def upload_vault_on_github(token, repo, branch, folder, vault_bytes):
    """Выгружает vault.json в docs репозитория (если файл изменился)."""
    folder = (folder or "").strip("/")
    path = (folder + "/" if folder else "") + VAULT_NAME
    old = github_get_file(token, repo, branch, path)
    if old == vault_bytes:
        return False, "vault.json в GitHub уже актуален."
    github_put_file(token, repo, branch, path, vault_bytes, "Ключи: vault.json")
    return True, "vault.json выгружен в GitHub."


def _probe_key(url, headers, timeout=20):
    """Короткий запрос к API для проверки ключа: (True/False, текст)."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if 200 <= r.status < 300:
                return True, "OK"
            return False, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, "ключ отклонён"
        if e.code == 404:
            return False, "API недоступен (404)"
        return False, f"ошибка {e.code}"
    except Exception:
        return False, "нет связи"


def check_github_key(token, repo):
    """Проверяет GitHub-токен и доступ к репозиторию (как в диалоге выгрузки)."""
    token = (token or "").strip()
    if not token:
        return False, "токен не указан"
    repo = (repo or "").strip()
    if not repo:
        return False, "укажите репозиторий"
    try:
        login = github_check(token, repo)
        return True, f"OK: доступ к {repo} есть ({login})"
    except GitHubError as e:
        return False, str(e)


def check_deepseek_key(key):
    key = (key or "").strip()
    if not key:
        return False, "ключ не указан"
    return _probe_key("https://api.deepseek.com/models",
                      {"Authorization": "Bearer " + key, "Accept": "application/json",
                       "User-Agent": "ShadowingStudio"})


def check_groq_key(key):
    key = (key or "").strip()
    if not key:
        return False, "ключ не указан"
    return _probe_key("https://api.groq.com/openai/v1/models",
                      {"Authorization": "Bearer " + key, "Accept": "application/json",
                       "User-Agent": "ShadowingStudio"})


def check_eleven_key(key):
    key = (key or "").strip()
    if not key:
        return False, "ключ не указан"
    return _probe_key("https://api.elevenlabs.io/v1/models",
                      {"xi-api-key": key, "Accept": "application/json",
                       "User-Agent": "ShadowingStudio"})


def verify_master_pass(passphrase):
    """Проверка мастер-пароля: подходит ли он к локальному vault.json."""
    passphrase = (passphrase or "").strip()
    if not passphrase:
        return False, "пароль не указан"
    if not VAULT_FILE.exists():
        return True, "задан (vault.json ещё не создан)"
    try:
        vault = json.loads(VAULT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return True, "задан (vault.json не читается)"
    try:
        ss_vault.decrypt_vault(vault, passphrase)
        return True, "подходит к vault.json"
    except Exception:
        return False, "не подходит к текущему vault.json (при сохранении файл перешифруется)"


class GitHubError(Exception):
    pass


def github_api(token, method, url, payload=None, timeout=60):
    """Запрос к GitHub API. Возвращает (код, разобранный JSON или None)."""
    data = None
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "ShadowingStudio",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, (json.loads(body.decode("utf-8", "replace")) if body else None)
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            info = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            info = {}
        msg = info.get("message") or str(e)
        if e.code == 401:
            msg = "токен не принят (проверьте, что он не истёк и скопирован целиком)"
        elif e.code == 403:
            msg = "нет прав на запись (токену нужна галочка repo)"
        elif e.code == 404:
            msg = "репозиторий не найден или у токена нет к нему доступа"
        raise GitHubError(f"{e.code}: {msg}") from None
    except urllib.error.URLError as e:
        reason = str(getattr(e, "reason", e))
        hint = " — таймаут отправки, повторите" if "timed out" in reason.lower() else ""
        raise GitHubError(f"нет связи с GitHub ({reason}){hint}") from None
    except TimeoutError as e:
        raise GitHubError(f"нет связи с GitHub (таймаут: {e}) — повторите") from None


def git_blob_sha(content):
    """SHA blob-а Git для байтов: по нему видно, изменился ли файл."""
    if isinstance(content, str):
        content = content.encode("utf-8")
    h = hashlib.sha1()
    h.update(f"blob {len(content)}\0".encode("ascii"))
    h.update(content)
    return h.hexdigest()


def github_put_file(token, repo, branch, path, content, message, attempts=3):
    """Создаёт или обновляет файл в репозитории (contents API, base64).

    Если содержимое не изменилось, PUT не делается: GitHub не создаёт
    пустой коммит, а конвейер не тратит запросы.

    Большие уроки (~25 МБ → ~35 МБ base64) на медленном канале не
    укладываются в фиксированный таймаут, поэтому таймаут растёт с размером,
    а обрыв связи повторяется. Перед повтором читаем sha: если запись всё-таки
    прошла, не дублируем её, а считаем успехом.
    """
    if isinstance(content, str):
        content = content.encode("utf-8")
    url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(path)}"
    ref = f"{url}?ref={urllib.parse.quote(branch)}"
    blob_sha = git_blob_sha(content)
    sha = None
    try:
        code, info = github_api(token, "GET", ref)
        if code == 200 and isinstance(info, dict):
            sha = info.get("sha")
    except GitHubError as e:
        if not str(e).startswith("404"):
            raise
    if sha and sha == blob_sha:
        return False
    # Базовый таймаут 60 с, плюс запас на отправку: с запасом до 10 минут.
    put_timeout = min(600, max(150, 60 + len(content) // 80_000))
    last = None
    for attempt in range(attempts):
        payload = {"message": message, "branch": branch,
                   "content": base64.b64encode(content).decode("ascii")}
        if sha:
            payload["sha"] = sha
        try:
            github_api(token, "PUT", url, payload, timeout=put_timeout)
            return True
        except GitHubError as e:
            last = e
            msg = str(e)
            # Ошибки доступа и валидации повтором не лечатся
            if msg.startswith(("401", "403", "404")):
                raise
            if not (msg.startswith("нет связи") or msg.startswith(("409", "422"))):
                raise
            time.sleep(2 + attempt * 4)
            # Обрыв мог случиться уже после записи: перечитываем файл
            try:
                code, info = github_api(token, "GET", ref)
            except GitHubError as ge:
                if str(ge).startswith("404"):
                    info = None
                else:
                    continue
            if isinstance(info, dict) and info.get("sha") == blob_sha:
                return True
            sha = info.get("sha") if isinstance(info, dict) else None
    raise last


def github_delete_file(token, repo, branch, path, message):
    """Удаляет файл из репозитория. Если файла нет — ничего не делает."""
    url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(path)}"
    try:
        code, info = github_api(token, "GET", f"{url}?ref={urllib.parse.quote(branch)}")
    except GitHubError as e:
        if str(e).startswith("404"):
            return False
        raise
    sha = (info or {}).get("sha") if isinstance(info, dict) else None
    if not sha:
        return False
    github_api(token, "DELETE", url, {"message": message, "branch": branch, "sha": sha})
    return True


def github_get_json(token, repo, branch, path):
    """Читает JSON-файл из репозитория. Нет файла — None."""
    url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(path)}"
    try:
        code, info = github_api(token, "GET", f"{url}?ref={urllib.parse.quote(branch)}")
    except GitHubError as e:
        if str(e).startswith("404"):
            return None
        raise
    if not isinstance(info, dict) or not info.get("content"):
        return None
    try:
        return json.loads(base64.b64decode(info["content"]).decode("utf-8"))
    except Exception:
        return None


def github_check(token, repo):
    """Проверяет токен и доступ к репозиторию. Возвращает имя владельца."""
    code, info = github_api(token, "GET", "https://api.github.com/user")
    login = (info or {}).get("login") or "?"
    code, info = github_api(token, "GET", f"https://api.github.com/repos/{repo}")
    if not (info or {}).get("permissions", {}).get("push", True):
        raise GitHubError("у токена нет прав на запись в этот репозиторий")
    return login


def github_get_file(token, repo, branch, path):
    """Читает файл из репозитория. Нет файла — None."""
    url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(path)}"
    try:
        code, info = github_api(token, "GET", f"{url}?ref={urllib.parse.quote(branch)}")
    except GitHubError as e:
        if str(e).startswith("404"):
            return None
        raise
    if not isinstance(info, dict) or not info.get("content"):
        return None
    try:
        return base64.b64decode(info["content"])
    except Exception:
        return None


def player_build():
    """Отпечаток текущей сборки плеера — тот же, что попадает в player.html."""
    html = build_player_html("Lessons")
    m = re.search(r'<meta name="ss-build" content="([^"]+)"', html)
    return m.group(1) if m else ""


def update_player_on_github(token, repo, branch, folder):
    """Проверяет плеер в репозитории и обновляет его, если он устарел.

    Возвращает (обновлён, текст для пользователя). Уроки не трогаются.
    """
    folder = (folder or "").strip("/")
    prefix = f"{folder}/" if folder else ""
    files = [("player.html", build_player_html("Lessons").encode("utf-8"), "Плеер: обновление"),
             ("sw.js", PLAYER_SW.encode("utf-8"), "Плеер: офлайн-режим"),
             ("manifest.webmanifest",
              json.dumps(PLAYER_MANIFEST, ensure_ascii=False, indent=1).encode("utf-8"),
              "Плеер: установка на телефон")]
    # Зашифрованный пакет с ключами едет вместе с плеером (если уже создан)
    if VAULT_FILE.exists():
        try:
            files.append((VAULT_NAME, VAULT_FILE.read_bytes(), "Плеер: ключи (vault.json)"))
        except Exception:
            pass
    changed = []
    for name, content, message in files:
        old = github_get_file(token, repo, branch, prefix + name)
        if old == content:
            continue
        github_put_file(token, repo, branch, prefix + name, content, message)
        changed.append(name)
    ver = player_build()
    if not changed:
        return False, f"Плеер уже актуален — версия {ver}, обновлять нечего."
    return True, f"Плеер обновлён до версии {ver}: " + ", ".join(changed) + ".\n\n" \
                 "Телефон подхватит новую версию сам при следующем открытии плеера — " \
                 "кнопку «Check for updates» нажимать не нужно."


_BRIT_DESC_RE = re.compile(
    r"\b(?:british|britain|brit|rp|london|cockney|scottish|welsh|irish|geordie|scouse|"
    r"yorkshire|received pronunciation)\b", re.I)


class ElevenError(Exception):
    pass


def _read_http_error(e):
    """Тело ответа из HTTPError (пустая строка, если прочитать не удалось)."""
    try:
        return e.read().decode("utf-8", "replace")
    except Exception:
        return ""


def eleven_error_text(code, body, fallback=""):
    """Понятный текст ошибки ElevenLabs по HTTP-коду и телу ответа."""
    detail = fallback or str(code)
    if body:
        try:
            info = json.loads(body)
            d = info.get("detail") if isinstance(info, dict) else None
            if isinstance(d, dict):
                detail = d.get("message") or d.get("code") or detail
            elif isinstance(d, list) and d and isinstance(d[0], dict):
                detail = d[0].get("msg") or detail
            elif isinstance(d, str):
                detail = d
        except Exception:
            detail = body.strip()[:300] or detail
    low = detail.lower()
    if code == 401:
        return "ElevenLabs отклонил API-ключ — проверьте ключ в окне «Токены»."
    if code == 403 and "paid plan" in low:
        return ("На бесплатном тарифе ElevenLabs создание голоса через API закрыто — только на "
                "платном. Создайте голос через Voice Design на сайте ElevenLabs (кнопка "
                "«Открыть Voice Design на сайте») и нажмите «Проверить новые голоса».")
    if code == 402 or "quota" in low or "insufficient" in low:
        return "Не хватает кредитов ElevenLabs (на бесплатном тарифе — 10 000 в месяц)."
    if code == 429:
        return "Слишком много запросов к ElevenLabs — повторите через минуту."
    return f"ElevenLabs: {detail}"


def eleven_design_voice(api_key, description, text="", timeout=180):
    """Voice Design: три превью голоса по текстовому описанию.

    Возвращает (model_id, превью, текст_озвучки), где превью — список словарей
    {"id", "audio" (mp3-байты), "duration"}. Модели пробуются по очереди
    (v4 → v3 → v2). На бесплатном тарифе API отвечает 403 «только на платном» —
    поднимается ElevenError с понятным текстом.
    """
    description = (description or "").strip()
    if not description:
        raise ElevenError("Опишите голос словами: акцент, пол, возраст, характер.")
    base = {"voice_description": description}
    if text:
        base["text"] = text
    else:
        base["auto_generate_text"] = True
    last = "Voice Design недоступен."
    for model_id in ELEVEN_TTV_MODELS:
        req = urllib.request.Request(
            "https://api.elevenlabs.io/v1/text-to-voice/design",
            data=json.dumps(dict(base, model_id=model_id)).encode("utf-8"), method="POST",
            headers={"xi-api-key": api_key, "Content-Type": "application/json",
                     "Accept": "application/json", "User-Agent": "ShadowingStudio"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            body = _read_http_error(e)
            last = eleven_error_text(e.code, body)
            # Отказ по ключу, тарифу или кредитам сменой модели не лечится
            if e.code in (401, 402, 429) or (e.code == 403 and "paid plan" in body.lower()):
                raise ElevenError(last) from None
            continue
        except Exception as e:
            raise ElevenError(f"Нет связи с ElevenLabs: {getattr(e, 'reason', e)}") from None
        previews = []
        for pv in data.get("previews") or []:
            gid = pv.get("generated_voice_id")
            b64 = pv.get("audio_base_64") or ""
            if not gid or not b64:
                continue
            try:
                audio = base64.b64decode(b64)
            except Exception:
                continue
            previews.append({"id": gid, "audio": audio,
                             "duration": float(pv.get("duration_secs") or 0)})
        if not previews:
            raise ElevenError("ElevenLabs ответил без превью — попробуйте другое описание.")
        return model_id, previews, data.get("text") or ""
    raise ElevenError(last)


def eleven_save_generated_voice(api_key, generated_voice_id, name, description,
                                labels=None, timeout=120):
    """Сохраняет выбранное превью Voice Design в My Voices. Возвращает объект голоса."""
    payload = {"voice_name": name, "voice_description": description,
               "generated_voice_id": generated_voice_id}
    if labels:
        payload["labels"] = labels
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/text-to-voice",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"xi-api-key": api_key, "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "ShadowingStudio"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise ElevenError(eleven_error_text(e.code, _read_http_error(e))) from None
    except Exception as e:
        raise ElevenError(f"Нет связи с ElevenLabs: {getattr(e, 'reason', e)}") from None


def fetch_british_voices(api_key, model_id=None):
    """Британские голоса, доступные через API на бесплатном тарифе.

    На free-тарифе работают premade-голоса, свои клоны и голоса, созданные через
    Voice Design (category «generated», в том числе на сайте ElevenLabs). Голоса
    из Voice Library (category professional/high_quality) API отклоняет ошибкой
    paid_plan_required, поэтому они не показываются.
    """
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/voices",
        headers={"xi-api-key": api_key, "Accept": "application/json",
                 "User-Agent": "ShadowingStudio"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    out, previews = {}, {}
    for v in data.get("voices", []):
        vid = v.get("voice_id")
        name = v.get("name") or vid
        if not vid:
            continue
        # Только голоса, которые точно работают на бесплатном тарифе
        category = str(v.get("category") or "").lower()
        if category not in ("premade", "cloned", "generated"):
            continue
        labels = v.get("labels") or {}
        accent = str(labels.get("accent") or "").lower()
        lang = str(labels.get("language") or labels.get("locale") or "").lower()
        desc = str(v.get("description") or "").lower()
        is_brit = any(k in accent for k in ("british", "english", "rp", "london", "cockney",
                                             "scottish", "welsh", "irish", "received"))
        is_brit = is_brit or lang in ("en-gb", "en_gb", "british")
        # У голосов Voice Design ярлыков может не быть — смотрим описание (это промт)
        is_brit = is_brit or bool(_BRIT_DESC_RE.search(desc))
        if is_brit:
            key = name if name not in out else f"{name} ({vid[:4]})"
            out[key] = vid
            url = v.get("preview_url") or ""
            if url:
                previews[key] = url
    return out, previews


def fetch_eleven_models(api_key):
    """Модели ElevenLabs, доступные на бесплатном тарифе: [(model_id, название), …]."""
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/models",
        headers={"xi-api-key": api_key, "Accept": "application/json",
                 "User-Agent": "ShadowingStudio"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    out = []
    for m in data if isinstance(data, list) else []:
        mid = m.get("model_id")
        # Оставляем только модели, проверенные на free-тарифе
        if not mid or mid not in ELEVEN_MODELS:
            continue
        if not m.get("can_do_text_to_speech", True):
            continue
        out.append((mid, m.get("name") or ELEVEN_MODELS[mid]))
    return out


def edge_preview_path(voice):
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-]+", "_", voice)
    return PREVIEW_DIR / f"edge_{safe}.mp3"


def ensure_edge_previews(voices, log=None):
    out = {}
    missing = []
    for v in voices:
        p = edge_preview_path(v)
        if p.exists() and p.stat().st_size > 0:
            out[v] = p
        else:
            missing.append(v)
    if not missing:
        return out
    try:
        import edge_tts  # noqa: F401
    except Exception:
        if log:
            log("ℹ Превью Edge недоступны: не установлен edge-tts.")
        return out

    async def gen():
        import edge_tts
        for v in missing:
            try:
                p = edge_preview_path(v)
                await edge_tts.Communicate(EDGE_PREVIEW_TEXT, v).save(str(p))
                if p.exists() and p.stat().st_size > 0:
                    out[v] = p
                    if log:
                        log(f"✔ превью Edge: {v}")
            except Exception as e:
                if log:
                    log(f"⚠ не удалось сделать превью Edge «{v}»: {e}")

    try:
        asyncio.run(gen())
    except Exception as e:
        if log:
            log(f"⚠ превью Edge: {e}")
    return out


def normalize_wipa(s):
    """Нормализует Wiktionary IPA: одна пара слэшей вокруг всей фразы."""
    inner = re.sub(r"\s+", " ", re.sub(r"/+", " ", str(s or ""))).strip()
    return f"/{inner}/" if inner else ""


IPA_CACHE_FILE = APP_DIR / "ipa_cache.json"
_ipa_cache = None


def load_ipa_cache():
    """Словарь слово → IPA, переживает перезапуски программы."""
    global _ipa_cache
    if _ipa_cache is not None:
        return _ipa_cache
    try:
        data = json.loads(IPA_CACHE_FILE.read_text(encoding="utf-8"))
        _ipa_cache = {str(k): str(v) for k, v in data.items()
                      if isinstance(v, str) and v}
    except Exception:
        _ipa_cache = {}
    return _ipa_cache


def save_ipa_cache():
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(IPA_CACHE_FILE,
                          json.dumps(_ipa_cache or {}, ensure_ascii=False))
    except Exception as e:
        log_event(f"Не удалось сохранить кэш IPA: {e}")


def generate_wiktionary_ipa(text):
    words = set(re.findall(r"[a-zA-Z']+", text.lower()))
    if not words:
        return text
    cache = load_ipa_cache()
    words = list(words)
    missing = [w for w in words if not cache.get(w)]
    # Пакетный запрос до 50 слов; уже известные слова берём из кэша
    if missing:
        import wiktionary_ipa as wipa
        for i in range(0, len(missing), 50):
            batch = missing[i:i+50]
            try:
                res = wipa.batch_lookup(batch)
            except Exception:
                continue
            for w, ipa in (res or {}).items():
                if not ipa:
                    continue
                # Несколько вариантов произношения храним строкой, как их ждёт сборка фразы
                if isinstance(ipa, list):
                    ipa = " · ".join(str(x).strip("/") for x in ipa[:2])
                cache[w] = str(ipa)
        if cache:
            save_ipa_cache()
    results = {w: cache.get(w) for w in words if cache.get(w)}

    tokens = re.findall(r"[\w']+|[.,!?;:-]", text.lower())
    ipa_parts = []
    for tok in tokens:
        if re.match(r"[\w']+", tok):
            ipa = results.get(tok)
            if ipa:
                if isinstance(ipa, list):
                    ipa = " · ".join([i.strip("/") for i in ipa[:2]])  # Берем первые 2 варианта
                else:
                    ipa = ipa.strip("/")
                ipa_parts.append(ipa)
            else:
                ipa_parts.append(tok)
        else:
            ipa_parts.append(tok)
    # Одна пара слэшей на всю фразу, без слэшей вокруг отдельных слов
    phrase = re.sub(r"\s+", " ", " ".join(ipa_parts)).strip()
    return f"/{phrase}/" if phrase else text


# --------------------------------------------------------------------------
# Автоустановка недостающих компонентов
# --------------------------------------------------------------------------
def python_exe():
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def have_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def find_ffmpeg():
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    # ffmpeg.exe рядом с программой (как написано в README)
    if (BASE / "ffmpeg.exe").exists() and (BASE / "ffprobe.exe").exists():
        os.environ["PATH"] = str(BASE) + os.pathsep + os.environ.get("PATH", "")
        return True
    for root in (BASE / "ffmpeg", FFMPEG_DIR):
        if root.is_dir():
            for exe in root.rglob("ffmpeg.exe"):
                if (exe.parent / "ffprobe.exe").exists():
                    os.environ["PATH"] = str(exe.parent) + os.pathsep + os.environ.get("PATH", "")
                    return True
    return False


def missing_items():
    items = [m for m in PIP_PACKAGES if not have_module(m)]
    if not find_ffmpeg():
        items.append("ffmpeg")
    return items


def extract_ffmpeg_zip(zpath, dest):
    bindir = Path(dest) / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    found = set()
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            low = name.lower().replace("\\", "/")
            for exe in ("ffmpeg.exe", "ffprobe.exe"):
                if low.endswith("/bin/" + exe):
                    with z.open(name) as src, open(bindir / exe, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    found.add(exe)
    if found != {"ffmpeg.exe", "ffprobe.exe"}:
        raise RuntimeError("в архиве нет ffmpeg.exe / ffprobe.exe")
    return bindir


def download_ffmpeg(report):
    if os.name != "nt":
        raise RuntimeError("ffmpeg не найден. Установите его: sudo apt install ffmpeg (Linux) "
                           "или brew install ffmpeg (Mac).")
    FFMPEG_DIR.mkdir(parents=True, exist_ok=True)
    zpath = FFMPEG_DIR / "download.zip"
    last = None
    for url in FFMPEG_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ShadowingStudio"})
            with urllib.request.urlopen(req, timeout=60) as r, open(zpath, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                while True:
                    buf = r.read(1 << 16)
                    if not buf:
                        break
                    f.write(buf)
                    got += len(buf)
                    if total:
                        report(f"Скачиваю ffmpeg… {min(100, got * 100 // total)}%", min(1.0, got / total))
            report("Распаковываю ffmpeg…", None)
            extract_ffmpeg_zip(zpath, FFMPEG_DIR)
            zpath.unlink(missing_ok=True)
            if not find_ffmpeg():
                raise RuntimeError("после распаковки ffmpeg не найден")
            return
        except Exception as e:
            last = e
            try:
                zpath.unlink(missing_ok=True)
            except Exception:
                pass
    raise RuntimeError(f"не удалось скачать ffmpeg ({last}). Проверьте интернет или установите ffmpeg вручную.")


def pip_install(module, report):
    pkg = PIP_PACKAGES[module]
    report(f"Устанавливаю {pkg}…", None)
    r = subprocess.run(
        [python_exe(), "-m", "pip", "install", "--disable-pip-version-check", pkg],
        capture_output=True, text=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(tail[-1] if tail else "ошибка pip")
    importlib.invalidate_caches()
    if not have_module(module):
        try:
            us = site.getusersitepackages()
            if us not in sys.path:
                sys.path.append(us)
            importlib.invalidate_caches()
        except Exception:
            pass
    if not have_module(module):
        raise RuntimeError("пакет установлен, но не виден — перезапустите программу")


def install_item(item, report):
    if item == "ffmpeg":
        download_ffmpeg(report)
    else:
        pip_install(item, report)


def prepare():
    miss = missing_items()
    if not miss:
        return []

    win = tk.Tk()
    win.title("Shadowing Studio")
    win.configure(bg="#1b1b1b")
    win.geometry("480x215")
    win.resizable(False, False)
    tk.Label(win, text="Первый запуск: готовлю компоненты", bg="#1b1b1b", fg="#e8e8e8",
             font=("Segoe UI Semibold", 12)).pack(anchor="w", padx=22, pady=(20, 2))
    tk.Label(win, text="Это нужно сделать один раз. Нужен интернет.", bg="#1b1b1b", fg="#9d9d9d",
             font=("Segoe UI", 9)).pack(anchor="w", padx=22)
    status = tk.StringVar(value="Проверяю…")
    tk.Label(win, textvariable=status, bg="#1b1b1b", fg="#e8e8e8", font=("Segoe UI", 10)).pack(
        anchor="w", padx=22, pady=(16, 6))
    bar = ttk.Progressbar(win, mode="indeterminate", length=436)
    bar.pack(padx=22)
    bar.start(12)
    cancel = threading.Event()

    def do_cancel():
        cancel.set()
        cancel_btn.configure(state="disabled")
        status.set("Останавливаю установку…")

    cancel_btn = ttk.Button(win, text="Отмена", command=do_cancel)
    cancel_btn.pack(pady=(10, 0))

    q = queue.Queue()
    problems = []

    def worker():
        for item in miss:
            if cancel.is_set():
                problems.append("Установка отменена — часть компонентов не установлена.")
                break
            try:
                install_item(item, lambda t, f=None: q.put(("p", t, f)))
            except Exception as e:
                q.put(("e", f"{LABELS[item]}: {e}"))
        q.put(("end",))

    def poll():
        try:
            while True:
                m = q.get_nowait()
                if m[0] == "p":
                    status.set(m[1])
                    if m[2] is None:
                        if str(bar.cget("mode")) != "indeterminate":
                            bar.configure(mode="indeterminate")
                            bar.start(12)
                    else:
                        bar.stop()
                        bar.configure(mode="determinate", maximum=100)
                        bar["value"] = m[2] * 100
                elif m[0] == "e":
                    problems.append(m[1])
                elif m[0] == "end":
                    win.destroy()
                    return
        except queue.Empty:
            pass
        win.after(100, poll)

    threading.Thread(target=worker, daemon=True).start()
    poll()
    win.mainloop()
    return problems


# --------------------------------------------------------------------------
# Ядро (без интерфейса)
# --------------------------------------------------------------------------
def prepare_job(path):
    chunks, extras, tts_hints = tp.load_ss(path)
    return chunks, extras, tts_hints


# --------------------------------------------------------------------------
# Экспорт для телефона (VLC): mp4 с зашитыми субтитрами + srt
# --------------------------------------------------------------------------
def _srt_time(t):
    t = max(0.0, float(t))
    ms = int(round(t * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(timeline, lang="en"):
    """SRT-субтитры по таймингам: каждый повтор фрагмента — отдельная реплика.

    lang="en" — оригинальный текст, lang="ru" — перевод, lang="notes" — заметки.
    """
    texts = timeline.get("texts") or []
    if lang == "ru":
        source = timeline.get("translation") or {}
    elif lang == "notes":
        source = timeline.get("notes") or {}
    else:
        source = None
    cues = []
    for e in timeline.get("entries", []):
        try:
            i = int(e["i"])
            t0, t2 = float(e["t0"]), float(e["t2"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= i < len(texts):
            continue
        if source is None:
            raw = texts[i]
        else:
            raw = source.get(str(i + 1).zfill(2), "")
            if not str(raw or "").strip() and lang == "ru":
                raw = texts[i]  # нет перевода — показываем английский текст
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if text:
            cues.append((t0, t2, text))
    cues.sort(key=lambda c: c[0])
    out = []
    for n, (t0, t2, text) in enumerate(cues, 1):
        out.append(f"{n}\n{_srt_time(t0)} --> {_srt_time(t2)}\n{text}\n")
    return "\n".join(out)


def _js_json(data):
    """JSON, безопасный для вставки внутрь <script>."""
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def html_escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


PLAYER_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#171512">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="manifest.webmanifest">
<meta name="ss-build" content="__BUILD__">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #171512; --card: #211e19; --line: #3a342c; --text: #f4eee7;
    --muted: #a79d91; --accent: #f08a3c; --accent-ink: #1a120a;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  [hidden] { display: none !important; }
  html, body {
    margin: 0; height: 100%; touch-action: manipulation;
    /* Текст интерфейса не выделяется долгим нажатием: меню и свайпы важнее */
    -webkit-user-select: none; user-select: none; -webkit-touch-callout: none;
  }
  /* Поля ввода — исключение: в них текст должен выделяться как обычно */
  input, textarea, select, [contenteditable="true"] {
    -webkit-user-select: text; user-select: text; -webkit-touch-callout: default;
  }
  body {
    background: var(--bg); color: var(--text);
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    display: flex; flex-direction: column;
    padding: env(safe-area-inset-top) 16px calc(16px + env(safe-area-inset-bottom));
    overscroll-behavior-y: contain;   /* без перезагрузки страницы свайпом сверху вниз */
  }
  header { display: flex; align-items: center; gap: 10px; padding: 14px 0 10px; }
  .title-line {
    flex: 1 1 auto; min-width: 0; display: flex; align-items: center; justify-content: center;
    cursor: pointer;
  }
  .title {
    flex: 0 1 auto; font-size: 14px; font-weight: 600; overflow: hidden;
    white-space: nowrap; background: none; border: 0; padding: 4px 0; margin: 0; color: inherit;
    font-family: inherit; text-align: center; cursor: pointer; min-width: 0;
  }
  .title:active { color: var(--accent); }
  /* Счётчик прослушиваний рядом с названием — как в списке уроков */
  .title-plays {
    flex: 0 0 auto; align-self: flex-start; margin: 2px 0 0 2px;
    font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; line-height: 1;
  }
  .title-plays.is-new { color: #4ecdc4; font-weight: 700; letter-spacing: .02em; }
  /* Длинное название: стоит 3 с, плавно уезжает влево до конца текста,
     стоит и возвращается (см. startTitleMarquee). Двигается только
     внутренний слой — кнопка, логотип и шестерёнка остаются на месте. */
  .mover {
    display: block; width: max-content; white-space: nowrap;
    will-change: transform;
  }
  .title .mover { margin: 0 auto; }
  /* Мягкая подрезка правого края вместо жёсткого обрыва буквы */
  .can-scroll {
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent);
    mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent);
  }
  .can-scroll.is-moving { -webkit-mask-image: none; mask-image: none; }
  .counter { margin-left: auto; font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .logo {
    flex: 0 0 auto; width: 36px; height: 36px; display: grid; place-items: center;
    border-radius: 10px; background: var(--accent); color: var(--accent-ink);
    font-size: 13px; font-weight: 800; letter-spacing: .02em; user-select: none;
  }
  .gear {
    flex: 0 0 auto; display: grid; place-items: center;
    border: 1px solid transparent; border-radius: 8px; background: transparent;
    color: var(--muted); cursor: pointer; padding: 0;
  }
  .gear { width: 32px; height: 32px; }
  .gear svg { width: 18px; height: 18px; }
  .gear:active { background: var(--card); }
  .gear[aria-expanded="true"] { color: var(--accent); border-color: var(--line); background: var(--card); }

  main { flex: 1 1 auto; display: flex; flex-direction: column; justify-content: center; gap: 10px; min-height: 120px; overflow-y: auto; overflow-x: hidden; }
  .phrase-block { display: flex; flex-direction: column; gap: 10px; width: 100%; touch-action: pan-y; }
  .phrase {
    font-size: var(--size, 26px); line-height: 1.35; font-weight: 600;
    text-align: center; overflow-wrap: anywhere;
    transition: color .2s ease;
    touch-action: pan-y;          /* горизонтальный свайп обрабатываем сами */
    /* Выделение — только долгим нажатием на слово (см. обработчик pointerdown).
       Двойной тап остаётся закладкой фразы. */
    user-select: none; -webkit-user-select: none;
    -webkit-touch-callout: none;
    cursor: pointer;
  }
  /* Пока слово выделено долгим нажатием, текст становится выделяемым:
     иначе браузер не отдаёт выделение в буфер обмена и в переводчик.
     touch-action: none — чтобы браузер не увёл жест в прокрутку/нативное
     выделение, пока тянем выделение пальцем. */
  .phrase.selecting {
    user-select: text; -webkit-user-select: text;
    touch-action: none;
  }
  /* Выделение — оранжевым из нашей палитры (как логотип и кнопка Play),
     текст остаётся тёмным и читаемым */
  .phrase.selecting ::selection { background: var(--accent); color: var(--accent-ink); }
  .phrase.selecting::selection { background: var(--accent); color: var(--accent-ink); }
  /* Закладка фразы: подсвечивается только текст */
  .phrase.marked { color: var(--accent); }
  /* Текст скрыт глазиком: вместо слов — большая полупрозрачная иконка */
  .phrase.hidden-text { display: flex; align-items: center; justify-content: center; min-height: 1.35em; }
  .phrase.hidden-text svg { width: 1.6em; height: 1.6em; opacity: .18; }

  /* Режим концентрации: интерфейс гаснет на месте, текст переезжает в центр экрана.
     Элементы остаются в потоке и только теряют прозрачность — поэтому во время
     перехода ничего не «подпрыгивает» и не оказывается над текстом. */
  header, .tracks, .controls, .status {
    transition: opacity .3s ease, transform .3s ease;
  }
  main { transition: padding .3s ease; }
  .phrase-block { transition: transform .3s ease; }
  body.focus header { opacity: 0; transform: translateY(-24px); pointer-events: none; }
  body.focus .tracks { opacity: 0; transform: translateY(24px); pointer-events: none; }
  body.focus .controls { opacity: 0; transform: translateY(24px); pointer-events: none; }
  body.focus .status { opacity: 0; transform: translateY(24px); pointer-events: none; }
  /* Воздух по краям: текст не прилипает к границам экрана.
     overflow: visible — сдвинутый блок не создаёт прокрутку и не обрезается. */
  body.focus { overflow: hidden; }
  body.focus main { padding: 4vh 5vw; overflow: visible; }
  /* Длинная фраза переносится и не вылезает за края экрана */
  body.focus .phrase { overflow-wrap: break-word; word-break: break-word; hyphens: auto; }
  /* Увеличение — через размер шрифта, а не transform: текст переносится по ширине экрана.
     Коэффициент подгоняется под высоту экрана (см. fitFocusText), чтобы текст
     помещался целиком и прокрутка не требовалась. */
  body.focus .phrase { font-size: calc(var(--size, 26px) * var(--focus-k, 1.18)); }
  body.focus .sub { font-size: calc(var(--size, 26px) * var(--focus-k, 1.18) * 0.55); }
  body.focus .sub.ipa { font-size: calc(var(--size, 26px) * var(--focus-k, 1.18) * 0.5); }
  body.focus .sub.notes { font-size: calc(var(--size, 26px) * var(--focus-k, 1.18) * 0.45); }
  /* Зафиксированная горизонталь: телефон повернули в вертикаль, а плеер
     остаётся горизонтальным — весь экран повёрнут на 90°, стороны поменяны */
  html.rot-focus {
    position: fixed; top: 0; left: 0;
    width: var(--rot-w); height: var(--rot-h);
    transform: rotate(90deg) translateY(-100%);
    transform-origin: top left;
    overflow: hidden;
  }
  /* Против часовой: тот же горизонтальный вид, повёрнутый в другую сторону */
  html.rot-focus.rot-ccw {
    transform: rotate(-90deg) translateX(-100%);
  }
  html.rot-focus body { padding: 12px 16px; height: 100%; }
  /* В повёрнутом виде «горизонталь» фразы — это физическая вертикаль экрана:
     touch-action: pan-y отдал бы такой свайп браузеру, поэтому в повёрнутом
     фокусе жесты целиком оставляем плееру (скролла здесь всё равно нет) */
  html.rot-focus, html.rot-focus body,
  html.rot-focus .phrase, html.rot-focus .phrase-block { touch-action: none; }
  /* В повёрнутом виде вертикаль плеера — это физическая ширина (vw),
     а горизонталь — физическая высота (vh): возвращаем те же пропорции полей */
  html.rot-focus body.focus main { padding: 4vw 5vh; }
  /* На время смены ориентации вида переходы выключены — переключение мгновенное */
  html.rot-switching header, html.rot-switching .tracks, html.rot-switching .controls,
  html.rot-switching .status, html.rot-switching main, html.rot-switching .phrase-block {
    transition: none !important;
  }
  /* Отклик в режиме концентрации: плашка внизу по центру, не перехватывает касания */
  .focus-toast {
    position: fixed; left: 50%; bottom: 24px;
    transform: translateX(-50%) translateY(8px);
    display: flex; align-items: center; justify-content: center; gap: 8px;
    min-width: 58px; height: 42px; padding: 0 16px;
    border-radius: 999px; border: 1px solid var(--line);
    background: rgba(33, 30, 25, .92); color: var(--text);
    font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums;
    letter-spacing: .01em; pointer-events: none; opacity: 0; z-index: 40;
    transition: opacity .18s ease, transform .18s ease;
  }
  .focus-toast.shown { opacity: 1; transform: translateX(-50%) translateY(0); }
  .focus-toast svg { width: 18px; height: 18px; }
  .focus-toast .fav { color: var(--accent); font-size: 20px; line-height: 1; }
  .sub { font-size: calc(var(--size, 26px) * 0.55); line-height: 1.4; color: var(--muted); text-align: center; }
  .sub:empty { display: none; }
  .sub.ipa { color: var(--accent); font-size: calc(var(--size, 26px) * 0.5); }
  .sub.notes { font-style: italic; font-size: calc(var(--size, 26px) * 0.45); }

  /* Ряд Rus/IPA/Notes и плашка Explain делят одну ячейку: ряд гаснет,
     плашка проявляется ровно на его месте, в том же стиле кнопок */
  .tracks { display: grid; margin-top: 26px; }
  .tracks > * { grid-area: 1 / 1; min-width: 0; }
  .tracks-row { align-self: center; display: flex; gap: 8px; justify-content: center; flex-wrap: nowrap; }
  .track {
    flex: 1 1 0; min-width: 0; max-width: 96px;
    border: 1px solid var(--line); background: transparent; color: var(--muted);
    border-radius: 999px; padding: 8px 6px; font: inherit; font-size: 13px;
    text-align: center; white-space: nowrap; cursor: pointer;
    transition: opacity .18s ease, transform .18s ease;
  }
  /* Пока текст выделен, ряд Rus/IPA/Notes уступает место плашке Explain */
  body.selecting-text .tracks-row .track { opacity: 0; transform: scale(.96); pointer-events: none; }
  .track[aria-pressed="true"] {
    background: var(--card); border-color: var(--line); color: var(--text); font-weight: 600;
  }
  .track.fav { display: grid; place-items: center; padding: 8px 6px; }
  .track.fav svg { width: 17px; height: 17px; }
  .track.fav[aria-pressed="true"] svg { fill: currentColor; }
  .track.fav:disabled { opacity: .35; cursor: default; }
  /* Петля: зацикливает текущую фразу. Стоит справа в ряду Rus/IPA/Notes */
  .track.loop { flex: 0 0 auto; width: 40px; max-width: 40px; display: grid; place-items: center; padding: 8px 6px; }
  .track.loop svg { width: 17px; height: 17px; }
  .track.loop[aria-pressed="true"] { color: var(--accent); border-color: var(--accent); }

  .controls { position: relative; display: flex; align-items: center; justify-content: center; gap: 26px; padding: 34px 0 4px; }
  .ctrl {
    width: 64px; height: 64px; border-radius: 50%; border: 1px solid var(--line);
    background: var(--card); color: var(--text); display: grid; place-items: center; cursor: pointer;
  }
  .ctrl:active { background: var(--line); }
  .ctrl.play { width: 88px; height: 88px; background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
  /* Режим ознакомления: бирюзовая обводка, появляется плавно */
  .ctrl.play {
    transition: box-shadow .3s ease;
    box-shadow: 0 0 0 0 rgba(78, 205, 196, 0);
  }
  .ctrl.play.preview {
    box-shadow: 0 0 0 3px rgba(78, 205, 196, .95), 0 0 16px rgba(78, 205, 196, .35);
  }
  .ctrl svg { width: 30px; height: 30px; }
  .ctrl.play svg { width: 38px; height: 38px; }

  .settings { display: none; flex-direction: column; gap: 10px; padding-top: 6px; }
  .settings.open { display: flex; }
  /* Попап «урок выполнен»: по центру, не блокирует остальной интерфейс */
  .done-pop {
    position: fixed; inset: 0; z-index: 40;
    display: flex; align-items: center; justify-content: center;
    pointer-events: none;
    opacity: 0; transition: opacity .2s ease;
  }
  /* hidden должен реально убирать попап: иначе невидимая карточка
     в центре экрана перехватывает тапы по фразе */
  .done-pop[hidden] { display: none; }
  .done-pop.show { opacity: 1; }
  .done-card {
    pointer-events: none; cursor: pointer;
    background: var(--card); border: 1px solid var(--line); border-radius: 16px;
    padding: 18px 24px; text-align: center; max-width: 80vw;
    box-shadow: 0 12px 40px rgba(0, 0, 0, .45);
    transform: translateY(8px) scale(.96);
    transition: transform .2s ease;
  }
  .done-pop.show .done-card { pointer-events: auto; transform: translateY(0) scale(1); }
  .done-title { font-size: 17px; font-weight: 700; }
  .done-sub { margin-top: 4px; font-size: 12px; color: var(--muted); }
  .done-actions { display: flex; gap: 8px; justify-content: center; margin-top: 12px; }
  .done-btn {
    border: 1px solid var(--line); background: var(--bg); color: var(--text);
    border-radius: 10px; padding: 9px 16px; font: inherit; font-size: 14px; cursor: pointer;
  }
  .done-btn.primary { background: var(--accent); border-color: var(--accent);
    color: var(--accent-ink); font-weight: 600; }
  .done-btn[hidden] { display: none; }
  /* Practice: вопросы после урока. Оформление то же, что у плеера:
     тёмная тёплая палитра, оранжевый акцент, круглые кнопки и точки прогресса. */
  .practice {
    position: fixed; inset: 0; z-index: 60; display: none; flex-direction: column;
    background: var(--bg); color: var(--text);
    padding: calc(10px + env(safe-area-inset-top)) 16px calc(14px + env(safe-area-inset-bottom));
  }
  .practice.open { display: flex; }
  .practice[hidden] { display: none; }
  .practice-head { display: flex; align-items: center; gap: 10px; min-height: 40px; }
  .practice-headmid {
    flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column;
    align-items: center; gap: 6px;
  }
  /* Значок Practice слева — декоративный, на месте логотипа SS в плеере */
  .practice-logo {
    flex: 0 0 auto; width: 36px; height: 36px; display: grid; place-items: center;
    border-radius: 10px; background: var(--accent); color: var(--accent-ink);
    user-select: none;
  }
  .practice-logo svg { width: 19px; height: 19px; }
  /* Стрелка назад справа — выход из практики */
  .practice-back {
    flex: 0 0 auto; width: 40px; height: 40px; display: grid; place-items: center;
    border: 1px solid var(--line); border-radius: 12px; background: var(--card);
    color: var(--text); font: inherit; cursor: pointer; padding: 0;
  }
  .practice-back svg { width: 20px; height: 20px; }
  .practice-back:active { background: var(--line); }
  /* Название урока и бейдж типа вопроса — в одну строку, как заголовок плеера */
  .practice-title-line {
    display: flex; align-items: center; gap: 7px;
    max-width: 100%; min-width: 0;
  }
  .practice-name {
    min-width: 0; flex: 0 1 auto; overflow: hidden;
    background: none; border: 0; padding: 2px 0; margin: 0;
    color: inherit; font: inherit; font-size: 14px; font-weight: 600;
    white-space: nowrap; cursor: default; text-align: left;
  }
  .practice-name .mover { margin: 0 auto; }
  /* Точки вопросов — как точки повторов в плеере */
  .practice-dots { display: flex; align-items: center; gap: 6px; min-height: 6px; }
  .practice-dots i {
    width: 6px; height: 6px; border-radius: 50%; background: var(--line);
    transition: background .2s ease;
  }
  .practice-dots i.full { background: #4ecdc4; }
  .practice-dots i.partial { background: #e8a04c; }
  .practice-dots i.none { background: #e05a4f; }
  .practice-dots i.current { outline: 1px solid var(--muted); outline-offset: 2px; }
  .practice-body {
    flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
    display: flex; flex-direction: column; gap: 18px; padding: 16px 2px 8px;
    scrollbar-width: none; -ms-overflow-style: none;
    /* Вертикальная прокрутка остаётся браузеру, горизонтальные жесты — свайпу */
    touch-action: pan-y;
  }
  .practice-body::-webkit-scrollbar { width: 0; height: 0; }
  #practice-question {
    display: flex; flex-direction: column; gap: 20px;
    flex: 1 1 auto; min-height: 0;
  }
  /* Вопрос стоит по центру свободной зоны, кнопки ответа — внизу, как Play в плеере */
  .pq-center {
    flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 14px; padding: 10px 0;
  }
  .practice-qwrap {
    width: 100%; display: flex; flex-direction: column;
    align-items: center; gap: 12px; text-align: center;
  }
  .practice-type {
    flex: 0 0 auto; display: inline-block; padding: 3px 10px; border-radius: 999px;
    border: 1px solid var(--line); color: var(--muted);
    font-size: 11px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
  }
  .practice-q {
    max-width: 100%; font-size: 26px; font-weight: 600; line-height: 1.35;
    overflow-wrap: anywhere; cursor: pointer;
    user-select: none; -webkit-user-select: none;
    transition: font-size .2s ease, color .2s ease;
  }
  .practice-q:active { color: var(--accent); }
  /* Переключатель «Type instead / Speak instead» — маленькая кнопка под вопросом */
  .practice-mode-toggle { min-height: 32px; padding: 5px 12px; font-size: 12px; }
  /* После проверки вопрос сворачивается, чтобы не оттеснять обратную связь */
  #practice-question.is-checked .pq-center { flex: 0 0 auto; padding: 0; gap: 0; }
  #practice-question.is-checked .practice-q { font-size: 16px; font-weight: 500; color: var(--muted); cursor: default; }
  #practice-question.is-checked .practice-qwrap { gap: 8px; }
  #practice-question.is-checked .practice-mode-toggle { display: none; }
  #practice-question.is-checked .practice-rec-zone { display: none; }
  .practice-rec-zone {
    flex: 0 0 auto; display: flex; flex-direction: column; align-items: center;
    gap: 12px; padding-bottom: 4px;
  }
  /* Текстовый ответ: вместо микрофона — поле ввода и кнопка проверки */
  .practice-textwrap { width: 100%; display: flex; flex-direction: column; gap: 10px; }
  .practice-textwrap[hidden] { display: none; }
  .practice-textarea {
    width: 100%; min-height: 92px; resize: none;
    border: 1px solid var(--line); border-radius: 14px; background: var(--card);
    color: var(--text); font: inherit; font-size: 15px; line-height: 1.45;
    padding: 12px 14px; box-sizing: border-box;
  }
  .practice-textarea:focus { outline: none; border-color: var(--accent); }
  .practice-textarea::placeholder { color: var(--muted); }
  /* Большая круглая кнопка записи — в ритме круглой кнопки Play */
  .practice-mic {
    width: 88px; height: 88px; border-radius: 50%; padding: 0;
    border: 1px solid var(--accent); background: var(--accent); color: var(--accent-ink);
    display: grid; place-items: center; cursor: pointer;
    transition: background .2s ease, border-color .2s ease, transform .15s ease;
  }
  .practice-mic svg { width: 34px; height: 34px; }
  .practice-mic:active { transform: scale(.95); }
  .practice-mic:disabled { opacity: .45; cursor: default; }
  .practice.recording .practice-mic {
    background: #e05a4f; border-color: #e05a4f; color: #fff;
    animation: practice-pulse 1.7s ease-out infinite;
  }
  @keyframes practice-pulse {
    0% { box-shadow: 0 0 0 0 rgba(224, 90, 79, .5); }
    75% { box-shadow: 0 0 0 18px rgba(224, 90, 79, 0); }
    100% { box-shadow: 0 0 0 0 rgba(224, 90, 79, 0); }
  }
  .practice-rec-status {
    display: flex; align-items: center; justify-content: center; gap: 8px;
    flex-wrap: wrap; min-height: 18px; text-align: center;
    font-size: 13px; color: var(--muted); line-height: 1.4;
  }
  .practice-rec-status.warn { color: #e8a04c; }
  .rec-dot {
    width: 9px; height: 9px; border-radius: 50%; background: #e05a4f;
    animation: rec-blink 1.1s ease-in-out infinite;
  }
  @keyframes rec-blink { 0%, 100% { opacity: 1; } 50% { opacity: .2; } }
  .practice-timer {
    font-size: 15px; font-weight: 600; color: var(--text); font-variant-numeric: tabular-nums;
  }
  /* Прослушивание записи: своя компактная полоса в стиле плеера */
  .practice-player {
    width: 100%; max-width: 420px; display: flex; align-items: center; gap: 12px;
    border: 1px solid var(--line); border-radius: 999px; background: var(--card);
    padding: 7px 14px 7px 7px;
  }
  .practice-playbtn {
    flex: 0 0 auto; width: 40px; height: 40px; border-radius: 50%; padding: 0;
    border: 1px solid var(--accent); background: var(--accent); color: var(--accent-ink);
    display: grid; place-items: center; cursor: pointer;
  }
  .practice-playbtn svg { width: 18px; height: 18px; }
  .practice-track {
    flex: 1 1 auto; height: 24px; display: flex; align-items: center; cursor: pointer;
    touch-action: none;
  }
  .practice-rail { flex: 1 1 auto; height: 3px; border-radius: 2px; background: var(--line); overflow: hidden; }
  .practice-fill { width: 0; height: 100%; border-radius: 2px; background: var(--accent); }
  .practice-time {
    flex: 0 0 auto; font-size: 12px; color: var(--muted);
    font-variant-numeric: tabular-nums; white-space: nowrap;
  }
  .practice-actions { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; justify-content: center; }
  .practice-pill {
    border: 1px solid var(--line); background: transparent; color: var(--text);
    border-radius: 999px; padding: 10px 18px; font: inherit; font-size: 14px;
    min-height: 42px; cursor: pointer;
  }
  .practice-pill:active { background: var(--card); }
  .practice-pill:disabled { opacity: .4; cursor: default; }
  .practice-pill.primary {
    background: var(--accent); border-color: var(--accent);
    color: var(--accent-ink); font-weight: 600;
  }
  .practice-pill.ghost { border-color: transparent; color: var(--muted); }
  .practice-pill.small { padding: 7px 12px; font-size: 13px; min-height: 36px; }
  .practice-pill.with-ico { display: inline-flex; align-items: center; gap: 7px; }
  .practice-pill.with-ico svg { width: 16px; height: 16px; }
  .practice-phrases { display: flex; flex-direction: column; gap: 8px; }
  .practice-phrase .practice-model-text { padding-top: 6px; }
  /* Карточка обратной связи — в духе карточки «урок выполнен» */
  .practice-card {
    border: 1px solid var(--line); border-radius: 16px; background: var(--card);
    padding: 16px; display: flex; flex-direction: column; gap: 12px;
    box-shadow: 0 10px 30px rgba(0, 0, 0, .22);
    animation: practice-rise .2s ease;
  }
  @keyframes practice-rise {
    from { opacity: 0; transform: translateY(8px); }
    to { opacity: 1; transform: none; }
  }
  .practice-cardhead { display: flex; align-items: center; gap: 10px; }
  .practice-step {
    margin-left: auto; white-space: nowrap;
    font-size: 11px; color: var(--muted); letter-spacing: .06em; text-transform: uppercase;
  }
  .practice-badge {
    display: inline-block; padding: 4px 12px; border-radius: 999px;
    font-size: 12px; font-weight: 700; border: 1px solid currentColor;
  }
  .practice-badge.full { color: #4ecdc4; }
  .practice-badge.partial { color: #e8a04c; }
  .practice-badge.none { color: #e05a4f; }
  .practice-sect { display: flex; flex-direction: column; gap: 6px; }
  .practice-h {
    margin: 0; font-size: 11px; font-weight: 600; color: var(--muted);
    letter-spacing: .08em; text-transform: uppercase;
  }
  .practice-said { font-size: 15px; line-height: 1.5; }
  .practice-said mark {
    background: rgba(224, 90, 79, .26); color: #ffd9d4;
    border-bottom: 1px solid #e05a4f; border-radius: 3px; padding: 0 2px;
  }
  .practice-list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; }
  .practice-list li { position: relative; padding-left: 18px; font-size: 14px; line-height: 1.45; }
  .practice-list li::before {
    content: ''; position: absolute; left: 2px; top: .5em;
    width: 6px; height: 6px; border-radius: 50%; background: var(--line);
  }
  .practice-list.full li::before { background: #4ecdc4; }
  .practice-list.missing li::before { background: #e05a4f; }
  .practice-grammar { display: flex; flex-direction: column; gap: 8px; font-size: 14px; line-height: 1.5; }
  .practice-grammar .g { display: flex; flex-direction: column; gap: 2px; }
  .practice-grammar .fix { color: #4ecdc4; }
  .practice-grammar .fix::before { content: '→ '; color: var(--muted); }
  .practice-model { font-size: 15px; line-height: 1.5; }
  /* Строка «Hear a model answer»: кнопка прослушивания и шеврон раскрытия текста */
  .practice-modelrow { display: flex; align-items: center; gap: 8px; }
  .practice-modelrow .practice-pill { flex: 0 1 auto; }
  .practice-model-toggle {
    flex: 0 0 auto; width: 36px; height: 36px; padding: 0; border-radius: 50%;
    border: 1px solid var(--line); background: transparent; color: var(--muted);
    font: inherit; font-size: 12px; cursor: pointer; display: grid; place-items: center;
  }
  .practice-model-toggle:active { background: var(--bg); }
  .practice-model-toggle.open { transform: rotate(180deg); }
  .practice-model-text {
    font-size: 14px; line-height: 1.5; color: var(--text);
    padding-top: 8px; white-space: pre-wrap;
  }
  .practice-tip { font-size: 13px; color: var(--muted); line-height: 1.45; }
  /* Эталонные пункты: раскрывающийся блок, чтобы не удлинять карточку */
  .practice-exp { border-top: 1px solid var(--line); padding-top: 10px; }
  .practice-exp summary {
    list-style: none; cursor: pointer; font-size: 13px; color: var(--accent);
    display: flex; align-items: center; gap: 6px; min-height: 24px;
  }
  .practice-exp summary::-webkit-details-marker { display: none; }
  .practice-exp summary::after { content: '▾'; font-size: 11px; margin-left: auto; }
  .practice-exp[open] summary::after { transform: rotate(180deg); }
  .practice-exp .practice-list { padding-top: 8px; }
  .practice-cardactions {
    display: flex; gap: 10px; align-items: center; flex-wrap: wrap;
    padding-top: 10px; border-top: 1px solid var(--line);
  }
  .practice-cardactions .spacer { flex: 1 1 auto; }
  /* Сводка */
  .practice-summary { display: flex; flex-direction: column; align-items: center; gap: 16px; }
  .practice-hero { font-size: 26px; font-weight: 700; text-align: center; }
  .practice-sumtext { font-size: 13px; color: var(--muted); text-align: center; line-height: 1.5; }
  .practice-stats { display: flex; gap: 10px; flex-wrap: wrap; justify-content: center; }
  .practice-stat {
    min-width: 88px; display: flex; flex-direction: column; align-items: center; gap: 3px;
    border: 1px solid var(--line); border-radius: 14px; background: var(--card); padding: 12px 14px;
  }
  .practice-stat b { font-size: 22px; line-height: 1.1; font-variant-numeric: tabular-nums; }
  .practice-stat span {
    font-size: 11px; color: var(--muted); letter-spacing: .06em; text-transform: uppercase;
  }
  .practice-stat.full b { color: #4ecdc4; }
  .practice-stat.partial b { color: #e8a04c; }
  .practice-stat.none b { color: #e05a4f; }
  .practice-sumlist, .practice-hist { width: 100%; display: flex; flex-direction: column; gap: 8px; }
  .practice-hist-title {
    font-size: 11px; font-weight: 600; color: var(--muted);
    letter-spacing: .08em; text-transform: uppercase; padding-top: 6px;
  }
  .practice-sumrow {
    border: 1px solid var(--line); border-radius: 12px; background: var(--card);
    overflow: hidden; text-align: left;
  }
  .practice-sumrow > button {
    width: 100%; min-height: 44px; display: flex; align-items: center; gap: 10px;
    padding: 12px 14px; background: none; border: 0; color: var(--text);
    font: inherit; font-size: 14px; text-align: left; cursor: pointer;
  }
  .practice-sumrow .dot {
    flex: 0 0 auto; width: 8px; height: 8px; border-radius: 50%; background: var(--line);
  }
  .practice-sumrow .dot.full { background: #4ecdc4; }
  .practice-sumrow .dot.partial { background: #e8a04c; }
  .practice-sumrow .dot.none { background: #e05a4f; }
  .practice-sumrow .q { flex: 1 1 auto; min-width: 0; }
  .practice-sumrow .q small { display: block; color: var(--muted); font-size: 12px; margin-top: 2px; }
  .practice-sumrow .chev { flex: 0 0 auto; color: var(--muted); font-size: 12px; transition: transform .2s ease; }
  .practice-sumrow.open .chev { transform: rotate(180deg); }
  .practice-sumrow .detail { display: none; padding: 0 14px 12px; flex-direction: column; gap: 10px; }
  .practice-sumrow.open .detail { display: flex; }
  .practice-sumrow .detail .practice-said { font-size: 14px; }
  .practice-sumrow .detail .practice-cardactions { padding: 0; }
  .practice-sumrow .detail .practice-pill { min-height: 34px; padding: 6px 12px; font-size: 13px; }
  .done-hint { margin-top: 8px; font-size: 12px; color: var(--accent); }
  .set-link { color: var(--accent); text-decoration: none; }
  .set-link:active { text-decoration: underline; }
  /* Настройки длиннее шторки: прокручиваем их, а не тянем шторку вниз */
  #settings-sheet .settings {
    flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
    scrollbar-width: none; -ms-overflow-style: none;
  }
  #settings-sheet .settings::-webkit-scrollbar { width: 0; height: 0; }
  /* Шторка настроек: группы с подписями, как в приложении */
  .set-group { display: flex; flex-direction: column; gap: 8px; padding: 10px 0; border-bottom: 1px solid var(--line); }
  .set-group:last-of-type { border-bottom: 0; }
  /* Настройки прокручиваются внутри шторки, если не влезают на экран */
  #settings { overflow-y: auto; min-height: 0; padding-top: 0; }
  .set-title { font-size: 11px; color: var(--muted); letter-spacing: .06em; text-transform: uppercase; }
  .set-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .set-row .label { min-width: 62px; }
  .set-row .spacer { flex: 1 1 auto; }
  .set-hint { font-size: 11px; color: var(--muted); line-height: 1.4; }
  .set-hint.warn { color: #e8a04c; }
  .row { display: flex; align-items: center; justify-content: center; gap: 10px; flex-wrap: wrap; }
  .chip {
    border: 1px solid var(--line); background: var(--card); color: var(--text);
    border-radius: 10px; padding: 8px 12px; font: inherit; font-size: 13px; cursor: pointer;
    min-width: 44px;
  }
  .chip:disabled { opacity: .45; cursor: default; }
  .chip.on { border-color: var(--accent); color: var(--accent); }
  /* Маленькие кнопки-стрелки: выбор направления поворота в горизонтальном фокусе */
  .chip.arrow { width: 34px; height: 34px; min-width: 0; padding: 0; display: grid; place-items: center; }
  .chip.arrow svg { width: 17px; height: 17px; }
  .label { font-size: 12px; color: var(--muted); }
  .gh-input {
    flex: 1 1 140px; min-width: 0; border: 1px solid var(--line); background: var(--card);
    color: var(--text); border-radius: 10px; padding: 8px 10px; font: inherit; font-size: 13px;
  }
  .speed { font-variant-numeric: tabular-nums; min-width: 46px; text-align: center; font-size: 13px; }

  .status { flex: 0 0 auto; padding: 10px 0 2px; }
  .status-line {
    position: relative;
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums;
    letter-spacing: 0.01em; margin-bottom: 6px;
  }
  .status-line span { white-space: nowrap; }
  /* Точки повторов: по одной на каждый повтор, загораются по ходу.
     Ряд стоит ровно по центру полосы, независимо от ширины подписей по краям */
  .dots {
    position: absolute; left: 50%; transform: translateX(-50%);
    display: flex; align-items: center; justify-content: center; gap: 6px;
  }
  .dots i {
    width: 6px; height: 6px; border-radius: 50%;
    background: var(--line); transition: background .15s ease;
  }
  .dots i.on { background: var(--muted); }
  .bar { height: 2px; border-radius: 1px; background: var(--line); overflow: hidden; }
  .bar-fill { width: 0; height: 100%; background: var(--accent); border-radius: 1px; }

  /* Меню уроков */
  .sheet {
    position: fixed; inset: 0; z-index: 20; display: none;
    background: rgba(0, 0, 0, .55);
    opacity: 0; transition: opacity .22s ease;
  }
  .sheet.open { display: flex; align-items: flex-end; }
  .sheet.shown { opacity: 1; }
  .sheet-body {
    width: 100%; max-height: 78vh; display: flex; flex-direction: column;
    background: var(--card); border-top: 1px solid var(--line);
    border-radius: 16px 16px 0 0;
    padding: 14px 16px calc(14px + env(safe-area-inset-bottom));
    transform: translateY(100%);
    transition: transform .26s cubic-bezier(.22, .8, .3, 1);
    will-change: transform;
  }
  .sheet.shown .sheet-body { transform: translateY(0); }
  .sheet-body.dragging { transition: none; }
  /* Корзина уезжает вправо, на её место слева приходит список уроков */
  .sheet.shown .sheet-body.slide-out-right {
    transition: transform .16s ease, opacity .16s ease;
    transform: translateX(110%); opacity: 0;
  }
  .sheet.shown .sheet-body.slide-in-left {
    transition: none; transform: translateX(-42%); opacity: 0;
  }
  /* Уроки уезжают влево, справа приходит корзина */
  .sheet.shown .sheet-body.slide-out-left {
    transition: transform .16s ease, opacity .16s ease;
    transform: translateX(-110%); opacity: 0;
  }
  .sheet.shown .sheet-body.slide-in-right {
    transition: none; transform: translateX(42%); opacity: 0;
  }
  /* Ручка: за неё шторка тянется вниз */
  .grab {
    flex: 0 0 auto; height: 18px; margin: -6px 0 2px; display: grid; place-items: center;
    touch-action: none; cursor: grab;
  }
  .grab::before {
    content: ''; width: 38px; height: 4px; border-radius: 2px; background: var(--line);
  }
  .sheet-head {
    position: relative;
    display: flex; align-items: center; gap: 6px;
    font-size: 13px; font-weight: 600;
    min-height: 38px; margin-bottom: 10px;
  }
  .sheet-title {
    position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
    color: var(--muted); font-weight: 600; letter-spacing: .02em; text-align: center;
    max-width: 55%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    pointer-events: none;
  }
  /* Правый блок иконок: сортировка, корзина, череп — прижат к правому краю */
  .head-right { margin-left: auto; display: flex; align-items: center; gap: 6px; }
  .head-btn {
    flex: 0 0 auto; width: 36px; height: 36px; display: grid; place-items: center;
    padding: 0;   /* без этого 28px-череп не центрируется в контентной области 24px */
    border: 0; border-radius: 9px; background: transparent; color: var(--text); cursor: pointer;
    position: relative;
  }
  .head-btn:active { background: var(--line); }
  .head-btn:disabled { opacity: .35; cursor: default; }
  .head-btn:disabled:active { background: transparent; }
  .head-btn svg { width: 22px; height: 22px; }
  .head-btn.on { color: var(--accent); }
  .head-btn.on svg { fill: currentColor; }
  .head-btn.sort { width: 32px; height: 32px; color: var(--muted); opacity: .7; }
  .head-btn.sort svg { width: 18px; height: 18px; }
  .head-btn.sort.on { color: var(--accent); opacity: 1; }
  .head-btn.kill-all { color: #e05c5c; }
  .head-btn.kill-all svg { width: 28px; height: 28px; }
  .head-btn.kill-all:active { background: var(--line); }
  .head-btn.kill-all:disabled { opacity: .35; cursor: default; }
  .head-btn.kill-all:disabled:active { background: transparent; }
  .head-btn .badge {
    position: absolute; top: 0; right: 0; min-width: 15px; height: 15px; padding: 0 3px;
    border-radius: 8px; background: var(--accent); color: var(--accent-ink);
    font-size: 10px; font-weight: 700; line-height: 15px; text-align: center;
  }
  .lessons {
    flex: 1 1 auto; overflow-y: auto; margin: 0 -4px;
    /* Скрываем полосу прокрутки: иначе строки уже шапки и иконки не совпадают по x */
    scrollbar-width: none; -ms-overflow-style: none;
  }
  .lessons::-webkit-scrollbar { width: 0; height: 0; }
  .lesson {
    position: relative; overflow: hidden;
    border-bottom: 1px solid var(--line);
  }
  .lesson:last-child { border-bottom: 0; }
  /* Внутренний слой едет при свайпе и открывает действие под строкой */
  .lesson-inner {
    position: relative; z-index: 1; display: flex; align-items: center; gap: 4px;
    padding: 2px 4px; background: var(--card); touch-action: pan-y;
    transition: transform .18s ease; will-change: transform;
  }
  .lesson-inner.dragging { transition: none; }
  /* Действие под строкой: слева «в корзину», справа «вернуть».
     Цветных подложек нет — при свайпе видна только иконка действия. */
  .lesson-action {
    position: absolute; top: 0; bottom: 0; width: 112px;
    display: flex; align-items: center; gap: 8px; padding: 0 16px;
    color: var(--muted); font-size: 10px; font-weight: 700;
    letter-spacing: .08em; text-transform: uppercase; pointer-events: none;
    background: transparent;
  }
  .lesson-action svg { width: 17px; height: 17px; }
  .lesson-action.trash { left: 0; justify-content: flex-start; color: #c94f45; }
  .lesson-action.restore { right: 0; justify-content: flex-end; color: #4ecdc4; }
  /* Свайп влево в обычном списке: убрать урок из папки в All */
  .lesson-action.root { right: 0; justify-content: flex-end; color: var(--accent); }
  /* Название и счётчик — одна строка: счётчик прилеплен к названию справа.
     Строка тянется на всю ширину, поэтому метаданные и значок остаются справа. */
  .lesson-line {
    flex: 1 1 auto; min-width: 0; display: flex; align-items: center; cursor: pointer;
  }
  .lesson-name {
    flex: 0 1 auto; min-width: 0; text-align: left; font: inherit; font-size: 14px;
    background: none; border: 0; color: var(--text); padding: 12px 0; cursor: pointer;
    overflow: hidden; white-space: nowrap;
  }
  .lesson.current .lesson-name { color: var(--accent); font-weight: 600; }
  /* Счётчик прослушиваний — степенью сразу после названия, как раньше:
     у длинного названия он остаётся справа и не уезжает с прокруткой. */
  .lesson-plays {
    flex: 0 0 auto; align-self: flex-start; margin: 10px 0 0 1px;
    font-size: 10px; color: var(--muted); font-variant-numeric: tabular-nums; line-height: 1;
  }
  /* Бирюзовый «new» — в тон теме, но заметно отличается от счётчика */
  .lesson-plays.is-new { color: #4ecdc4; font-weight: 700; letter-spacing: .02em; }
  /* Длительность и число фраз: мелким серым справа от названия */
  .lesson-meta {
    flex: 0 0 auto; font-size: 10px; color: var(--muted); font-variant-numeric: tabular-nums;
    white-space: nowrap; margin-left: 6px; opacity: .8;
  }
  .lesson-star, .lesson-kill, .lesson-practice {
    flex: 0 0 auto; width: 36px; height: 36px; display: grid; place-items: center;
    border: 0; border-radius: 8px; background: transparent; color: var(--muted); cursor: pointer;
  }
  .lesson-star:active, .lesson-kill:active, .lesson-practice:active {
    background: var(--line); color: var(--text);
  }
  .lesson-star svg, .lesson-kill svg, .lesson-practice svg { width: 18px; height: 18px; }
  .lesson-star.on { color: var(--accent); }
  .lesson-star.on svg { fill: currentColor; }
  .lesson-kill { color: #e05c5c; }
  .lesson-kill:disabled { opacity: .35; cursor: default; }
  .lesson-kill:disabled:active { background: transparent; }
  /* Значок Practice: цвет = состояние последней попытки */
  .lesson-practice.disabled { opacity: .3; cursor: default; }
  .lesson-practice.disabled:active { background: transparent; color: var(--muted); }
  .lesson-practice.new { color: var(--text); }
  .lesson-practice.green { color: #4ecdc4; }
  .lesson-practice.yellow { color: #e8a04c; }
  .lesson-practice.red { color: #e05a4f; }
  .lesson-practice.loading { animation: lesson-pulse 1s ease-in-out infinite; }
  @keyframes lesson-pulse { 0%, 100% { opacity: 1; } 50% { opacity: .3; } }
  .empty { color: var(--muted); font-size: 13px; text-align: center; padding: 22px 0; }
  .sheet-foot { padding-top: 12px; display: flex; gap: 8px; }
  .add-btn {
    flex: 1; border: 1px solid var(--accent); background: var(--accent);
    color: var(--accent-ink); border-radius: 12px; padding: 13px;
    font: inherit; font-size: 14px; font-weight: 600; cursor: pointer;
  }
  .add-btn:active { opacity: .85; }
  .sync-btn {
    border: 1px solid var(--line); background: transparent; color: var(--text);
    border-radius: 12px; padding: 13px 16px; font: inherit; font-size: 14px; cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center; min-width: 52px;
  }
  .sync-btn:active { background: var(--line); }
  .sync-btn svg { width: 18px; height: 18px; }
  .sync-btn .ico-check { display: none; }
  .sync-btn.busy svg { animation: spin 1s linear infinite; }
  .sync-btn.done { border-color: var(--accent); color: var(--accent); }
  .sync-btn.done .ico-sync { display: none; }
  .sync-btn.done .ico-check { display: block; }
  .sync-btn.fail { border-color: #e05c5c; color: #e05c5c; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .sheet-note {
    font-size: 11px; color: var(--muted); text-align: center; padding-top: 8px;
    transition: opacity .6s ease; min-height: 15px;
  }
  .sheet-note.fade { opacity: 0; }

  /* Папки уроков: чипы под шапкой, едут вбок, не сжимаются */
  .folders {
    flex: 0 0 auto; display: flex; align-items: center; gap: 7px;
    margin: 0 -16px 10px; padding: 0 16px;
    overflow-x: auto; scrollbar-width: none; -ms-overflow-style: none;
  }
  .folders::-webkit-scrollbar { width: 0; height: 0; }
  .folders[hidden] { display: none; }
  .folder-chip {
    flex: 0 0 auto; max-width: 46vw; border: 1px solid var(--line);
    background: var(--card); color: var(--text); border-radius: 999px;
    padding: 7px 14px; font: inherit; font-size: 13px; line-height: 1.2;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    cursor: pointer; touch-action: pan-x;
  }
  .folder-chip:active { background: var(--line); }
  .folder-chip.on {
    border-color: var(--accent); color: var(--accent);
    font-weight: 600; background: transparent;
  }
  .folder-chip.add {
    width: 34px; height: 32px; padding: 0; display: grid; place-items: center;
    color: var(--muted); font-size: 19px; font-weight: 400;
  }

  /* Маленькое меню действий: «Move to folder», «Bin» и т.п. */
  .menu-body { max-height: 64vh; }
  .menu-title {
    flex: 0 0 auto; padding: 0 0 10px; text-align: center; font-size: 12px;
    color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  /* Карточка урока над действиями: метаданные и краткое описание (summary) */
  .menu-info {
    flex: 0 1 auto; min-height: 0; overflow-y: auto;
    display: flex; flex-direction: column; gap: 8px; padding: 0 0 12px;
    scrollbar-width: none; -ms-overflow-style: none;
  }
  .menu-info::-webkit-scrollbar { width: 0; height: 0; }
  .menu-meta {
    text-align: center; font-size: 11px; color: var(--muted); letter-spacing: .03em;
  }
  .menu-tags {
    display: flex; flex-wrap: wrap; justify-content: center; gap: 6px;
  }
  .menu-tag {
    padding: 2px 9px; border: 1px solid var(--line); border-radius: 999px;
    color: var(--muted); font-size: 11px; line-height: 1.5; white-space: nowrap;
  }
  .menu-summary {
    padding-left: 10px; border-left: 2px solid var(--accent);
    color: var(--text); font-size: 13px; line-height: 1.45; overflow-wrap: anywhere;
  }
  .menu-gen {
    align-self: center; border: 1px solid var(--accent); background: transparent;
    color: var(--accent); border-radius: 999px; padding: 8px 16px;
    font: inherit; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  .menu-gen:active { background: var(--accent); color: var(--accent-ink); }
  .menu-gen:disabled { opacity: .5; cursor: default; }
  .menu-gen-hint { text-align: center; font-size: 11px; color: var(--muted); line-height: 1.4; }
  .menu-list {
    flex: 1 1 auto; min-height: 0; overflow-y: auto; display: flex;
    flex-direction: column; gap: 7px;
  }
  .menu-item {
    flex: 0 0 auto; display: flex; align-items: center; gap: 12px;
    min-height: 46px; padding: 10px 14px; border: 1px solid var(--line);
    border-radius: 12px; background: var(--card); color: var(--text);
    font: inherit; font-size: 15px; text-align: left; cursor: pointer;
  }
  .menu-item:active { background: var(--line); }
  .menu-item svg { flex: 0 0 auto; width: 18px; height: 18px; color: var(--muted); }
  .menu-item .m-name {
    flex: 1 1 auto; min-width: 0; overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap;
  }
  .menu-item .m-check {
    flex: 0 0 auto; color: var(--accent); font-size: 13px; font-weight: 700;
  }
  .menu-item.danger { color: #e05c5c; border-color: rgba(224, 92, 92, .35); }
  .menu-item.danger svg { color: #e05c5c; }

  /* Предпросмотр текста: быстро глянуть, что внутри, и решить — оставить или удалить */
  .preview-body { height: 76vh; max-height: 76vh; }
  .preview-title {
    flex: 0 0 auto; padding: 0 0 4px; text-align: center; font-size: 16px;
    font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .preview-meta {
    flex: 0 0 auto; padding: 0 0 10px; text-align: center;
    font-size: 11px; color: var(--muted); letter-spacing: .02em;
  }
  .preview-list {
    flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
    scrollbar-width: none; -ms-overflow-style: none;
  }
  .preview-list::-webkit-scrollbar { width: 0; height: 0; }
  .preview-line {
    width: 100%; display: flex; align-items: flex-start; gap: 10px;
    padding: 9px 2px; border: 0; border-bottom: 1px solid var(--line);
    background: none; color: var(--text); font: inherit; text-align: left; cursor: pointer;
  }
  .preview-line:last-child { border-bottom: 0; }
  .preview-line:active { background: var(--line); }
  .preview-num {
    flex: 0 0 24px; padding-top: 3px; text-align: right; font-size: 11px;
    color: var(--muted); font-variant-numeric: tabular-nums;
  }
  .preview-text { flex: 1 1 auto; min-width: 0; font-size: 14px; line-height: 1.4; }
  .preview-ru { display: block; margin-top: 3px; font-size: 12px; color: var(--muted); }
  .preview-actions { flex: 0 0 auto; display: flex; gap: 10px; padding-top: 12px; }
  .preview-actions button {
    min-height: 44px; border-radius: 12px; font: inherit; font-size: 14px; cursor: pointer;
  }
  .preview-open {
    flex: 1 1 auto; border: 1px solid var(--accent); background: var(--accent);
    color: var(--accent-ink); font-weight: 700;
  }
  .preview-open:active { opacity: .85; }
  .preview-delete {
    flex: 0 0 auto; padding: 0 16px; border: 1px solid rgba(224, 92, 92, .45);
    background: transparent; color: #e05c5c;
  }
  .preview-delete:active { background: rgba(224, 92, 92, .12); }
  .preview-empty { padding: 18px 4px; color: var(--muted); font-size: 13px; }

  /* --- Объяснение слова: плашка вместо ряда Rus/IPA/Notes и карточка ------ */
  .sel-chip {
    align-self: center; justify-self: center; max-width: 100%; z-index: 1;
    display: flex; align-items: center; justify-content: center;
    padding: 8px 18px; border-radius: 999px;
    border: 1px solid var(--accent); background: var(--card); color: var(--accent);
    font: inherit; font-size: 13px; font-weight: 600; line-height: 1.35; cursor: pointer;
    opacity: 0; pointer-events: none; transform: scale(.96);
    transition: opacity .18s ease, transform .18s ease;
  }
  .sel-chip.shown { opacity: 1; pointer-events: auto; transform: scale(1); }
  .sel-chip .sel-chip-text { max-width: 100%; text-align: center; overflow-wrap: anywhere; }

  .explain-body { height: 82vh; max-height: 82vh; }
  .explain-head { flex: 0 0 auto; display: flex; align-items: center; gap: 8px; padding: 0 0 8px; }
  .explain-back {
    flex: 0 0 auto; width: 34px; height: 34px; border-radius: 9px;
    border: 1px solid var(--line); background: transparent; color: var(--text);
    font-size: 16px; cursor: pointer;
  }
  .explain-word {
    flex: 1 1 auto; min-width: 0; font-size: 20px; font-weight: 700;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .explain-ipa { margin-left: 8px; font-size: 13px; font-weight: 400; color: var(--muted); white-space: nowrap; }
  .explain-save {
    flex: 0 0 auto; width: 38px; height: 38px; border-radius: 9px;
    border: 1px solid var(--line); background: transparent; color: var(--muted);
    font-size: 18px; line-height: 1; cursor: pointer;
  }
  .explain-save.on { color: var(--accent); border-color: var(--accent); }
  .explain-save:disabled { opacity: .35; cursor: default; }
  .explain-chips { flex: 0 0 auto; display: flex; flex-wrap: wrap; gap: 6px; padding: 0 0 10px; }
  .explain-chips .tag {
    border: 1px solid var(--line); border-radius: 999px; padding: 3px 9px;
    font-size: 10px; color: var(--muted); letter-spacing: .03em;
  }
  .explain-scroll {
    flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
    scrollbar-width: none; -ms-overflow-style: none;
  }
  .explain-scroll::-webkit-scrollbar { width: 0; height: 0; }
  .dict-def { font-size: 15px; line-height: 1.45; }
  .dict-quote {
    margin: 8px 0 6px; padding-left: 10px;
    border-left: 2px solid var(--accent);
    color: var(--text); font-size: 13px; line-height: 1.45;
  }
  .dict-context { margin-top: 6px; font-size: 12px; color: var(--muted); line-height: 1.4; }
  .dict-label {
    margin: 14px 0 6px; font-size: 10px; letter-spacing: .06em;
    text-transform: uppercase; color: var(--muted);
  }
  .dict-chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .dict-chip {
    border: 1px solid var(--line); background: var(--card); color: var(--text);
    border-radius: 999px; padding: 6px 11px; font: inherit; font-size: 13px; cursor: pointer;
  }
  .dict-chip:active { background: var(--line); }
  .dict-chip.ant { color: var(--muted); }
  .dict-colloc { font-size: 13px; line-height: 1.5; }
  .dict-example {
    margin-top: 6px; padding-left: 10px; border-left: 2px solid var(--line);
    font-size: 13px; line-height: 1.45; color: var(--muted);
  }
  .dict-note { margin-top: 10px; font-size: 12px; color: #e8a04c; line-height: 1.4; }
  .dict-error { margin-top: 10px; font-size: 12px; color: #e05c5c; line-height: 1.4; }
  .dict-mini {
    margin-top: 6px; margin-right: 6px; border: 1px solid var(--line);
    background: transparent; color: var(--text); border-radius: 8px;
    padding: 6px 10px; font: inherit; font-size: 12px; cursor: pointer;
  }
  .dict-section { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
  .dict-section h4 {
    margin: 0 0 6px; font-size: 10px; letter-spacing: .06em;
    text-transform: uppercase; color: var(--accent); font-weight: 700;
  }
  .dict-section p { margin: 0 0 6px; font-size: 13px; line-height: 1.45; }
  .dict-sub {
    margin: 9px 0 3px; font-size: 10px; letter-spacing: .06em;
    text-transform: uppercase; color: var(--muted);
  }
  .dict-loading { padding: 8px 0; font-size: 13px; color: var(--muted); }
  .dict-rus { display: flex; flex-direction: column; gap: 5px; }
  .dict-ru-row { display: flex; gap: 8px; align-items: baseline; font-size: 14px; }
  .dict-ru-row .nuance { font-size: 11px; color: var(--muted); }
  .explain-actions { flex: 0 0 auto; display: flex; gap: 8px; padding-top: 10px; }
  .explain-actions button {
    flex: 1 1 0; min-height: 40px; border-radius: 10px; border: 1px solid var(--line);
    background: var(--card); color: var(--text); font: inherit;
    font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .explain-actions button.on { border-color: var(--accent); color: var(--accent); }
  .explain-actions button:disabled { opacity: .4; cursor: default; }
  .explain-actions button[hidden] { display: none; }

  /* --- Look up: свои слова и фразы + история и словарь ------------------- */
  .dict-btn {
    flex: 0 0 auto; min-width: 48px; border: 1px solid var(--line);
    background: transparent; color: var(--text); border-radius: 12px;
    padding: 13px 10px; font: inherit; font-size: 14px; font-weight: 600; cursor: pointer;
  }
  .dict-btn:active { background: var(--line); }
  .lookup-body { height: 72vh; max-height: 72vh; }
  .lookup-title { flex: 0 0 auto; text-align: center; font-size: 12px; color: var(--muted); padding: 0 0 10px; }
  .lookup-row { flex: 0 0 auto; display: flex; gap: 8px; }
  .lookup-input {
    flex: 1 1 auto; min-width: 0; border: 1px solid var(--line); background: var(--bg);
    color: var(--text); border-radius: 12px; padding: 11px 13px;
    font: inherit; font-size: 16px; outline: none;
  }
  .lookup-input:focus { border-color: var(--accent); }
  .lookup-go {
    flex: 0 0 auto; width: 46px; border-radius: 12px; border: 1px solid var(--accent);
    background: var(--accent); color: var(--accent-ink); font: inherit;
    font-size: 18px; font-weight: 700; cursor: pointer;
  }
  .lookup-tabs { flex: 0 0 auto; display: flex; gap: 8px; padding: 10px 0 6px; }
  .lookup-tabs button {
    border: 1px solid var(--line); background: transparent; color: var(--muted);
    border-radius: 999px; padding: 5px 12px; font: inherit; font-size: 12px; cursor: pointer;
  }
  .lookup-tabs button.on { border-color: var(--accent); color: var(--accent); }
  .lookup-list {
    flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain;
    scrollbar-width: none; -ms-overflow-style: none;
  }
  .lookup-list::-webkit-scrollbar { width: 0; height: 0; }
  .lookup-item-row { display: flex; align-items: center; gap: 8px; border-bottom: 1px solid var(--line); }
  .lookup-item {
    flex: 1 1 auto; min-width: 0; text-align: left; background: none; border: 0;
    color: var(--text); font: inherit; padding: 11px 2px; cursor: pointer;
  }
  .lookup-item small {
    display: block; margin-top: 2px; color: var(--muted); font-size: 11px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .lookup-del {
    flex: 0 0 auto; width: 34px; height: 34px; border: 0; background: transparent;
    color: var(--muted); font-size: 15px; cursor: pointer;
  }
  .lookup-empty { padding: 16px 2px; color: var(--muted); font-size: 13px; }

  /* Ввод имени папки: та же шторка, но с полем и двумя кнопками */
  .prompt-body { max-height: none; }
  .prompt-title {
    flex: 0 0 auto; padding: 0 0 10px; text-align: center;
    font-size: 13px; color: var(--muted);
  }
  .prompt-input {
    flex: 0 0 auto; box-sizing: border-box; width: 100%;
    border: 1px solid var(--line); background: var(--bg); color: var(--text);
    border-radius: 12px; padding: 12px 14px; font: inherit; font-size: 16px; outline: none;
  }
  .prompt-input:focus { border-color: var(--accent); }
  .prompt-actions { flex: 0 0 auto; display: flex; gap: 8px; padding-top: 12px; }
  .prompt-actions button {
    flex: 1; padding: 12px; border-radius: 12px; font: inherit;
    font-size: 14px; cursor: pointer;
  }
  .prompt-cancel { border: 1px solid var(--line); background: transparent; color: var(--text); }
  .prompt-cancel:active { background: var(--line); }
  .prompt-ok {
    border: 1px solid var(--accent); background: var(--accent);
    color: var(--accent-ink); font-weight: 600;
  }
  .prompt-ok:active { opacity: .85; }

  /* Список закладок фраз */
  .marks-list { flex: 1 1 auto; overflow-y: auto; margin: 0 -4px; }
  .mark-row {
    display: flex; align-items: flex-start; gap: 8px;
    border-bottom: 1px solid var(--line); padding: 10px 4px;
  }
  .mark-row:last-child { border-bottom: 0; }
  .mark-btn {
    flex: 0 0 auto; width: 34px; height: 34px; display: grid; place-items: center;
    border: 0; border-radius: 8px; background: transparent; color: var(--accent); cursor: pointer;
  }
  .mark-btn:active { background: var(--line); }
  .mark-btn svg { width: 18px; height: 18px; fill: currentColor; }
  .mark-text { flex: 1 1 auto; min-width: 0; }
  .mark-en { font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
  .mark-ru { font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
  .mark-ipa { font-size: 12px; color: var(--accent); overflow-wrap: anywhere; }
  .mark-note { font-size: 12px; color: var(--muted); font-style: italic; overflow-wrap: anywhere; }
  .mark-lesson { font-size: 11px; color: var(--muted); padding-top: 2px; }
</style>
</head>
<body>
<header>
  <span class="logo" aria-hidden="true">SS</span>
  <span class="title-line" id="title-line">
    <button class="title" id="title" title="Lessons: tap for the list, double tap to restart"><span class="mover">__TITLE__</span></button>
    <span class="title-plays" id="title-plays" hidden></span>
  </span>
  <button class="gear" id="gear" aria-label="Settings" aria-expanded="false" aria-controls="settings">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
  </button>
</header>

<main>
  <div class="phrase-block" id="phrase-block">
    <div class="phrase" id="phrase" role="button" tabindex="0" aria-pressed="false" aria-label="Phrase. Double-tap to bookmark, swipe for previous or next"></div>
    <div class="sub ipa" id="sub-ipa"></div>
    <div class="sub" id="sub-ru"></div>
    <div class="sub notes" id="sub-notes"></div>
  </div>
</main>

<div class="tracks" id="tracks">
  <div class="tracks-row">
  <button class="track loop" id="eye" aria-pressed="false" aria-label="Hide text" title="Hide text">
    <svg class="ico-eye" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/></svg>
    <svg class="ico-eye-off" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" hidden><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>
  </button>
  <button class="track" data-track="ru" aria-pressed="false">Rus</button>
  <button class="track" data-track="ipa" aria-pressed="false">IPA</button>
  <button class="track" data-track="notes" aria-pressed="false">Notes</button>
  <button class="track loop" id="loop" aria-pressed="false" aria-label="Loop this phrase" title="Loop this phrase">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>
  </button>
  </div>
  <button class="sel-chip" id="sel-chip" type="button">
    <span class="sel-chip-text" id="sel-chip-text">Explain</span>
  </button>
</div>

<div class="controls">
  <button class="ctrl" id="prev" aria-label="Previous phrase">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="19 20 9 12 19 4 19 20"/><line x1="5" y1="19" x2="5" y2="5"/></svg>
  </button>
  <button class="ctrl play" id="play" aria-label="Play">
    <svg id="playIcon" viewBox="0 0 24 24" fill="currentColor"><polygon points="7 4 20 12 7 20 7 4"/></svg>
  </button>
  <button class="ctrl" id="next" aria-label="Next phrase">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 4 15 12 5 20 5 4"/><line x1="19" y1="5" x2="19" y2="19"/></svg>
  </button>
</div>

<div class="sheet" id="settings-sheet" role="dialog" aria-modal="true" aria-label="Settings">
  <div class="sheet-body" tabindex="-1">
    <div class="grab" id="settings-grab"></div>
    <div class="sheet-head">
      <span class="sheet-title">Settings</span>
    </div>
    <div class="settings open" id="settings">
      <div class="set-group">
        <div class="set-title">Playback</div>
        <div class="set-row">
          <span class="label">Speed</span>
          <button class="chip" id="slower" aria-label="Slower">−</button>
          <span class="speed" id="speed">100%</span>
          <button class="chip" id="faster" aria-label="Faster">+</button>
        </div>
        <div class="set-row">
          <span class="label">Repeats</span>
          <button class="chip" id="rep-less" aria-label="Fewer repeats">−</button>
          <span class="speed" id="repeats">3</span>
          <button class="chip" id="rep-more" aria-label="More repeats">+</button>
        </div>
        <div class="set-row">
          <span class="label">Pause</span>
          <button class="chip" id="pause-less" aria-label="Shorter pause">−</button>
          <span class="speed" id="pause">20%</span>
          <button class="chip" id="pause-more" aria-label="Longer pause">+</button>
        </div>
        <div class="set-hint" id="clean-hint" hidden>Old lesson: repeats and pauses are already inside the audio. Rebuild it in the app to change them.</div>
      </div>

      <div class="set-group">
        <div class="set-title">Text</div>
        <div class="set-row">
          <span class="label">Size</span>
          <button class="chip" id="smaller" aria-label="Smaller">A−</button>
          <button class="chip" id="bigger" aria-label="Bigger">A+</button>
        </div>
      </div>

      <div class="set-group">
        <div class="set-title">Bookmarks</div>
        <div class="set-row">
          <button class="chip" id="marks-lesson" aria-label="Download bookmarks of this lesson">Lesson marks</button>
          <button class="chip" id="marks-all" aria-label="Download bookmarks of all lessons">All marks</button>
        </div>
      </div>

      <div class="set-group" id="vault-group">
        <div class="set-title">Cloud tokens</div>
        <div class="set-row">
          <button class="chip" id="vault-unlock">Unlock from vault</button>
          <button class="chip" id="vault-forget">Forget password</button>
        </div>
        <div class="set-hint" id="vault-status">Tokens are kept in vault.json made on your computer.</div>
      </div>

      <div class="set-group">
        <div class="set-title">Practice</div>
        <div class="set-row">
          <button class="chip" id="practice-soft" aria-pressed="true">Soft feedback</button>
          <button class="chip" id="practice-strict" aria-pressed="false">Strict feedback</button>
        </div>
        <div class="set-hint" id="practice-mode-hint"></div>
      </div>

      <div class="set-group">
        <div class="set-title">App</div>
        <div class="set-row">
          <button class="chip" id="auto-focus" aria-pressed="false">Focus in landscape</button>
          <span class="set-hint">Turn it on when you rotate the phone sideways</span>
        </div>
        <div class="set-row">
          <button class="chip" id="h-focus" aria-pressed="false">Horizontal focus</button>
          <button class="chip arrow" id="h-focus-ccw" aria-pressed="false" aria-label="Rotate counterclockwise" title="Rotate counterclockwise">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>
          </button>
          <button class="chip arrow" id="h-focus-cw" aria-pressed="false" aria-label="Rotate clockwise" title="Rotate clockwise">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
          </button>
        </div>
        <div class="set-hint">Always keeps the focus view horizontal, whatever the phone position. Pick the turn direction with the arrows.</div>
        <div class="set-row">
          <button class="chip" id="app-update" aria-label="Check for a new player version">Check for updates</button>
        </div>
        <div class="set-hint" id="app-status">Player version: <span id="app-ver">—</span></div>
        <div class="set-hint" id="app-remote" hidden>On the server: <span id="app-remote-ver">—</span></div>
      </div>
    </div>
  </div>
</div>

<div class="status">
  <div class="status-line">
    <span id="st-phrase" aria-live="polite">1 / 1</span>
    <span class="dots" id="st-dots" aria-hidden="true"></span>
    <span id="st-time">0:00 / 0:00</span>
  </div>
  <div class="bar" id="bar" role="progressbar" aria-label="Lesson progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><div class="bar-fill" id="bar-fill"></div></div>
</div>

<!-- Отклик в режиме концентрации: тап — пауза/плей, свайп — номер фразы -->
<div class="focus-toast" id="focus-toast" aria-hidden="true"></div>

<audio id="audio" preload="auto"></audio>

<!-- Попап «урок выполнен»: по центру, закрывается тапом, кнопкой Close или Esc -->
<div class="done-pop" id="done-pop" hidden>
  <div class="done-card" id="done-card" role="dialog" aria-label="Lesson completed">
    <div class="done-title">Lesson completed</div>
    <div class="done-sub" id="done-count"></div>
    <div class="done-hint" id="done-practice-hint" hidden>New: answer questions about this lesson out loud.</div>
    <div class="done-actions">
      <button class="done-btn primary" id="done-practice" hidden>Practice</button>
      <button class="done-btn" id="done-close">Close</button>
    </div>
  </div>
</div>

<!-- Practice: вопросы по уроку, ответы голосом и обратная связь -->
<div class="practice" id="practice" hidden role="dialog" aria-modal="true" aria-label="Practice">
  <div class="practice-head">
    <span class="practice-logo" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v1a7 7 0 0 0 14 0v-1"/><path d="M12 18v4"/></svg>
    </span>
    <div class="practice-headmid">
      <div class="practice-title-line">
        <button class="practice-name" id="practice-name" tabindex="-1" aria-label="Lesson title"><span class="mover" id="practice-name-mover"></span></button>
      </div>
      <div class="practice-dots" id="practice-dots" aria-hidden="true"></div>
    </div>
    <button class="practice-back" id="practice-back" aria-label="Leave practice" title="Leave practice">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 20V6a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v14"/><path d="M2 20h20"/><path d="M14 12h.01"/></svg>
    </button>
  </div>
  <div class="practice-body" id="practice-body" tabindex="-1">
    <div id="practice-question">
      <div class="pq-center">
        <div class="practice-qwrap">
          <span class="practice-type" id="practice-type"></span>
          <div class="practice-q" id="practice-qtext" role="button" tabindex="0" aria-label="Question. Tap to hear it again"></div>
        </div>
        <button class="practice-pill ghost practice-mode-toggle" id="practice-mode-toggle">Type instead</button>
      </div>
      <div class="practice-rec-zone">
        <button class="practice-mic" id="practice-record" aria-label="Record answer">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v1a7 7 0 0 0 14 0v-1"/><path d="M12 18v4"/></svg>
        </button>
        <div class="practice-textwrap" id="practice-textwrap" hidden>
          <textarea class="practice-textarea" id="practice-text" rows="3" placeholder="Your answer"></textarea>
          <button class="practice-pill primary" id="practice-text-check">Check answer</button>
        </div>
        <div class="practice-rec-status" id="practice-rec-status" aria-live="polite">
          <span class="rec-dot" id="practice-rec-dot" hidden></span>
          <span class="practice-timer" id="practice-rec-timer" hidden>0:00</span>
          <span id="practice-rec-text"></span>
        </div>
        <div class="practice-actions">
          <button class="practice-pill" id="practice-pause" hidden>Pause</button>
        </div>
        <div class="practice-player" id="practice-player" hidden>
          <button class="practice-playbtn" id="practice-play" aria-label="Play answer">
            <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>
          </button>
          <div class="practice-track" id="practice-track">
            <div class="practice-rail"><div class="practice-fill" id="practice-fill"></div></div>
          </div>
          <span class="practice-time" id="practice-time">0:00</span>
        </div>
        <audio class="practice-audio" id="practice-audio" playsinline hidden></audio>
        <div class="practice-actions" id="practice-check-row" hidden>
          <button class="practice-pill primary" id="practice-check" disabled>Check answer</button>
        </div>
      </div>
      <div id="practice-feedback" hidden aria-live="polite"></div>
    </div>
    <div id="practice-summary" hidden>
      <div class="practice-summary">
        <div class="practice-hero">Practice complete</div>
        <div class="practice-sumtext" id="practice-summary-text"></div>
        <div class="practice-stats" id="practice-summary-stats"></div>
        <div class="practice-sumlist" id="practice-summary-list"></div>
        <div class="practice-actions">
          <button class="practice-pill" id="practice-weak" hidden>Retry weak</button>
          <button class="practice-pill" id="practice-restart">Practice again</button>
          <button class="practice-pill primary" id="practice-done">Close</button>
        </div>
        <div class="practice-hist" id="practice-history" hidden></div>
      </div>
    </div>
  </div>
</div>

<div class="sheet" id="sheet" role="dialog" aria-modal="true" aria-label="Lessons">
  <div class="sheet-body" tabindex="-1">
    <div class="grab" id="sheet-grab"></div>
    <div class="sheet-head">
      <button class="head-btn" id="fav-filter" aria-pressed="false" title="Favorites only" aria-label="Favorites only">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
      </button>
      <span class="sheet-title" id="sheet-title"></span>
      <div class="head-right">
        <button class="head-btn sort" id="sort-btn" title="Sort: by date added" aria-label="Sort">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 4v16"/><polyline points="3 8 7 4 11 8"/><path d="M17 20V4"/><polyline points="13 16 17 20 21 16"/></svg>
        </button>
        <button class="head-btn" id="trash-open" title="Trash" aria-label="Trash">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
          <span class="badge" id="trash-badge" hidden>0</span>
        </button>
        <button class="head-btn kill-all" id="trash-kill-all" title="Delete all" aria-label="Delete all lessons in the bin" hidden>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a8 8 0 0 0-8 8c0 2.6 1.2 4.4 3 5.6V19a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1v-3.4c1.8-1.2 3-3 3-5.6a8 8 0 0 0-8-8z"/><circle cx="9" cy="11" r="1.4"/><circle cx="15" cy="11" r="1.4"/><path d="M10 20v-2M14 20v-2"/></svg>
        </button>
      </div>
    </div>
    <div class="folders" id="folders" hidden></div>
    <div class="lessons" id="lessons"></div>
    <div class="sheet-foot">
      <button class="dict-btn" id="dict-open" title="Look up a word or phrase" aria-label="Look up a word or phrase">Aa</button>
      <button class="add-btn" id="add">Add</button>
      <button class="sync-btn" id="sync" title="Load lessons uploaded from the computer" aria-label="Sync lessons">
        <svg class="ico-sync" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>
        <svg class="ico-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>
      </button>
    </div>
    <div class="sheet-note" id="sheet-note">Lesson files: .lesson</div>
  </div>
</div>

<div class="sheet" id="marks-sheet" role="dialog" aria-modal="true" aria-label="Bookmarks">
  <div class="sheet-body" tabindex="-1">
    <div class="grab" id="marks-grab"></div>
    <div class="sheet-head">
      <span class="sheet-title" id="marks-title">Marks</span>
    </div>
    <div class="marks-list" id="marks-list"></div>
    <div class="sheet-foot">
      <button class="add-btn" id="marks-download">Download</button>
    </div>
    <div class="sheet-note" id="marks-note"></div>
  </div>
</div>

<div class="sheet" id="menu-sheet" role="dialog" aria-modal="true" aria-label="Actions">
  <div class="sheet-body menu-body">
    <div class="grab" id="menu-grab"></div>
    <div class="menu-title" id="menu-title"></div>
    <div class="menu-info" id="menu-info" hidden>
      <div class="menu-meta" id="menu-meta"></div>
      <div class="menu-tags" id="menu-tags" hidden></div>
      <div class="menu-summary" id="menu-summary" hidden></div>
      <button class="menu-gen" id="menu-gen" type="button" hidden>Generate summary</button>
      <div class="menu-gen-hint" id="menu-gen-hint" hidden>Add a DeepSeek API key in Settings to generate summaries.</div>
    </div>
    <div class="menu-list" id="menu-list"></div>
  </div>
</div>

<div class="sheet" id="preview-sheet" role="dialog" aria-modal="true" aria-label="Lesson text">
  <div class="sheet-body preview-body">
    <div class="grab" id="preview-grab"></div>
    <div class="preview-title" id="preview-title"></div>
    <div class="preview-meta" id="preview-meta"></div>
    <div class="preview-list" id="preview-list"></div>
    <div class="preview-actions">
      <button class="preview-open" id="preview-open" type="button">Open lesson</button>
      <button class="preview-delete" id="preview-delete" type="button">Move to bin</button>
    </div>
  </div>
</div>

<!-- Объяснение слова/фразы: простой английский, Rus/Origin/Meaning map -->
<div class="sheet" id="explain-sheet" role="dialog" aria-modal="true" aria-label="Word explanation">
  <div class="sheet-body explain-body">
    <div class="grab" id="explain-grab"></div>
    <div class="explain-head">
      <button class="explain-back" id="explain-back" type="button" aria-label="Back" hidden>←</button>
      <div class="explain-word"><span id="explain-word"></span><span class="explain-ipa" id="explain-ipa"></span></div>
      <button class="explain-save" id="explain-save" type="button"
              title="Save to My words" aria-label="Save to My words" aria-pressed="false">☆</button>
    </div>
    <div class="explain-chips" id="explain-chips"></div>
    <div class="explain-scroll" id="explain-scroll">
      <div id="explain-base"></div>
      <div id="explain-sections"></div>
    </div>
    <div class="explain-actions">
      <button id="explain-rus" type="button">Rus</button>
      <button id="explain-origin" type="button">Origin</button>
      <button id="explain-map" type="button">Meaning map</button>
    </div>
  </div>
</div>

<!-- Свои слова и фразы: ввод, история, мой словарь -->
<div class="sheet" id="lookup-sheet" role="dialog" aria-modal="true" aria-label="Look up">
  <div class="sheet-body lookup-body">
    <div class="grab" id="lookup-grab"></div>
    <div class="lookup-title">Look up a word or phrase</div>
    <div class="lookup-row">
      <input class="lookup-input" id="lookup-input" type="text" maxlength="120"
             autocomplete="off" spellcheck="false" enterkeyhint="search"
             aria-label="Word or phrase">
      <button class="lookup-go" id="lookup-go" type="button" aria-label="Explain">→</button>
    </div>
    <div class="lookup-tabs">
      <button id="lookup-recent" type="button" class="on">Recent</button>
      <button id="lookup-saved" type="button">Saved</button>
    </div>
    <div class="lookup-list" id="lookup-list"></div>
  </div>
</div>

<div class="sheet" id="prompt-sheet" role="dialog" aria-modal="true" aria-label="Folder name">
  <div class="sheet-body prompt-body">
    <div class="grab" id="prompt-grab"></div>
    <div class="prompt-title" id="prompt-title">New folder</div>
    <input class="prompt-input" id="prompt-input" type="text" maxlength="40"
           autocomplete="off" enterkeyhint="done" aria-label="Folder name">
    <div class="prompt-actions">
      <button class="prompt-cancel" id="prompt-cancel" type="button">Cancel</button>
      <button class="prompt-ok" id="prompt-ok" type="button">Save</button>
    </div>
  </div>
</div>
<input type="file" id="file" accept=".lesson" multiple hidden>

<script>
const audio = document.getElementById('audio');
const phraseEl = document.getElementById('phrase');
const phraseBlock = document.getElementById('phrase-block');
const subEls = {
  ipa: document.getElementById('sub-ipa'),
  ru: document.getElementById('sub-ru'),
  notes: document.getElementById('sub-notes'),
};
const playIcon = document.getElementById('playIcon');
const playBtn = document.getElementById('play');
const speedEl = document.getElementById('speed');
const stPhrase = document.getElementById('st-phrase');
const stTime = document.getElementById('st-time');
const stDots = document.getElementById('st-dots');
const barFill = document.getElementById('bar-fill');
const barEl = document.getElementById('bar');
const titleBtn = document.getElementById('title');
const titleLine = document.getElementById('title-line');
const titlePlays = document.getElementById('title-plays');
const eyeBtn = document.getElementById('eye');
const loopBtn = document.getElementById('loop');
const sheet = document.getElementById('sheet');
const previewSheet = document.getElementById('preview-sheet');
const explainSheet = document.getElementById('explain-sheet');
const lookupSheet = document.getElementById('lookup-sheet');
const selChip = document.getElementById('sel-chip');
const lessonsEl = document.getElementById('lessons');
const fileInput = document.getElementById('file');

const SIZES = [22, 26, 32];
const SPEEDS = [0.75, 0.8, 0.85, 0.9, 0.95, 1, 1.05, 1.1, 1.15, 1.2, 1.25];
const TRACKS = ['ru', 'ipa', 'notes'];
const LAST_KEY = 'ss-player:last';
const POS_KEY = 'ss-player:pos:';   // + ключ урока → номер фразы, на которой остановились

// Practice: распознавание речи и оценка ответа
const GROQ_URL = 'https://api.groq.com/openai/v1/audio/transcriptions';
const GROQ_MODEL = 'whisper-large-v3-turbo';
const DEEPSEEK_URL = 'https://api.deepseek.com/chat/completions';
const DEEPSEEK_MODEL = 'deepseek-chat';
const GROQ_KEY_STORE = 'ss-player:groq-key';
const DEEPSEEK_KEY_STORE = 'ss-player:deepseek-key';
const PRACTICE_MODE_STORE = 'ss-player:practice-mode';
const PRACTICE_DEFAULTS = {
  soft: 'You are a friendly English tutor. The student has just listened to a short text '
    + 'and answered a comprehension question out loud. Judge the answer by meaning, not '
    + 'by exact wording. Ignore spelling, capitalization and speech-recognition errors. '
    + 'Be encouraging: start with what the student got right, then mention at most one or '
    + 'two important gaps. For grammar, point out at most two clear errors that change or '
    + 'obscure meaning; skip small slips. Finish with one short, practical tip.',
  strict: 'You are a strict but fair English teacher. The student has just listened to a short '
    + 'text and answered a comprehension question out loud. Judge the answer by meaning, not '
    + 'by exact wording. Speech-recognition errors are not the student\\'s mistakes; ignore '
    + 'them. List every important gap in content. For grammar, list up to four clear errors '
    + 'with a correction. Do not praise unless the answer is genuinely strong. Finish with '
    + 'one precise recommendation.',
};
const PRACTICE_HINT_STORE = 'ss-player:practice-hint';
const PRACTICE_MIN_MS = 1500;      // короче — случайное нажатие, а не ответ
const PRACTICE_SILENCE_MS = 6000;  // столько тишины — и подсказываем про микрофон
const PRACTICE_MAX_MS = 60000;     // длиннее минуты не записываем
const PRACTICE_SCHEMA = '\\n\\nReturn only a JSON object with this exact shape:\\n'
  + '{"coverage":"full|partial|none","covered":["short point"],"missing":["short point"],'
  + '"grammar":[{"quote":"exact words from the transcript","issue":"what is wrong",'
  + '"fix":"how to say it correctly"}],'
  + '"better":"a natural model answer in 1-3 sentences","tip":"one short piece of advice"}\\n'
  + 'Use English only. Keep every string short. Do not add markdown. '
  + 'The quote must be copied exactly from the student transcript.';

// Текущий урок: данные фраз и звук
let DATA = { title: '', key: '', duration: 0, phrases: [] };
let audioUrl = null;
// Фоновый трек для экрана блокировки: повторы и паузы уже вклеены в звук.
let bgUrl = null;
let bgBlob = null;
const bgAudio = new Audio();
bgAudio.preload = 'auto';
// Трек ознакомления: каждая фраза один раз, пауза 50% — тоже для блокировки
let pvUrl = null;
let pvBlob = null;
const pvAudio = new Audio();
pvAudio.preload = 'auto';
let backgroundMode = false;
let previewBgMode = false;   // звучит трек ознакомления, а не практики
let continuousMode = false;
// Вопросы Practice для текущего урока (null — практики нет)
let currentQuiz = null;
let practicePrompts = null;

const state = {
  i: 0,
  tracks: { ru: false, ipa: false, notes: false },
  auto: true,
  size: 1,
  speed: 1,
  repeats: 3,      // сколько раз звучит каждая фраза
  pause: 20,       // пауза после фразы, % от её длины
  preview: false,  // режим ознакомления: подряд, без повторов и пауз
  hidden: false,   // текст фразы скрыт (глазик в шапке)
  loop: false,     // зациклить текущую фразу
  autoFocus: false, // включать режим концентрации в горизонтальной ориентации
  hFocus: false,     // всегда показывать концентрацию горизонтально, при любой ориентации
  hFocusDir: 'cw',   // направление поворота: 'cw' — по часовой, 'ccw' — против
  playing: false,
  settings: false,
  rep: 0,          // текущий повтор фразы (с 0)
  phase: 'speech', // 'speech' — звучит фраза, 'pause' — идёт пауза
  pauseUntil: 0,   // время, когда закончится пауза
};

// Закладки фраз: marks[i] === true. Хранятся в памяти телефона и в файле
// .lesson на GitHub (поле marks), чтобы пережить смену устройства.
let marks = [];

function loadMarks() {
  marks = [];
  const src = DATA && Array.isArray(DATA.marks) ? DATA.marks : [];
  for (let i = 0; i < DATA.phrases.length; i++) marks.push(!!src[i]);
}

function isMarked(i) { return !!marks[i]; }

function markCount() { return marks.reduce((n, v) => n + (v ? 1 : 0), 0); }

// Двойной тап по английскому тексту: поставить или снять закладку
function toggleMark(i) {
  if (!DATA.key || i < 0 || i >= DATA.phrases.length) return;
  marks[i] = !marks[i];
  if (!Array.isArray(DATA.marks)) DATA.marks = [];
  DATA.marks[i] = marks[i];
  render();
  pushMarks(i, marks[i]);
}

// Закладки уходят в marks.json на GitHub — тогда их видно на любом устройстве.
// В очередь кладём только изменённые фразы: чужие закладки при слиянии не
// теряются. Запись откладывается на 1,2 с: серия тапов не шлёт запрос на каждый.
let marksTimer = null;

function pushMarks(i, value) {
  const key = DATA.key;
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  const valueArr = marks.slice();
  dbPatch(key, { marks: valueArr }).catch(e => {
    note('Could not save bookmarks on this device: ' + (e.message || e));
  });
  if (item.data) item.data.marks = valueArr.slice();
  const diff = {};
  diff[i] = !!value;
  queueLessonPatch(key, { marks: diff, n: DATA.phrases.length });
  if (marksTimer) clearTimeout(marksTimer);
  marksTimer = setTimeout(() => { marksTimer = null; flushMarks(); }, 1200);
}

async function flushMarks() {
  if (marksTimer) { clearTimeout(marksTimer); marksTimer = null; }
  if (!outboxLessonCount()) return;
  if (!hasToken() || !gh.repo) return;   // очередь останется до появления токена
  let ok = false;
  try {
    ok = await flushOutbox();
  } catch (e) { ok = false; }
  note(ok ? 'Bookmarks saved to GitHub'
    : 'Saved on this device, but not written to GitHub');
}

// --- Настройки плеера (общие для всех уроков) ---
function load() {
  try {
    const saved = JSON.parse(localStorage.getItem('ss-player:settings') || '{}');
    if (saved.tracks && typeof saved.tracks === 'object') {
      TRACKS.forEach(k => { if (typeof saved.tracks[k] === 'boolean') state.tracks[k] = saved.tracks[k]; });
    }
    if (typeof saved.auto === 'boolean') state.auto = saved.auto;
    if (Number.isInteger(saved.size) && saved.size >= 0 && saved.size < SIZES.length) state.size = saved.size;
    if (typeof saved.speed === 'number' && SPEEDS.includes(saved.speed)) state.speed = saved.speed;
    if (Number.isInteger(saved.repeats) && saved.repeats >= 1 && saved.repeats <= 10) state.repeats = saved.repeats;
    if (Number.isInteger(saved.pause) && saved.pause >= 0 && saved.pause <= 300) state.pause = saved.pause;
    if (typeof saved.hidden === 'boolean') state.hidden = saved.hidden;
    if (typeof saved.loop === 'boolean') state.loop = saved.loop;
    if (typeof saved.autoFocus === 'boolean') state.autoFocus = saved.autoFocus;
    if (typeof saved.hFocus === 'boolean') state.hFocus = saved.hFocus;
    if (saved.hFocusDir === 'cw' || saved.hFocusDir === 'ccw') state.hFocusDir = saved.hFocusDir;
  } catch (e) {}
}

function save() {
  try {
    localStorage.setItem('ss-player:settings', JSON.stringify({
      tracks: state.tracks, auto: state.auto, size: state.size, speed: state.speed,
      repeats: state.repeats, pause: state.pause,
      hidden: state.hidden, loop: state.loop, autoFocus: state.autoFocus,
      hFocus: state.hFocus, hFocusDir: state.hFocusDir,
    }));
  } catch (e) {}
}

function phrase() { return DATA.phrases[state.i] || { en: '', ru: '', notes: '', ipa: '', t0: 0, t1: 0 }; }

function fmt(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m + ':' + String(s).padStart(2, '0');
}

function total() {
  const d = audio.duration;
  if (isFinite(d) && d > 0) return d;
  return DATA.duration || 0;
}

// Реальная длина урока: повторы, паузы и скорость воспроизведения.
// Скорость ускоряет только речь; пауза — реальное время и от скорости не зависит.
// Для уроков формата 1 повторы и паузы уже вклеены в звук — считаем как есть.
function lessonPlan() {
  const speed = state.speed || 1;
  const reps = isClean() ? state.repeats : 1;
  const pause = isClean() ? state.pause : 0;
  let speech = 0, pauses = 0;
  DATA.phrases.forEach((p, idx) => {
    const d = phraseSpan(p, idx);
    speech += d * reps;
    pauses += d * pause / 100 * reps;
  });
  return { speech, pauses, total: speech / speed + pauses };
}

// Сколько секунд урока прошло до текущей фразы (с учётом повторов и пауз)
function elapsedBefore(i) {
  const speed = state.speed || 1;
  const reps = isClean() ? state.repeats : 1;
  const pause = isClean() ? state.pause : 0;
  let speech = 0, pauses = 0;
  for (let k = 0; k < i && k < DATA.phrases.length; k++) {
    const p = DATA.phrases[k];
    const d = phraseSpan(p, k);
    speech += d * reps;
    pauses += d * pause / 100 * reps;
  }
  return speech / speed + pauses;
}

// Показанная позиция урока. Во время прослушивания только растёт:
// на стыке фраз и пауз расчёт может на миг дать меньше, и полоса дёргалась бы.
let shownPos = 0;

// Статус обновляется до 16 раз в секунду. DOM и aria трогаем только когда
// значение реально изменилось: иначе скринридер «заикается», а браузер
// впустую перерисовывает текст.
let lastPhraseLabel = '';
let lastTimeLabel = '';
let lastAriaPct = -1;
let lastBarWidth = '';
let dotsDone = -2;

function resetProgress() {
  shownPos = elapsedBefore(state.i);
  const all = lessonPlan().total;
  const pct = all > 0 ? Math.min(100, Math.max(0, shownPos / all * 100)) : 0;
  barTarget = barShown = pct;
  lastBarWidth = pct.toFixed(2) + '%';
  barFill.style.width = lastBarWidth;
  lastAriaPct = Math.round(pct);
  barEl.setAttribute('aria-valuenow', String(lastAriaPct));
}

function updateStatus() {
  const p = phrase();
  const plan = lessonPlan();
  const all = plan.total;
  const speed = state.speed || 1;
  const d = phraseSpan(p, state.i);
  const pauseLen = d * (isClean() ? state.pause : 0) / 100;
  // Позиция внутри текущей фразы: звук или пауза
  let pos = elapsedBefore(state.i);
  if (state.playing) {
    if (state.phase === 'pause') {
      // Фраза уже сыграна целиком, идёт пауза после повтора rep
      const left = Math.max(0, (state.pauseUntil - performance.now()) / 1000);
      pos += d * (state.rep + 1) / speed + pauseLen * state.rep + (pauseLen - left);
    } else {
      const inPhrase = Math.max(0, audio.currentTime - (p.t0 || 0));
      pos += (d * state.rep + inPhrase) / speed + pauseLen * state.rep;
    }
  }
  pos = Math.min(pos, all);
  if (pos > shownPos) shownPos = pos;
  const phraseLabel = DATA.phrases.length ? (state.i + 1) + ' / ' + DATA.phrases.length : '—';
  if (phraseLabel !== lastPhraseLabel) {
    lastPhraseLabel = phraseLabel;
    stPhrase.textContent = phraseLabel;
  }
  const timeLabel = fmt(shownPos) + ' / ' + fmt(all);
  if (timeLabel !== lastTimeLabel) {
    lastTimeLabel = timeLabel;
    stTime.textContent = timeLabel;
  }
  // Полоса — только индикатор общего прогресса: доля пройденного времени урока
  const pct = all > 0 ? Math.min(100, Math.max(0, shownPos / all * 100)) : 0;
  barTarget = pct;
  const pctInt = Math.round(pct);
  if (pctInt !== lastAriaPct) {
    lastAriaPct = pctInt;
    barEl.setAttribute('aria-valuenow', String(pctInt));
  }
  renderDots();
}

// Полоса плавно догоняет реальную позицию: каждый кадр подтягиваем её к цели.
let barTarget = 0;
let barShown = 0;
function barTick() {
  const diff = barTarget - barShown;
  if (Math.abs(diff) < 0.05) {
    barShown = barTarget;
  } else {
    barShown += diff * 0.18;
  }
  const width = barShown.toFixed(2) + '%';
  if (width !== lastBarWidth) {
    lastBarWidth = width;
    barFill.style.width = width;
  }
  requestAnimationFrame(barTick);
}
requestAnimationFrame(barTick);

// Точки повторов: столько, сколько повторов; пройденные — светлее.
// При одном повторе точки не нужны — они ничего не показывают.
let dotsCount = -1;
function renderDots() {
  // В режиме ознакомления повторов нет — точки не нужны
  const n = (isClean() && !state.preview) ? state.repeats : 1;
  if (n < 2) {
    if (dotsCount !== 0) { dotsCount = 0; dotsDone = -2; stDots.innerHTML = ''; }
    return;
  }
  if (n !== dotsCount) {
    dotsCount = n;
    dotsDone = -2;
    stDots.innerHTML = '';
    for (let k = 0; k < n; k++) stDots.appendChild(document.createElement('i'));
  }
  const done = state.playing ? state.rep : -1;
  if (done === dotsDone) return;
  dotsDone = done;
  Array.from(stDots.children).forEach((el, k) => el.classList.toggle('on', k <= done));
}

// Счётчик прослушиваний у названия урока в шапке: число или new —
// та же логика и вид, что в списке уроков.
function updateTitlePlays() {
  if (!titlePlays) return;
  const key = DATA.key;
  if (!key) { titlePlays.hidden = true; titlePlays.textContent = ''; return; }
  const n = playCount(key);
  titlePlays.hidden = false;
  titlePlays.className = 'title-plays' + (n > 0 ? '' : ' is-new');
  titlePlays.textContent = n > 0 ? String(n) : 'new';
}

function render() {
  const p = phrase();
  // Текст скрыт глазиком: вместо слов — большая полупрозрачная иконка
  if (state.hidden) {
    phraseEl.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';
  } else {
    phraseEl.textContent = p.en || '';
  }
  phraseEl.classList.toggle('hidden-text', state.hidden);
  phraseEl.classList.toggle('marked', isMarked(state.i));
  phraseEl.setAttribute('aria-pressed', isMarked(state.i) ? 'true' : 'false');
  TRACKS.forEach(k => {
    const el = subEls[k];
    el.textContent = state.hidden ? '' : (state.tracks[k] ? (p[k] || '') : '');
  });
  // Глазик: по умолчанию текст виден и кнопка не активна.
  // Нажали — текст скрыт, кнопка подсвечена (как включённая петля).
  eyeBtn.setAttribute('aria-pressed', state.hidden ? 'true' : 'false');
  eyeBtn.setAttribute('aria-label', state.hidden ? 'Show text' : 'Hide text');
  eyeBtn.title = state.hidden ? 'Show text' : 'Hide text';
  eyeBtn.querySelector('.ico-eye').hidden = state.hidden;
  eyeBtn.querySelector('.ico-eye-off').hidden = !state.hidden;
  // Петля: зацикливает текущую фразу
  loopBtn.setAttribute('aria-pressed', state.loop ? 'true' : 'false');
  loopBtn.title = state.loop ? 'Loop is on: tap to turn off' : 'Loop this phrase';
  document.documentElement.style.setProperty('--size', SIZES[state.size] + 'px');
  speedEl.textContent = Math.round(state.speed * 100) + '%';
  // Режим ознакомления: у Play появляется бирюзовая обводка
  playBtn.classList.toggle('preview', state.preview);
  updateTitlePlays();
  // Авто-концентрация при повороте в горизонталь
  const afBtn = document.getElementById('auto-focus');
  afBtn.setAttribute('aria-pressed', state.autoFocus ? 'true' : 'false');
  afBtn.classList.toggle('on', state.autoFocus);
  // Горизонтальный фокус и направление его поворота
  const hfBtn = document.getElementById('h-focus');
  hfBtn.setAttribute('aria-pressed', state.hFocus ? 'true' : 'false');
  hfBtn.classList.toggle('on', state.hFocus);
  const hfCw = document.getElementById('h-focus-cw');
  const hfCcw = document.getElementById('h-focus-ccw');
  hfCw.setAttribute('aria-pressed', state.hFocusDir === 'cw' ? 'true' : 'false');
  hfCw.classList.toggle('on', state.hFocusDir === 'cw');
  hfCcw.setAttribute('aria-pressed', state.hFocusDir === 'ccw' ? 'true' : 'false');
  hfCcw.classList.toggle('on', state.hFocusDir === 'ccw');
  document.querySelectorAll('.track').forEach(b => {
    const k = b.dataset.track;
    if (!k) return;
    b.setAttribute('aria-pressed', state.tracks[k] ? 'true' : 'false');
  });
  document.getElementById('slower').disabled = state.speed <= SPEEDS[0];
  document.getElementById('faster').disabled = state.speed >= SPEEDS[SPEEDS.length - 1];
  document.getElementById('smaller').disabled = state.size <= 0;
  document.getElementById('bigger').disabled = state.size >= SIZES.length - 1;
  // Повторы и пауза действуют только на уроки формата 2 (чистый звук)
  const clean = isClean();
  document.getElementById('repeats').textContent = String(state.repeats);
  document.getElementById('pause').textContent = state.pause + '%';
  document.getElementById('rep-less').disabled = !clean || state.repeats <= 1;
  document.getElementById('rep-more').disabled = !clean || state.repeats >= 10;
  document.getElementById('pause-less').disabled = !clean || state.pause <= 0;
  document.getElementById('pause-more').disabled = !clean || state.pause >= 300;
  // Старый урок (формат 1): повторы и паузы уже вклеены в звук
  document.getElementById('clean-hint').hidden = clean;
  document.getElementById('marks-lesson').disabled = !DATA.key || !markCount();
  document.getElementById('marks-all').disabled = !anyMarks();
  audio.playbackRate = state.speed;
  // Скорость сменили на ходу — пересчитываем таймер конца фразы
  if ((phraseTimer !== null || phraseRaf !== null)
      && Math.abs((audio.playbackRate || 1) - phraseTimerRate) > 1e-3) {
    schedulePhraseEnd();
  }
  updateStatus();
  save();
  // В режиме концентрации длина фразы может отличаться — подгоняем увеличение.
  // Проверка на focus идёт первой: до загрузки скрипта режим выключен.
  if (document.body.classList.contains('focus') && !phraseBusy && !phSwiping) refitFocus();
}

function setPlaying(on) {
  state.playing = on;
  playIcon.innerHTML = on
    ? '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>'
    : '<polygon points="7 4 20 12 7 20 7 4"/>';
  document.getElementById('play').setAttribute('aria-label', on ? 'Pause' : 'Play');
  // Пока идёт занятие — экран не гаснет; на паузе блокировку отпускаем
  if (on) keepAwake(); else releaseAwake();
}

// Урок формата 2: звук «чистый», повторы и паузы добавляет плеер.
// Старые уроки (формат 1) уже содержат повторы в звуке — играем как раньше.
function isClean() { return Number(DATA.version) >= 2; }

// Конец фразы: у формата 2 — конец речи (t1). У формата 1 повторы и паузы
// уже вклеены в звук: ждём t2 (если он есть) или начало следующей фразы,
// иначе последняя пауза старого урока не проигрывалась бы.
function phraseEndTime() {
  const p = phrase();
  if (!p) return 0;
  return phraseEndTimeFor(p, state.i);
}

// Длина фразы для расчёта прогресса и паузы
function phraseSpan(p, i) {
  return Math.max(0, phraseEndTimeFor(p, i) - (p.t0 || 0));
}
function phraseEndTimeFor(p, i) {
  const t0 = Number(p.t0) || 0;
  const t1 = Number(p.t1) || 0;
  if (isClean()) return t1;
  let end = t1;
  const t2 = Number(p.t2);
  if (isFinite(t2) && t2 > t1) {
    end = t2;
  } else {
    const nxt = DATA.phrases[i + 1];
    if (nxt && Number(nxt.t0) > t1) end = Number(nxt.t0);
  }
  // В старом уроке пауза уже вклеена в звук: останавливаемся чуть раньше
  // её конца, чтобы неточный таймер не захватил начало следующей фразы.
  if (end > t1) return Math.max(t0, end - 0.08);
  return t1;
}

// Точный таймер конца фразы. timeupdate приходит раз в ~250 мс — на стыке
// фраз этого хватало, чтобы услышать начало следующей. Работают два механизма:
// таймер (страховка при скрытой вкладке) и покадровая проверка (точность в кадре).
let phraseTimer = null;
let phraseRaf = null;
let phraseTimerRate = 1;
function clearPhraseTimer() {
  if (phraseTimer !== null) { clearTimeout(phraseTimer); phraseTimer = null; }
  if (phraseRaf !== null) { cancelAnimationFrame(phraseRaf); phraseRaf = null; }
}
function schedulePhraseEnd() {
  clearPhraseTimer();
  if (backgroundMode || continuousMode) return;
  if (!state.playing || state.phase !== 'speech') return;
  const end = phraseEndTime();
  const rate = audio.playbackRate || 1;
  phraseTimerRate = rate;
  const wait = Math.max(0, end - audio.currentTime) / rate;
  // Страховка: если вкладка скрыта и кадры не рисуются, сработает таймер
  phraseTimer = setTimeout(() => {
    phraseTimer = null;
    if (!state.playing || state.phase !== 'speech') return;
    if (audio.currentTime >= end - 0.02) { onPhraseEnd(); return; }
    schedulePhraseEnd();
  }, wait * 1000 + 8);
  // Основная проверка: каждый кадр сверяем позицию — без дрожания таймера
  const tick = () => {
    phraseRaf = null;
    if (!state.playing || state.phase !== 'speech') return;
    if (audio.currentTime >= end - 0.01) { onPhraseEnd(); return; }
    phraseRaf = requestAnimationFrame(tick);
  };
  phraseRaf = requestAnimationFrame(tick);
}

// Пустая или битая фраза (нет звука) — её нужно пропустить
function playable(i) {
  const p = DATA.phrases[i];
  return !!p && Number(p.t1) > Number(p.t0);
}
function firstPlayable(from) {
  for (let k = Math.max(0, from); k < DATA.phrases.length; k++) if (playable(k)) return k;
  return -1;
}

// Играем фразу с начала. Повтор — это тот же запуск, но без сброса счётчика.
function playPhrase() {
  const p = phrase();
  if (!p || !playable(state.i)) return false;
  state.phase = 'speech';
  try { audio.currentTime = p.t0; } catch (e) {}
  audio.playbackRate = state.speed;
  audio.play().then(() => {
    setPlaying(true);
    schedulePhraseEnd();
  })
    .catch(() => { setPlaying(false); clearPhraseTimer(); });
  return true;
}

function playCurrent() {
  state.rep = 0;
  const k = firstPlayable(state.i);
  if (k < 0) {
    stop();
    stPhrase.textContent = 'No playable phrases';
    return;
  }
  if (k !== state.i) {
    state.i = k;
    savePos();
    updateMediaPosition();
    render();
  }
  resetProgress();
  playPhrase();
}

// Пауза после фразы. Звук НЕ ставим на паузу: при заблокированном экране
// браузер замораживает страницу, и урок замирал бы. Вместо этого перематываем
// на тихий участок в конце урока и держим воспроизведение живым.
// percent — доля длины фразы; по умолчанию из настроек, в ознакомлении 50%.
function startPause(percent) {
  clearPhraseTimer();
  const p = phrase();
  const pct = (percent == null) ? state.pause : percent;
  const ms = Math.max(0, phraseSpan(p, state.i) * 1000 * pct / 100);
  state.phase = 'pause';
  state.pauseUntil = performance.now() + ms;
  try { audio.currentTime = silenceAt(); } catch (e) {}
  audio.play().catch(() => {});
}

// Тихий участок в конце урока. В формате 2 в конце файла лежит хвост
// тишины (CLEAN_TAIL), поэтому перемотка всегда попадает в тишину.
function silenceAt() {
  const d = audio.duration;
  if (isFinite(d) && d > 0.5) return Math.max(0, d - 0.35);
  return 0;
}

function stop() {
  clearPhraseTimer();
  audio.pause();
  if (backgroundMode) {
    try { bgAudio.pause(); } catch (e) {}
    try { pvAudio.pause(); } catch (e) {}
    backgroundMode = false;
    previewBgMode = false;
  }
  continuousMode = false;
  state.phase = 'speech';
  setPlaying(false);
}

// --- Экран заблокирован: играем фоновый трек -------------------------------
// В нём повторы и паузы уже вклеены в звук, поэтому JS в фоне не нужен.
// Если фонового трека нет (старый урок) — просто играем чистый звук подряд.

let bgMarked = null;

// Карта и элемент активного фонового трека: практика или ознакомление
function bgMeta() {
  return previewBgMode ? (DATA && DATA.preview) : (DATA && DATA.background);
}

function bgAudioEl() {
  return previewBgMode ? pvAudio : bgAudio;
}

function bgEntries() {
  const bg = bgMeta();
  return bg && Array.isArray(bg.entries) ? bg.entries : [];
}

function bgEntryFor(i, rep) {
  const n = rep + 1;
  return bgEntries().find(e => e.i === i && e.rep === n) || null;
}

// Запись фонового трека, в которую попадает время t
function bgEntryAt(t) {
  const list = bgEntries();
  let prev = null;
  for (const e of list) {
    if (t >= e.t0 && t < e.t2) return e;
    if (e.t0 <= t) prev = e;
  }
  return prev || list[0] || null;
}

// Отмечаем фразы, которые фоновый трек уже проиграл до конца паузы.
// В ознакомлении прослушивания не засчитываются — как и в живом режиме.
function markBackgroundHeard(t) {
  if (previewBgMode) return;
  if (!bgMarked) bgMarked = new Set();
  bgEntries().forEach(e => {
    if (e.t2 <= t + 0.05 && !bgMarked.has(e.i)) {
      bgMarked.add(e.i);
      markHeard(e.i);
    }
  });
}

function canPlayBgTrack(meta, url, el) {
  if (!meta || !url || !Array.isArray(meta.entries) || !meta.entries.length) return false;
  if (!el.canPlayType) return true;
  const mime = meta.mime || 'audio/ogg; codecs=opus';
  return el.canPlayType(mime) !== '';
}

function canUseBackgroundAudio() {
  return canPlayBgTrack(bgMeta(), previewBgMode ? pvUrl : bgUrl, bgAudioEl());
}

// Запасной режим: играем чистый звук подряд, без остановок на концах фраз
function enterContinuousMode() {
  if (continuousMode) return;
  continuousMode = true;
  clearPhraseTimer();
  const p = phrase();
  if (state.phase === 'pause' && p) {
    const n = firstPlayable(state.i + 1);
    if (n >= 0) {
      state.i = n;
      state.rep = 0;
      savePos();
      try { audio.currentTime = DATA.phrases[n].t0 || 0; } catch (e) {}
    }
  }
  state.phase = 'speech';
  audio.playbackRate = state.speed;
  audio.play().catch(() => {});
}

function leaveContinuousMode() {
  if (!continuousMode) return;
  continuousMode = false;
  const t = audio.currentTime || 0;
  for (let k = DATA.phrases.length - 1; k >= 0; k--) {
    if (playable(k) && t >= (DATA.phrases[k].t0 || 0)) {
      state.i = k;
      state.rep = 0;
      savePos();
      break;
    }
  }
  state.phase = 'speech';
  render();
  resetProgress();
  updateStatus();
  if (state.playing && !audio.ended) {
    audio.play().then(() => { setPlaying(true); schedulePhraseEnd(); }).catch(() => {});
  } else if (audio.ended) {
    state.playing = false;
    setPlaying(false);
  }
}

// Фоновый трек не заиграл — возвращаемся на чистый звук и играем подряд
function fallbackFromBackground() {
  const el = bgAudioEl();
  const t = el.currentTime || 0;
  const e = bgEntryAt(t);
  backgroundMode = false;
  previewBgMode = false;
  try { el.pause(); } catch (err) {}
  if (e) {
    const p = DATA.phrases[e.i];
    state.i = e.i;
    state.rep = Math.max(0, e.rep - 1);
    const span = p ? Math.max(0, (p.t1 || 0) - (p.t0 || 0)) : 0;
    const off = Math.max(0, Math.min(t - e.t0, span));
    try { audio.currentTime = ((p && p.t0) || 0) + off; } catch (err) {}
  }
  enterContinuousMode();
}

function enterBackgroundAudio() {
  if (backgroundMode || continuousMode || !state.playing) return;
  if (practice.open) return;
  // Петля и ручной режим пауз: рисунок непредсказуем — играем подряд
  if (state.loop || !state.auto) {
    previewBgMode = false;
    enterContinuousMode();
    return;
  }
  // Ознакомление — отдельный трек: фраза один раз и пауза 50%
  previewBgMode = !!state.preview;
  if (!canUseBackgroundAudio()) {
    previewBgMode = false;
    enterContinuousMode();
    return;
  }
  const p = phrase();
  const entry = bgEntryFor(state.i, state.rep);
  if (!p || !entry) {
    previewBgMode = false;
    enterContinuousMode();
    return;
  }
  let t = entry.t0;
  if (state.phase === 'speech') {
    const span = Math.max(0, (p.t1 || 0) - (p.t0 || 0));
    const off = Math.max(0, Math.min((audio.currentTime || 0) - (p.t0 || 0), span));
    t = entry.t0 + Math.min(off, Math.max(0, entry.t1 - entry.t0));
  } else {
    // Пауза уже идёт: продолжаем её с того же места, а не с начала
    const pct = state.preview ? 50 : state.pause;
    const total = phraseSpan(p, state.i) * pct / 100;
    const left = Math.max(0, (state.pauseUntil - performance.now()) / 1000);
    const elapsed = Math.max(0, total - left) * (state.speed || 1);
    t = entry.t1 + Math.min(elapsed, Math.max(0, entry.t2 - entry.t1));
  }
  const el = bgAudioEl();
  clearPhraseTimer();
  audio.pause();
  backgroundMode = true;
  bgMarked = new Set();
  state.phase = 'speech';
  const start = () => {
    const dur = el.duration;
    const at = isFinite(dur) && dur > 0 ? Math.min(t, Math.max(0, dur - 0.05)) : t;
    try { el.currentTime = at; } catch (e) {}
    el.playbackRate = state.speed || 1;
    el.play().then(() => {
      setPlaying(true);
    }).catch(() => {
      fallbackFromBackground();
    });
  };
  if (el.readyState >= 1) start();
  else {
    el.addEventListener('loadedmetadata', start, { once: true });
    setTimeout(() => {
      if (backgroundMode && el.readyState >= 1) start();
      else if (backgroundMode) fallbackFromBackground();
    }, 1500);
  }
}

function leaveBackgroundAudio() {
  if (!backgroundMode) return;
  const el = bgAudioEl();
  const t = el.currentTime || 0;
  const wasPlaying = state.playing && !el.ended;
  const wasPreview = previewBgMode;
  backgroundMode = false;
  try { el.pause(); } catch (e) {}
  markBackgroundHeard(t);
  const e = bgEntryAt(t);
  previewBgMode = false;
  if (!e) {
    state.playing = false;
    setPlaying(false);
    return;
  }
  const p = DATA.phrases[e.i] || phrase();
  const t0 = (p && p.t0) || 0;
  const span = Math.max(0, ((p && p.t1) || 0) - t0);
  state.i = e.i;
  state.rep = Math.max(0, e.rep - 1);
  savePos();
  updateMediaPosition();
  render();
  resetProgress();
  audio.playbackRate = state.speed;
  // Возврат во время вклеенной паузы: остаёмся в паузе и дожидаемся её конца.
  // В речь (тем более в следующую фразу) не перескакиваем.
  if (t >= e.t1 - 0.005) {
    if (wasPlaying && !wasPreview) markHeard(state.i);
    const pct = wasPreview ? 50 : state.pause;
    const limit = span * pct / 100;
    const left = Math.max(0, Math.min(limit, (e.t2 - t) / (state.speed || 1)));
    try { audio.currentTime = silenceAt(); } catch (err) {}
    if (wasPlaying && left > 0.02) {
      state.phase = 'pause';
      state.pauseUntil = performance.now() + left * 1000;
      audio.play().then(() => setPlaying(true)).catch(() => {});
      updateStatus();
      return;
    }
    if (wasPlaying) {
      state.phase = 'speech';
      afterPause();
      updateStatus();
      return;
    }
    state.phase = 'speech';
    state.playing = false;
    setPlaying(false);
    updateStatus();
    return;
  }
  // Фоновый трек старого образца длиннее чистого звука: позицию не пускаем
  // дальше конца фразы, иначе попадём в начало следующей.
  const off = Math.max(0, Math.min(t - e.t0, span));
  try { audio.currentTime = t0 + off; } catch (err) {}
  state.phase = 'speech';
  updateStatus();
  if (!wasPlaying) {
    state.playing = false;
    setPlaying(false);
    return;
  }
  if (off >= span - 0.02) {
    // Фраза в фоне уже доиграла до конца — переходим к паузе, как в живом режиме
    state.playing = true;
    setPlaying(true);
    onPhraseEnd();
    return;
  }
  audio.play().then(() => { setPlaying(true); schedulePhraseEnd(); }).catch(() => {});
}

function bgJump(delta) {
  const el = bgAudioEl();
  const e = bgEntryAt(el.currentTime || 0);
  if (!e) return;
  const target = e.i + delta;
  const list = bgEntries();
  const first = list.find(x => x.i === target) || null;
  if (!first) return;
  try { el.currentTime = first.t0; } catch (err) {}
  state.i = first.i;
  state.rep = Math.max(0, first.rep - 1);
  savePos();
}

// Фоновый трек: отмечаем прогресс и завершаем урок, когда он доиграл
function onBgTimeUpdate(ev) {
  if (!backgroundMode || ev.target !== bgAudioEl()) return;
  const t = ev.target.currentTime || 0;
  markBackgroundHeard(t);
  updateMediaPosition();
  const e = bgEntryAt(t);
  if (e && (e.i !== state.i || e.rep - 1 !== state.rep)) {
    state.i = e.i;
    state.rep = Math.max(0, e.rep - 1);
    savePos();
  }
}
function onBgEnded(ev) {
  if (!backgroundMode || ev.target !== bgAudioEl()) return;
  markBackgroundHeard(Infinity);
  // Трек доиграл до конца (все повторы и вклеенные паузы позади) — зачёт урока
  finishLesson();
  state.playing = false;
  setPlaying(false);
}
function onBgError(ev) {
  if (backgroundMode && ev.target === bgAudioEl()) fallbackFromBackground();
}
bgAudio.addEventListener('timeupdate', onBgTimeUpdate);
bgAudio.addEventListener('ended', onBgEnded);
bgAudio.addEventListener('error', onBgError);
pvAudio.addEventListener('timeupdate', onBgTimeUpdate);
pvAudio.addEventListener('ended', onBgEnded);
pvAudio.addEventListener('error', onBgError);

// Возвращаемся из фона: находим место по фоновому треку и продолжаем обычный режим
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') enterBackgroundAudio();
  else {
    leaveBackgroundAudio();
    leaveContinuousMode();
  }
});

// Место, на котором закрыли плеер: урок и номер фразы
function savePos() {
  if (!DATA.key) return;
  try { localStorage.setItem(POS_KEY + DATA.key, String(state.i)); } catch (e) {}
}

function loadPos(key) {
  let n = 0;
  try { n = parseInt(localStorage.getItem(POS_KEY + key) || '0', 10) || 0; } catch (e) {}
  return Math.min(Math.max(0, n), Math.max(0, DATA.phrases.length - 1));
}

function go(delta) {
  const wasPlaying = state.playing;
  stop();
  clearPhraseSelection();
  state.i = Math.min(DATA.phrases.length - 1, Math.max(0, state.i + delta));
  state.rep = 0;
  savePos();
  updateMediaPosition();
  render();
  // Переход к другой фразе — полоса сразу встаёт на новое место
  resetProgress();
  updateStatus();
  if (wasPlaying) playCurrent();
}

function toStart() {
  stop();
  clearPhraseSelection();
  state.i = 0;
  state.rep = 0;
  savePos();
  try { audio.currentTime = phrase().t0 || 0; } catch (e) {}
  render();
  // Начало урока — полоса тоже возвращается в начало
  resetProgress();
  updateStatus();
}

// --- Свайп по фразе: следующая/предыдущая как соседние страницы ---
let phraseBusy = false;
let suppressPhraseClick = false;
let phraseDownAt = 0;   // когда нажали на фразу: по нему отличаем тап от выделения
let phraseHoldTimer = null;   // долгое нажатие: выделяем слово под пальцем
let phraseHeld = false;       // выделение уже началось — тап не засчитываем
let phraseSel = null;         // исходное слово выделения: { node, a, b }
let phMoved = false;          // палец сдвинулся: тап по выделению не снимает его

// Выделен ли сейчас текст фразы (долгое нажатие, протяжка по тексту)
function phraseHasSelection() {
  const sel = window.getSelection && window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return false;
  return phraseEl.contains(sel.getRangeAt(0).commonAncestorContainer);
}

// Слово под точкой (x, y) — для выделения долгим нажатием.
// Возвращает границы слова в тексте фразы: { node, a, b }.
function wordAt(x, y) {
  let node = null, offset = 0;
  if (document.caretRangeFromPoint) {
    const r = document.caretRangeFromPoint(x, y);
    if (r) { node = r.startContainer; offset = r.startOffset; }
  } else if (document.caretPositionFromPoint) {
    const p = document.caretPositionFromPoint(x, y);
    if (p) { node = p.offsetNode; offset = p.offset; }
  }
  if (!node || node.nodeType !== 3 || !phraseEl.contains(node)) return null;
  const text = node.textContent || '';
  const isWord = ch => /[\\w'’-]/.test(ch);
  if (!isWord(text[offset] || '') && !isWord(text[offset - 1] || '')) return null;
  let a = offset, b = offset;
  while (a > 0 && isWord(text[a - 1])) a--;
  while (b < text.length && isWord(text[b])) b++;
  if (b <= a) return null;
  return { node, a, b };
}

// Точка вставки под пальцем: { node, offset } — для протяжки выделения
function caretAt(x, y) {
  if (document.caretRangeFromPoint) {
    const r = document.caretRangeFromPoint(x, y);
    if (r) return { node: r.startContainer, offset: r.startOffset };
  } else if (document.caretPositionFromPoint) {
    const p = document.caretPositionFromPoint(x, y);
    if (p) return { node: p.offsetNode, offset: p.offset };
  }
  return null;
}

// Выделение от слова под пальцем до точки (x, y): тянем вправо или влево —
// захватываем соседние слова. Начало выделения — граница исходного слова.
function extendSelectionTo(x, y) {
  if (!phraseSel) return;
  const c = caretAt(x, y);
  if (!c || !phraseEl.contains(c.node)) return;
  const range = document.createRange();
  const start = phraseSel.node, end = c.node;
  // Сравниваем позиции: если палец левее начала слова — выделяем назад
  const probe = document.createRange();
  probe.setStart(start, phraseSel.a);
  probe.setEnd(start, phraseSel.a);
  const after = probe.comparePoint(end, c.offset);
  if (after < 0) {
    // Тянем влево: конец — начало исходного слова, начало — палец
    range.setStart(end, c.offset);
    range.setEnd(start, phraseSel.b);
  } else if (after === 0) {
    // Палец ровно на начале слова — оставляем слово выделенным целиком
    range.setStart(start, phraseSel.a);
    range.setEnd(start, phraseSel.b);
  } else {
    range.setStart(start, phraseSel.a);
    range.setEnd(end, c.offset);
  }
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

// Выделение по координатам: от исходного слова до точки (x, y).
// Работает и когда палец ушёл за пределы текста (выше/ниже/в сторону):
// тогда берём ближайшую точку текста, чтобы выделение не обрывалось.
function extendSelectionAt(x, y) {
  if (!phraseSel) return;
  const rect = phraseEl.getBoundingClientRect();
  const cx = Math.min(Math.max(x, rect.left + 1), rect.right - 1);
  const cy = Math.min(Math.max(y, rect.top + 1), rect.bottom - 1);
  extendSelectionTo(cx, cy);
}

function selectWordAt(x, y) {
  const w = wordAt(x, y);
  if (!w) return false;
  // На время выделения разрешаем выделение в CSS: при user-select: none
  // браузер не отдаёт текст в буфер обмена и в переводчик.
  phraseEl.classList.add('selecting');
  phraseSel = w;
  const range = document.createRange();
  range.setStart(w.node, w.a);
  range.setEnd(w.node, w.b);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
  return true;
}

// Снимаем выделение и возвращаем запрет выделения (двойной тап — закладка)
function clearPhraseSelection() {
  const sel = window.getSelection && window.getSelection();
  if (sel && !sel.isCollapsed && phraseHasSelection()) sel.removeAllRanges();
  phraseEl.classList.remove('selecting');
  phraseSel = null;
  hideSelectionChip();
}

function clearPhraseHold() {
  if (phraseHoldTimer !== null) { clearTimeout(phraseHoldTimer); phraseHoldTimer = null; }
}

function reboundPhrase() {
  phraseBlock.style.transition = 'transform .18s ease';
  phraseBlock.style.transform = blockTransform(0);
  setTimeout(() => { phraseBlock.style.transition = ''; }, 200);
}

function slidePhrase(dir, startOffset) {
  if (phraseBusy) return;
  const target = state.i + dir;
  if (target < 0 || target >= DATA.phrases.length) {
    reboundPhrase();
    return;
  }
  phraseBusy = true;
  const wasPlaying = state.playing;
  stop();

  // Снимок старой фразы (вместе с подписями), чтобы она уезжала за край
  const rect = phraseBlock.getBoundingClientRect();
  // В повёрнутом виде координаты блока для position: fixed — в системе плеера
  let grect = rect;
  if (isRotFocus() && rotCcw()) {
    grect = { left: window.innerHeight - rect.top - rect.height, top: rect.left,
              width: rect.height, height: rect.width };
  } else if (isRotFocus()) {
    grect = { left: rect.top, top: window.innerWidth - rect.left - rect.width,
              width: rect.height, height: rect.width };
  }
  const ghost = phraseBlock.cloneNode(true);
  ghost.removeAttribute('id');
  ghost.querySelectorAll('[id]').forEach(el => el.removeAttribute('id'));
  const gp = ghost.querySelector('.phrase');
  if (gp) {
    gp.removeAttribute('role');
    gp.removeAttribute('tabindex');
    gp.setAttribute('aria-hidden', 'true');
  }
  ghost.setAttribute('aria-hidden', 'true');
  Object.assign(ghost.style, {
    position: 'fixed',
    left: grect.left + 'px',
    top: grect.top + 'px',
    width: grect.width + 'px',
    margin: '0',
    pointerEvents: 'none',
    zIndex: '5',
    transition: 'none',
    transform: 'translateX(' + (startOffset || 0) + 'px)',
  });
  document.body.appendChild(ghost);

  // Новая фраза ждёт за противоположным краем экрана
  const w = uiW();
  phraseBlock.style.transition = 'none';
  phraseBlock.style.transform = blockTransform(dir > 0 ? w : -w);

  state.i = target;
  state.rep = 0;
  savePos();
  resetProgress();
  render();
  // В концентрации показываем, куда перелистнули: «← 2 / 12» или «3 / 12 →»
  if (document.body.classList.contains('focus')) showFocusToast(dir < 0 ? 'prev' : 'next');

  void phraseBlock.offsetWidth;
  const dur = 260;
  const ease = 'cubic-bezier(.22,.8,.3,1)';
  ghost.style.transition = 'transform ' + dur + 'ms ' + ease;
  ghost.style.transform = 'translateX(' + (dir > 0 ? -w : w) + 'px)';
  phraseBlock.style.transition = 'transform ' + dur + 'ms ' + ease;
  phraseBlock.style.transform = blockTransform(0);
  if (wasPlaying) playCurrent();

  setTimeout(() => {
    ghost.remove();
    phraseBlock.style.transition = '';
    phraseBlock.style.transform = blockTransform(0);
    // Новая фраза может быть длиннее — подгоняем увеличение под экран
    refitFocus();
    phraseBusy = false;
  }, dur + 20);
}

let phStartX = 0, phStartY = 0, phDX = 0, phActive = false, phAxis = null, phSwiping = false;

// У краёв фраза сопротивляется, а не улетает
function phraseShift(dx) {
  const firstEdge = dx > 0 && state.i <= 0;
  const lastEdge = dx < 0 && state.i >= DATA.phrases.length - 1;
  return (firstEdge || lastEdge) ? dx * 0.25 : dx;
}

phraseEl.addEventListener('pointerdown', e => {
  if (!DATA.key || phraseBusy) return;
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  phStartX = e.clientX; phStartY = e.clientY;
  phDX = 0; phActive = true; phAxis = null; phSwiping = false;
  phraseDownAt = Date.now();
  phraseHeld = false;
  phMoved = false;
  clearPhraseHold();
  // Выделение уже есть: новое касание продолжает его, а не свайпает фразу.
  // Так можно отпустить палец после слова и потом дотащить выделение.
  if (phraseSel) {
    phraseHeld = true;
    phActive = false;
    try { phraseEl.setPointerCapture(e.pointerId); } catch (err) {}
    return;
  }
  // Долгое нажатие на слово — выделяем его (для копирования в переводчик).
  // Двойной тап при этом остаётся закладкой фразы.
  const hx = e.clientX, hy = e.clientY;
  phraseHoldTimer = setTimeout(() => {
    phraseHoldTimer = null;
    if (!phActive || phSwiping) return;
    if (selectWordAt(hx, hy)) {
      phraseHeld = true;
      phActive = false;   // свайп фразы отменён: идёт выделение
      showSelectionChip();   // ряд кнопок уступает место «Explain»
      // Захватываем палец: дальше тянем выделение, а не фразу
      try { phraseEl.setPointerCapture(e.pointerId); } catch (err) {}
    }
  }, 450);
  // Мышь ведём и за пределами текста; для касаний захватим после определения оси
  if (e.pointerType === 'mouse') {
    try { phraseEl.setPointerCapture(e.pointerId); } catch (err) {}
  }
});

phraseEl.addEventListener('pointermove', e => {
  // Выделение уже началось: тянем его вправо или влево, захватывая соседние слова
  if (phraseHeld) {
    // Мелкое дрожание пальца не должно обрезать слово — ждём заметного сдвига
    if (!phMoved && Math.abs(e.clientX - phStartX) < 8 && Math.abs(e.clientY - phStartY) < 8) return;
    phMoved = true;
    if (e.cancelable) e.preventDefault();
    extendSelectionAt(e.clientX, e.clientY);
    // Выделение растёт — плашка сразу показывает весь выделенный текст
    updateSelectionChip();
    return;
  }
  if (!phActive) return;
  // В повёрнутом виде «горизонталь» плеера — это экранная вертикаль
  const p0 = uiPt(phStartX, phStartY), p = uiPt(e.clientX, e.clientY);
  const dx = p.x - p0.x, dy = p.y - p0.y;
  if (!phAxis) {
    // Запас на дрожание пальца: иначе лёгкое смещение отменяет долгое нажатие
    if (Math.abs(dx) < 14 && Math.abs(dy) < 14) return;
    clearPhraseHold();   // сдвиг пальца — это свайп, а не долгое нажатие
    phAxis = Math.abs(dx) > Math.abs(dy) * 1.2 ? 'x' : 'y';
    if (phAxis === 'y') { phActive = false; return; }
    phSwiping = true;
    phraseBlock.style.transition = 'none';
    try { phraseEl.setPointerCapture(e.pointerId); } catch (err) {}
  }
  if (phAxis !== 'x') return;
  phDX = dx;
  phraseBlock.style.transform = blockTransform(phraseShift(dx));
  if (e.cancelable) e.preventDefault();
}, { passive: false });

// На телефоне долгое нажатие может вызвать системное меню — не даём
phraseEl.addEventListener('contextmenu', e => {
  if (phraseSel || phraseHeld) e.preventDefault();
});

function endPhraseSwipe(e) {
  clearPhraseHold();
  try { phraseEl.releasePointerCapture(e.pointerId); } catch (err) {}
  if (phraseSel) {
    // Отпустили палец после выделения. Короткий тап снимает выделение,
    // долгое нажатие и протяжка — оставляют и предлагают объяснить.
    if (!phMoved && Date.now() - phraseDownAt < 350) clearPhraseSelection();
    else showSelectionChip();
    suppressPhraseClick = true;
    setTimeout(() => { suppressPhraseClick = false; }, 400);
    phraseHeld = false;
    phActive = false;
    phAxis = null; phDX = 0; phSwiping = false;
    return;
  }
  if (!phActive) return;
  phActive = false;
  try { phraseEl.releasePointerCapture(e.pointerId); } catch (err) {}
  if (!phSwiping) return;
  // Горизонтальный жест не должен превращаться в клик-закладку
  suppressPhraseClick = true;
  setTimeout(() => { suppressPhraseClick = false; }, 400);
  const threshold = Math.min(120, Math.max(50, phraseEl.offsetWidth * 0.18));
  if (Math.abs(phDX) >= threshold) {
    slidePhrase(phDX < 0 ? 1 : -1, phraseShift(phDX));
  } else {
    reboundPhrase();
  }
  phSwiping = false; phAxis = null; phDX = 0;
}
phraseEl.addEventListener('pointerup', endPhraseSwipe);
phraseEl.addEventListener('pointercancel', endPhraseSwipe);

// --- Хранилище уроков (IndexedDB: звук больших уроков в localStorage не влезет) ---
const DB_NAME = 'ss-player';
const DB_STORE = 'lessons';
let dbPromise = null;

function db() {
  if (!dbPromise) {
    dbPromise = new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const d = req.result;
        if (!d.objectStoreNames.contains(DB_STORE)) d.createObjectStore(DB_STORE, { keyPath: 'key' });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  return dbPromise;
}

function dbAll() {
  return db().then(d => new Promise((resolve, reject) => {
    const req = d.transaction(DB_STORE, 'readonly').objectStore(DB_STORE).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  }));
}

function dbPut(item) {
  return db().then(d => new Promise((resolve, reject) => {
    const tx = d.transaction(DB_STORE, 'readwrite');
    tx.objectStore(DB_STORE).put(item);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  }));
}

function dbDelete(key) {
  return db().then(d => new Promise((resolve, reject) => {
    const tx = d.transaction(DB_STORE, 'readwrite');
    tx.objectStore(DB_STORE).delete(key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  }));
}

// Пометки урока: избранное и корзина. Хранятся в самом уроке (IndexedDB),
// а избранное ещё и в файле .lesson на GitHub — чтобы пережить смену устройства.
function dbPatch(key, patch) {
  return db().then(d => new Promise((resolve, reject) => {
    const tx = d.transaction(DB_STORE, 'readwrite');
    const store = tx.objectStore(DB_STORE);
    const req = store.get(key);
    req.onsuccess = () => {
      const item = req.result;
      if (!item) return;
      Object.assign(item, patch);
      if (item.data) Object.assign(item.data, patch);
      store.put(item);
    };
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  }));
}

// --- Разбор .lesson (zip: lesson.json + audio.mp3) ---
function u16(b, o) { return b[o] | (b[o + 1] << 8); }
function u32(b, o) { return (b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)) >>> 0; }

async function inflateRaw(bytes) {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('this browser cannot unpack .lesson — update Chrome or Safari (iOS 16.4+)');
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

async function readZip(buf) {
  const b = new Uint8Array(buf);
  let eocd = -1;
  for (let i = b.length - 22; i >= Math.max(0, b.length - 66000); i--) {
    if (u32(b, i) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) throw new Error('file is damaged (archive directory not found)');
  const count = u16(b, eocd + 10);
  let p = u32(b, eocd + 16);
  const files = {};
  for (let n = 0; n < count; n++) {
    if (u32(b, p) !== 0x02014b50) throw new Error('file is damaged (archive directory)');
    const method = u16(b, p + 10);
    const csize = u32(b, p + 20);
    const nameLen = u16(b, p + 28);
    const extraLen = u16(b, p + 30);
    const commentLen = u16(b, p + 32);
    const local = u32(b, p + 42);
    const name = new TextDecoder().decode(b.subarray(p + 46, p + 46 + nameLen));
    const dataStart = local + 30 + u16(b, local + 26) + u16(b, local + 28);
    const raw = b.subarray(dataStart, dataStart + csize);
    files[name] = { method, raw };
    p += 46 + nameLen + extraLen + commentLen;
  }
  const out = {};
  for (const name of Object.keys(files)) {
    const f = files[name];
    out[name] = f.method === 0 ? f.raw : await inflateRaw(f.raw);
  }
  return out;
}

async function parseLesson(file) {
  const files = await readZip(await file.arrayBuffer());
  return lessonFromZip(files);
}

function lessonFromZip(files) {
  const meta = files['lesson.json'];
  if (!meta) throw new Error('no lesson.json in the file');
  const data = JSON.parse(new TextDecoder().decode(meta));
  // version 2 — «чистый» звук: повторы и паузы добавляет плеер; 1 — уже склеены в звуке
  data.version = Number(data.version) || 1;
  const audioName = data.audio || 'audio.mp3';
  const sound = files[audioName];
  if (!sound) throw new Error('no audio in the file');
  if (!Array.isArray(data.phrases) || !data.phrases.length) throw new Error('no phrases in the lesson');
  // Тайминги — только числа; битую фразу помечаем пустой (t1 = t0),
  // чтобы плеер её пропустил, а не завис на ней.
  data.phrases.forEach(p => {
    const t0 = Number(p.t0), t1 = Number(p.t1);
    p.t0 = isFinite(t0) && t0 >= 0 ? t0 : 0;
    p.t1 = isFinite(t1) && t1 > p.t0 ? t1 : p.t0;
    const t2 = Number(p.t2);
    if (isFinite(t2) && t2 > p.t1) p.t2 = t2; else delete p.t2;
  });
  // Фоновый трек (Opus/MP3 с уже вклеенными повторами и паузами)
  const bg = data.background;
  let bgBlob = null;
  if (bg && bg.audio && files[bg.audio]) {
    bgBlob = new Blob([files[bg.audio]], { type: bg.mime || 'audio/ogg' });
  }
  // Трек ознакомления: фраза один раз и пауза 50% (тоже вклеена в звук)
  const pv = data.preview;
  let pvBlob = null;
  if (pv && pv.audio && files[pv.audio]) {
    pvBlob = new Blob([files[pv.audio]], { type: pv.mime || 'audio/ogg' });
  }
  return { data, blob: new Blob([sound], { type: 'audio/mpeg' }), bgBlob, pvBlob };
}

// --- Меню уроков ---
let lessons = [];
let favOnly = false;   // показывать только избранные
let trashMode = false; // открыт список корзины
let sortMode = 'added'; // 'added' — по времени добавления, 'plays' — по прослушиваниям
// Папки уроков: список и надгробия удалений лежат в localStorage и уходят в
// marks.json вместе с пометками. У папки есть at — время последнего изменения:
// при слиянии побеждает более свежая версия, а удаления не воскресают.
let folders = [];        // [{id, name, color, at}] — порядок чипов
let foldersDeleted = {}; // {id: at} — удалённые папки
let folderFilter = '';   // '' — все уроки, иначе id папки
const FOLDERS_KEY = 'ss-player:folders';
const FOLDERS_DELETED_KEY = 'ss-player:folders-deleted';

// Счётчики прослушиваний: локальные (ещё не записанные в GitHub) и из stats.json
const PLAYS_KEY = 'ss-player:plays';
const PLAYS_PENDING = 'ss-player:plays-pending';
let plays = {};        // {ключ урока: всего прослушиваний}
let playsPending = {}; // {ключ урока: сколько ещё не записано в GitHub}

function loadPlays() {
  try {
    const a = JSON.parse(localStorage.getItem(PLAYS_KEY) || '{}');
    if (a && typeof a === 'object') plays = a;
  } catch (e) { plays = {}; }
  try {
    const b = JSON.parse(localStorage.getItem(PLAYS_PENDING) || '{}');
    if (b && typeof b === 'object') playsPending = b;
  } catch (e) { playsPending = {}; }
}

function savePlays() {
  try { localStorage.setItem(PLAYS_KEY, JSON.stringify(plays)); } catch (e) {}
  try { localStorage.setItem(PLAYS_PENDING, JSON.stringify(playsPending)); } catch (e) {}
}

function playCount(key) { return Number(plays[key]) || 0; }

// --- Зачёт прослушиваний -----------------------------------------------------
// Урок засчитан, когда прослушаны ВСЕ его фразы (хотя бы по разу, в любом
// порядке, с перескоками). Прогресс хранится по уроку и переживает закрытие
// плеера: дослушанное начало не придётся слушать заново.
const HEARD_KEY = 'ss-player:heard:';   // + ключ урока → { n, h: [индексы] }
let heardPhrases = new Set();

function playableCount() {
  let n = 0;
  for (let i = 0; i < DATA.phrases.length; i++) if (playable(i)) n++;
  return n;
}

function loadHeard() {
  heardPhrases = new Set();
  if (!DATA.key) return;
  try {
    const o = JSON.parse(localStorage.getItem(HEARD_KEY + DATA.key) || 'null');
    if (!o || !Array.isArray(o.h)) return;
    // Урок пересобрали (другое число фраз) — старый прогресс не подходит
    if (o.n !== DATA.phrases.length) return;
    o.h.forEach(i => {
      if (Number.isInteger(i) && i >= 0 && i < o.n && playable(i)) heardPhrases.add(i);
    });
  } catch (e) { heardPhrases = new Set(); }
}

function saveHeard() {
  if (!DATA.key) return;
  try {
    localStorage.setItem(HEARD_KEY + DATA.key,
      JSON.stringify({ n: DATA.phrases.length, h: Array.from(heardPhrases) }));
  } catch (e) {}
}

function resetHeard() {
  heardPhrases = new Set();
  if (DATA.key) { try { localStorage.removeItem(HEARD_KEY + DATA.key); } catch (e) {} }
}

function countPlay(key) {
  if (!key) return;
  plays[key] = playCount(key) + 1;
  playsPending[key] = (Number(playsPending[key]) || 0) + 1;
  savePlays();
  refreshLessons();
  updateTitlePlays();
  showDonePopup(playCount(key));
  // Если есть доступ в GitHub — отправляем счётчик в облако почти сразу,
  // чтобы число обновилось и на других устройствах
  if (hasToken()) {
    if (statsPushTimer) clearTimeout(statsPushTimer);
    statsPushTimer = setTimeout(() => { statsPushTimer = null; pushStats().catch(() => {}); }, 1500);
  }
}
let statsPushTimer = null;

// Попап «урок выполнен»: висит, пока его не закроют тапом
let doneHideTimer = null;  // убрать hidden после анимации
function showDonePopup(count) {
  const pop = document.getElementById('done-pop');
  if (!pop) return;
  const sub = document.getElementById('done-count');
  if (sub) sub.textContent = 'Times listened: ' + count;
  // Повторный показ: отменяем отложенное скрытие прошлого раза
  if (doneHideTimer) { clearTimeout(doneHideTimer); doneHideTimer = null; }
  pop.hidden = false;
  void pop.offsetWidth;   // перезапуск анимации при повторном показе
  pop.classList.add('show');
  syncPracticeButtons();
  // Фокус на основное действие: Practice, если вопросы есть, иначе Close
  const practiceBtn = document.getElementById('done-practice');
  const closeBtn = document.getElementById('done-close');
  try {
    (practiceBtn && !practiceBtn.hidden ? practiceBtn : closeBtn).focus({ preventScroll: true });
  } catch (e) {}
}

function hideDonePopup() {
  const pop = document.getElementById('done-pop');
  if (!pop) return;
  const hadFocus = pop.contains(document.activeElement);
  pop.classList.remove('show');
  if (doneHideTimer) clearTimeout(doneHideTimer);
  doneHideTimer = setTimeout(() => {
    doneHideTimer = null;
    if (!pop.classList.contains('show')) pop.hidden = true;
  }, 220);
  if (hadFocus) {
    try { playBtn.focus({ preventScroll: true }); } catch (e) {}
  }
}

// --- Practice: вопросы по уроку -----------------------------------------
const practiceEl = document.getElementById('practice');
const practiceBodyEl = document.getElementById('practice-body');
const pAudio = new Audio();
pAudio.preload = 'auto';
const practice = {
  open: false,
  item: null,
  order: [],        // номера вопросов в текущем проходе (для «только слабых»)
  index: 0,         // позиция в order
  results: [],      // {index, coverage, transcript, ...}
  blob: null,
  blobUrl: '',
  recording: false,
  paused: false,
  stream: null,
  recorder: null,
  chunks: [],
  timer: null,
  startedAt: 0,
  elapsed: 0,       // накопленное время записи, мс (без пауз)
  audioCtx: null,
  analyser: null,
  lastSoundAt: 0,
  preload: null,
  phraseAudio: null,
  phraseTimer: null,
  modelAudio: null,
  modelId: '',
  saved: false,
  busy: false,
  discard: false,
  micPending: false,
  textMode: false,  // ответ текстом вместо записи голоса
  drafts: {},       // черновики текстовых ответов по номеру вопроса
  swipedAt: 0,      // недавний свайп: тап по вопросу после него не переигрывает аудио
  playingId: '',    // какой вопрос сейчас звучит (для паузы по повторному тапу)
  resumed: false,   // сессия восстановлена с прошлого раза
  dirty: false,     // появились новые ответы после восстановления
};

function hasPractice() {
  return !!(currentQuiz && Array.isArray(currentQuiz.questions) && currentQuiz.questions.length);
}

function syncPracticeButtons() {
  const show = hasPractice();
  const doneBtn = document.getElementById('done-practice');
  if (doneBtn) doneBtn.hidden = !show;
  // Один раз показываем, что в уроке есть вопросы с проверкой речи
  const hint = document.getElementById('done-practice-hint');
  if (hint) {
    let seen = false;
    try { seen = localStorage.getItem(PRACTICE_HINT_STORE) === '1'; } catch (e) {}
    hint.hidden = !show || seen;
  }
}

function practiceQ() {
  if (!currentQuiz || !currentQuiz.questions) return null;
  return currentQuiz.questions[practice.order[practice.index]] || null;
}

function questionsTotal() {
  return practice.order.length;
}

// --- Незавершённая сессия: сохраняем прогресс, чтобы можно было продолжить ---
function practiceSessionStoreKey() {
  return 'ss-player:practice-session:' + (DATA.key || '');
}

function savePracticeSession() {
  if (!DATA.key || !practice.open) return;
  try {
    const data = {
      at: Date.now(),
      quizStamp: currentQuiz && currentQuiz.stamp ? String(currentQuiz.stamp) : '',
      order: practice.order.slice(),
      index: practice.index,
      results: practice.results.slice(),
      drafts: practice.drafts,
      textMode: !!practice.textMode,
    };
    localStorage.setItem(practiceSessionStoreKey(), JSON.stringify(data));
  } catch (e) {}
}

function clearPracticeSession() {
  try { localStorage.removeItem(practiceSessionStoreKey()); } catch (e) {}
}

function loadPracticeSession() {
  if (!DATA.key || !currentQuiz) return null;
  let data = null;
  try {
    data = JSON.parse(localStorage.getItem(practiceSessionStoreKey()) || 'null');
  } catch (e) { return null; }
  if (!data || !Array.isArray(data.order) || !Array.isArray(data.results)) return null;
  if (!data.results.length) return null;
  // Вопросы пересозданы — старый прогресс к ним не относится
  const stamp = currentQuiz.stamp ? String(currentQuiz.stamp) : '';
  if (data.quizStamp && stamp && String(data.quizStamp) !== stamp) {
    clearPracticeSession();
    return null;
  }
  const total = currentQuiz.questions.length;
  const order = data.order.filter(i => Number.isInteger(i) && i >= 0 && i < total);
  if (!order.length) return null;
  const results = data.results.filter(r => r && order.indexOf(r.index) >= 0);
  if (!results.length) return null;
  const index = Math.min(Math.max(0, Number(data.index) || 0), order.length - 1);
  const drafts = {};
  if (data.drafts && typeof data.drafts === 'object') {
    Object.keys(data.drafts).forEach(k => {
      const n = Number(k);
      if (Number.isInteger(n) && n >= 0 && n < total) drafts[n] = String(data.drafts[k] || '');
    });
  }
  return { order: order, index: index, results: results, drafts: drafts,
           textMode: !!data.textMode };
}

// Все ли вопросы текущего прохода отвечены
function practiceAllAnswered() {
  if (!practice.order.length) return false;
  return practice.order.every(qi => practice.results.some(r => r.index === qi));
}

// --- Статус Practice в списке уроков -------------------------------------
function practiceHistoryFor(key) {
  try {
    const list = JSON.parse(localStorage.getItem('ss-player:practice:' + key) || '[]');
    return Array.isArray(list) ? list : [];
  } catch (e) {
    return [];
  }
}

function lessonHasQuiz(item) {
  if (!item) return false;
  if (item.quiz) return true;
  try { return localStorage.getItem('ss-player:hasquiz:' + item.key) === '1'; } catch (e) { return false; }
}

// Наличие вопросов запоминаем и в памяти, и в IndexedDB, и в localStorage
function markQuizKnown(item, known, stamp) {
  if (!item || !item.key) return;
  const newStamp = known ? String(stamp || '') : '';
  const changed = !!item.quiz !== !!known
    || (known && String(item.quizStamp || '') !== newStamp);
  item.quiz = !!known;
  if (known) item.quizStamp = newStamp;
  try { localStorage.setItem('ss-player:hasquiz:' + item.key, known ? '1' : '0'); } catch (e) {}
  if (changed) {
    try { dbPatch(item.key, { quiz: !!known, quizStamp: newStamp }).catch(() => {}); } catch (e) {}
    if (sheet.classList.contains('shown')) refreshLessons();
  }
}

// Цвет значка: disabled / new / green / yellow / red
function practiceStatusOf(item) {
  if (!lessonHasQuiz(item)) return 'disabled';
  const hist = practiceHistoryFor(item.key);
  if (!hist.length) return 'new';
  const last = hist[0] || {};
  const stamp = String(item.quizStamp || '');
  if (stamp && last.quizStamp && String(last.quizStamp) !== stamp) return 'new';
  if (last.complete === false) return 'yellow';
  const results = Array.isArray(last.results) ? last.results : [];
  const total = Number(last.total) || results.length;
  if (!total || results.length < total) return 'yellow';
  const c = practiceCounts(results);
  const score = (c.full + c.partial * 0.5) / total;
  if (score >= 0.8) return 'green';
  if (score >= 0.5) return 'yellow';
  return 'red';
}

const PRACTICE_STATUS_TEXT = {
  disabled: 'No practice for this lesson',
  new: 'Practice: not started',
  green: 'Practice: done well',
  yellow: 'Practice: unfinished',
  red: 'Practice: needs work',
};

// Запуск практики прямо из строки списка: открыть урок, дождаться вопросов
async function startPracticeForLesson(key, btn) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  if (!lessonHasQuiz(item)) {
    note('No practice for this lesson. Prepare questions on the computer.');
    return;
  }
  if (btn) {
    btn.classList.add('loading');
    btn.disabled = true;
  }
  try {
    if (DATA.key !== key) await openLesson(key);
    const quiz = await loadQuizForLesson(item);
    if (!quiz) {
      note('Practice questions could not be loaded.');
      return;
    }
    closeSheet();
    openPractice();
  } finally {
    if (btn) {
      btn.classList.remove('loading');
      btn.disabled = false;
    }
  }
}

function quizStem(item) {
  return String((item && item.file) || (item && item.key) || DATA.key || '')
    .replace(/\\.lesson$/i, '');
}

// Версия quiz: при новом stamp меняется URL, и телефон не берёт старые mp3 из кэша
function quizAssetQuery() {
  const stamp = currentQuiz && currentQuiz.stamp ? String(currentQuiz.stamp) : '';
  return stamp ? '?v=' + encodeURIComponent(stamp) : '';
}

// Путь по сайту: каждый сегмент кодируется отдельно, чтобы слэш не стал %2F
function siteUrl(path) {
  const here = location.pathname;
  const base = here.endsWith('/') ? here : here.slice(0, here.lastIndexOf('/') + 1);
  return base + String(path).split('/').map(encodeURIComponent).join('/');
}

function siteUrlAlt(path) {
  const here = location.pathname;
  const base = here.endsWith('/') ? here : here.slice(0, here.lastIndexOf('/') + 1);
  return base + 'docs/' + String(path).split('/').map(encodeURIComponent).join('/');
}

async function fetchSite(path, query) {
  const q = query || '';
  try {
    return await fetchRetry(siteUrl(path) + q);
  } catch (e) {
    return await fetchRetry(siteUrlAlt(path) + q);
  }
}

// Вопросы подгружаются в фоне при открытии урока. Нет файла — практики нет.
// Возвращает quiz или null; наличие вопросов запоминается для значка в списке.
async function loadQuizForLesson(item) {
  const key = item && item.key;
  if (!key) return null;
  try {
    const v = item.quizStamp ? '?v=' + encodeURIComponent(String(item.quizStamp)) : '';
    const r = await fetchSite('quiz/' + quizStem(item) + '.json', v);
    if (!r.ok) {
      if (r.status === 404) markQuizKnown(item, false, '');
      return null;
    }
    const data = await r.json();
    if (!data || !Array.isArray(data.questions) || !data.questions.length) return null;
    markQuizKnown(item, true, data.stamp);
    if (!DATA.key || DATA.key !== key) return null;
    currentQuiz = data;
    syncPracticeButtons();
    return data;
  } catch (e) {
    // 404 или нет сети — просто не показываем практику
    return null;
  }
}

async function loadPracticePrompts() {
  if (practicePrompts) return practicePrompts;
  practicePrompts = { soft: PRACTICE_DEFAULTS.soft, strict: PRACTICE_DEFAULTS.strict };
  try {
    const r = await fetchSite('prompts.json');
    if (!r.ok) return practicePrompts;
    const data = await r.json();
    const modes = data && data.modes;
    if (modes && typeof modes.soft === 'string' && modes.soft.trim()) practicePrompts.soft = modes.soft;
    if (modes && typeof modes.strict === 'string' && modes.strict.trim()) practicePrompts.strict = modes.strict;
  } catch (e) {}
  return practicePrompts;
}

function aiKeys() {
  let groq = '';
  let deepseek = '';
  try {
    groq = (localStorage.getItem(GROQ_KEY_STORE) || '').trim();
    deepseek = (localStorage.getItem(DEEPSEEK_KEY_STORE) || '').trim();
  } catch (e) {}
  return { groq: groq, deepseek: deepseek };
}

function practiceMode() {
  try {
    return localStorage.getItem(PRACTICE_MODE_STORE) === 'strict' ? 'strict' : 'soft';
  } catch (e) { return 'soft'; }
}

function paintPracticeMode() {
  const mode = practiceMode();
  const soft = document.getElementById('practice-soft');
  const strict = document.getElementById('practice-strict');
  if (soft) {
    soft.classList.toggle('on', mode === 'soft');
    soft.setAttribute('aria-pressed', mode === 'soft' ? 'true' : 'false');
  }
  if (strict) {
    strict.classList.toggle('on', mode === 'strict');
    strict.setAttribute('aria-pressed', mode === 'strict' ? 'true' : 'false');
  }
  const hint = document.getElementById('practice-mode-hint');
  if (hint) {
    hint.textContent = mode === 'strict'
      ? 'Strict: every gap, up to four grammar fixes, and a score at the end.'
      : 'Soft: encouraging feedback, only the most important gaps.';
  }
}

function refreshAiKeysUI() {
  paintPracticeMode();
}

function openPractice() {
  if (!hasPractice()) return;
  hideDonePopup();
  stop();
  keepAwake();
  practice.open = true;
  practice.item = lessons.find(x => x.key === DATA.key) || null;
  const saved = loadPracticeSession();
  practice.order = saved ? saved.order : currentQuiz.questions.map((_, i) => i);
  practice.index = saved ? saved.index : 0;
  practice.results = saved ? saved.results : [];
  practice.busy = false;
  practice.saved = false;
  practice.drafts = saved ? saved.drafts : {};
  practice.textMode = saved ? saved.textMode : false;
  practice.swipedAt = 0;
  practice.playingId = '';
  practice.resumed = !!saved;
  practice.dirty = false;
  const mover = document.getElementById('practice-name-mover');
  if (mover) mover.textContent = (currentQuiz && currentQuiz.title) || DATA.title || '';
  practiceEl.hidden = false;
  requestAnimationFrame(() => {
    practiceEl.classList.add('open');
    startPracticeNameMarquee();
  });
  document.getElementById('practice-question').hidden = false;
  document.getElementById('practice-summary').hidden = true;
  document.getElementById('practice-feedback').hidden = true;
  // Хинт «в уроке есть вопросы» больше не нужен
  try { localStorage.setItem(PRACTICE_HINT_STORE, '1'); } catch (e) {}
  loadPracticePrompts();
  // Всё уже отвечено (закрыли на последнем вопросе) — сразу показываем итог
  if (saved && practiceAllAnswered()) {
    showPracticeSummary();
    try { practiceBodyEl.focus({ preventScroll: true }); } catch (e) {}
    return;
  }
  renderPracticeQuestion();
  if (saved) {
    const r = practice.results.find(x => x.index === practice.order[practice.index]);
    if (r) renderSavedFeedback(practiceQ(), r);
    else if (practiceAllAnswered()) renderAnsweredActions();
  }
  try { practiceBodyEl.focus({ preventScroll: true }); } catch (e) {}
  practiceBodyEl.scrollTop = 0;
}

function closePractice() {
  if (!practice.open) return;
  stopPracticeRecording(true);
  stopPracticePhrase();
  stopPracticeModel();
  stopPracticeNameMarquee();
  pAudio.pause();
  try { pAudio.removeAttribute('src'); } catch (e) {}
  const answerAudio = document.getElementById('practice-audio');
  answerAudio.pause();
  try { answerAudio.removeAttribute('src'); } catch (e) {}
  // Закрыли на середине: сохраняем прогресс, чтобы можно было продолжить.
  // Если отвечены все вопросы — это завершённая попытка, даже без экрана итога.
  if (!practice.saved && practice.results.length) {
    if (practiceAllAnswered()) {
      const full = practice.order.length === (currentQuiz ? currentQuiz.questions.length : 0);
      savePracticeHistory(full);
      clearPracticeSession();
    } else {
      // Восстановленную сессию без новых ответов не дублируем в истории
      if (!practice.resumed || practice.dirty) savePracticeHistory(false);
      savePracticeSession();
    }
  } else if (!practice.saved) {
    clearPracticeSession();
  }
  if (practice.blobUrl) { URL.revokeObjectURL(practice.blobUrl); practice.blobUrl = ''; }
  practice.blob = null;
  practice.open = false;
  practiceEl.classList.remove('open');
  practiceEl.hidden = true;
  releaseAwake();
  try { playBtn.focus({ preventScroll: true }); } catch (e) {}
}

function renderPracticeQuestion() {
  const q = practiceQ();
  if (!q) { showPracticeSummary(); return; }
  stopPracticePhrase();
  stopPracticeModel();
  pAudio.pause();
  const old = document.getElementById('practice-audio');
  old.pause();
  old.hidden = true;
  old.removeAttribute('src');
  document.getElementById('practice-player').hidden = true;
  const box = document.getElementById('practice-question');
  box.hidden = false;
  box.classList.remove('is-checked');
  document.getElementById('practice-summary').hidden = true;
  const fb = document.getElementById('practice-feedback');
  fb.hidden = true;
  fb.innerHTML = '';
  const type = document.getElementById('practice-type');
  if (type) {
    if (q.type) {
      type.hidden = false;
      type.textContent = q.type.charAt(0).toUpperCase() + q.type.slice(1);
    } else {
      type.hidden = true;
      type.textContent = '';
    }
  }
  document.getElementById('practice-qtext').textContent = q.text;
  resetPracticeRecording();
  applyPracticeInputMode();
  renderPracticeDots();
  playQuestion();
  preloadNextQuestion();
  practiceBodyEl.scrollTop = 0;
}

// --- Название урока в шапке: как в плеере, с прокруткой длинных названий ---
let practiceNameSeq = 0;

function stopPracticeNameMarquee() {
  practiceNameSeq += 1;
  const el = document.getElementById('practice-name');
  if (el) {
    marqReset(el);
    el.classList.remove('can-scroll');
  }
}

function startPracticeNameMarquee() {
  const el = document.getElementById('practice-name');
  if (!el) return;
  const seq = ++practiceNameSeq;
  const alive = () => seq === practiceNameSeq && practice.open;
  marqReset(el);
  el.classList.remove('can-scroll');
  requestAnimationFrame(() => {
    if (alive()) marqLoop(el, alive, { gap: MARQ.gapTitle });
  });
}

// --- Ответ текстом вместо голоса ---
function applyPracticeInputMode() {
  const text = !!practice.textMode;
  const mic = document.getElementById('practice-record');
  const wrap = document.getElementById('practice-textwrap');
  const toggle = document.getElementById('practice-mode-toggle');
  if (mic) mic.hidden = text;
  if (wrap) wrap.hidden = !text;
  if (toggle) toggle.textContent = text ? 'Speak instead' : 'Type instead';
  if (text) {
    const ta = document.getElementById('practice-text');
    const qi = practice.order[practice.index];
    if (ta && ta.value !== (practice.drafts[qi] || '')) ta.value = practice.drafts[qi] || '';
    const check = document.getElementById('practice-text-check');
    if (check) check.disabled = false;
    setRecStatus('Type your answer, then check it', false);
  } else if (!practice.recording) {
    setRecStatus('', false);
  }
}

function setPracticeTextMode(on) {
  if (practice.recording) stopPracticeRecording(true);
  practice.textMode = !!on;
  applyPracticeInputMode();
  savePracticeSession();
  if (practice.textMode) {
    const ta = document.getElementById('practice-text');
    if (ta) setTimeout(() => { try { ta.focus(); } catch (e) {} }, 0);
  }
}

function playQuestion() {
  const q = practiceQ();
  if (!q) return;
  const id = q.id || ('q' + (practice.order[practice.index] + 1));
  // Повторный тап по тексту — пауза, а не перезапуск с начала
  if (practice.playingId === id && !pAudio.paused) {
    pAudio.pause();
    return;
  }
  practice.playingId = id;
  const num = practice.order[practice.index] + 1;
  const path = 'quiz/' + quizStem(practice.item) + '/' + (q.audio || ('q' + num + '.mp3'));
  pAudio.pause();
  pAudio.src = siteUrl(path) + quizAssetQuery();
  pAudio.play().catch(() => speakQuestion(q.text));
}

// Следующий вопрос качается заранее, пока пользователь отвечает
function preloadNextQuestion() {
  try {
    const pos = practice.index + 1;
    if (pos >= practice.order.length) return;
    const q = currentQuiz.questions[practice.order[pos]];
    if (!q) return;
    if (!practice.preload) practice.preload = new Audio();
    practice.preload.preload = 'auto';
    practice.preload.src = siteUrl('quiz/' + quizStem(practice.item) + '/' +
      (q.audio || ('q' + (practice.order[pos] + 1) + '.mp3'))) + quizAssetQuery();
  } catch (e) {}
}

// Точки вопросов в шапке: цвет — результат, обводка — текущий вопрос
function renderPracticeDots() {
  const box = document.getElementById('practice-dots');
  if (!box) return;
  box.innerHTML = '';
  practice.order.forEach((qi, pos) => {
    const r = practice.results.find(x => x.index === qi);
    const dot = document.createElement('i');
    if (r) dot.classList.add(r.coverage);
    if (pos === practice.index && practice.open) dot.classList.add('current');
    box.appendChild(dot);
  });
}

function speakQuestion(text) {
  try {
    if (!('speechSynthesis' in window)) return;
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = 'en-US';
    u.rate = 0.95;
    speechSynthesis.speak(u);
  } catch (e) {}
}

pAudio.addEventListener('ended', () => {
  practice.playingId = '';
});
pAudio.addEventListener('error', () => {
  const q = practiceQ();
  if (q && practice.open) speakQuestion(q.text);
});

// --- Компактный плеер записи ответа ---
const PRACTICE_PLAY_ICON = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
const PRACTICE_PAUSE_ICON = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>';

function practiceAudioEl() {
  return document.getElementById('practice-audio');
}

function syncPracticePlayer() {
  const au = practiceAudioEl();
  const fill = document.getElementById('practice-fill');
  const time = document.getElementById('practice-time');
  const btn = document.getElementById('practice-play');
  if (!au || !fill || !time) return;
  let dur = 0;
  try { dur = isFinite(au.duration) && au.duration > 0 ? au.duration : 0; } catch (e) {}
  if (!dur) dur = (practice.elapsed || 0) / 1000;
  const cur = au.currentTime || 0;
  fill.style.width = (dur > 0 ? Math.min(100, cur / dur * 100) : 0) + '%';
  time.textContent = fmtTime(cur * 1000) + ' / ' + fmtTime(dur * 1000);
  if (btn) btn.innerHTML = au.paused ? PRACTICE_PLAY_ICON : PRACTICE_PAUSE_ICON;
}

function togglePracticePlayback() {
  const au = practiceAudioEl();
  if (!au || !au.src) return;
  if (au.paused) au.play().catch(() => {});
  else au.pause();
}

function seekPracticeRecording(e) {
  const au = practiceAudioEl();
  if (!au || !au.src) return;
  const rect = e.currentTarget.getBoundingClientRect();
  // В повёрнутом виде полоса прогресса идёт по экранной вертикали
  const ratio = isRotFocus()
    ? Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height))
    : Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  let dur = 0;
  try { dur = isFinite(au.duration) && au.duration > 0 ? au.duration : 0; } catch (err) {}
  if (!dur) dur = (practice.elapsed || 0) / 1000;
  if (dur > 0) {
    try { au.currentTime = ratio * dur; } catch (err) {}
  }
  syncPracticePlayer();
}

document.getElementById('practice-play').addEventListener('click', togglePracticePlayback);
document.getElementById('practice-track').addEventListener('click', seekPracticeRecording);
document.getElementById('practice-audio').addEventListener('timeupdate', syncPracticePlayer);
document.getElementById('practice-audio').addEventListener('loadedmetadata', syncPracticePlayer);
document.getElementById('practice-audio').addEventListener('play', syncPracticePlayer);
document.getElementById('practice-audio').addEventListener('pause', syncPracticePlayer);
document.getElementById('practice-audio').addEventListener('ended', syncPracticePlayer);

const PRACTICE_MIC_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v1a7 7 0 0 0 14 0v-1"/><path d="M12 18v4"/></svg>';
const PRACTICE_STOP_ICON = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>';

function setMicIcon(recording) {
  const btn = document.getElementById('practice-record');
  if (!btn) return;
  btn.innerHTML = recording ? PRACTICE_STOP_ICON : PRACTICE_MIC_ICON;
  btn.setAttribute('aria-label', recording ? 'Stop recording' : 'Record answer');
}

function setRecStatus(text, warn) {
  const el = document.getElementById('practice-rec-text');
  if (el && el.textContent !== text) el.textContent = text;
  const box = document.getElementById('practice-rec-status');
  if (box) box.classList.toggle('warn', !!warn);
}

function setPracticeBusy(on) {
  practice.busy = !!on;
  ['practice-check', 'practice-record', 'practice-pause', 'practice-text-check'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = !!on;
  });
  if (!on) {
    const check = document.getElementById('practice-check');
    if (check) check.disabled = !practice.blob;
    const textCheck = document.getElementById('practice-text-check');
    if (textCheck) textCheck.disabled = false;
  }
}

function resetPracticeRecording() {
  stopPracticeRecording(true);
  practice.blob = null;
  practice.elapsed = 0;
  practice.paused = false;
  if (practice.blobUrl) { URL.revokeObjectURL(practice.blobUrl); practice.blobUrl = ''; }
  const au = document.getElementById('practice-audio');
  au.pause();
  au.hidden = true;
  au.removeAttribute('src');
  const player = document.getElementById('practice-player');
  if (player) player.hidden = true;
  const fill = document.getElementById('practice-fill');
  if (fill) fill.style.width = '0%';
  const ptime = document.getElementById('practice-time');
  if (ptime) ptime.textContent = '0:00';
  practiceEl.classList.remove('recording', 'paused');
  setMicIcon(false);
  setRecStatus('', false);
  const rec = document.getElementById('practice-record');
  const pause = document.getElementById('practice-pause');
  const checkRow = document.getElementById('practice-check-row');
  if (rec) rec.hidden = false;
  if (pause) { pause.hidden = true; pause.textContent = 'Pause'; pause.disabled = false; }
  document.getElementById('practice-rec-dot').hidden = true;
  document.getElementById('practice-rec-timer').hidden = true;
  if (checkRow) checkRow.hidden = true;
  setPracticeBusy(false);
}

function practiceElapsedMs() {
  let ms = practice.elapsed || 0;
  if (practice.recording && !practice.paused) ms += Date.now() - practice.startedAt;
  return ms;
}

function fmtTime(ms) {
  const s = Math.floor(ms / 1000);
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

// Анализ громкости: подсказываем, если микрофон молчит слишком долго
function setupPracticeAnalyser(stream) {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) throw new Error('no audio context');
    practice.audioCtx = new AC();
    const src = practice.audioCtx.createMediaStreamSource(stream);
    const an = practice.audioCtx.createAnalyser();
    an.fftSize = 1024;
    src.connect(an);
    practice.analyser = an;
    practice.lastSoundAt = Date.now();
  } catch (e) {
    practice.audioCtx = null;
    practice.analyser = null;
  }
}

function teardownPracticeAnalyser() {
  if (practice.audioCtx) {
    try { practice.audioCtx.close(); } catch (e) {}
  }
  practice.audioCtx = null;
  practice.analyser = null;
}

function micHasSound() {
  if (!practice.analyser) return true;
  try {
    const buf = new Uint8Array(practice.analyser.fftSize);
    practice.analyser.getByteTimeDomainData(buf);
    let peak = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = Math.abs(buf[i] - 128);
      if (v > peak) peak = v;
    }
    return peak > 4;
  } catch (e) {
    return true;
  }
}

function startPracticeTimer() {
  clearInterval(practice.timer);
  practice.timer = setInterval(() => {
    if (!practice.recording || practice.paused) return;
    const ms = practiceElapsedMs();
    // Долгий монолог не нужен: останавливаем и оставляем запись на проверку
    if (ms >= PRACTICE_MAX_MS) {
      stopPracticeRecording(false);
      return;
    }
    const timer = document.getElementById('practice-rec-timer');
    if (timer) timer.textContent = fmtTime(ms);
    if (micHasSound()) practice.lastSoundAt = Date.now();
    const quiet = Date.now() - practice.lastSoundAt > PRACTICE_SILENCE_MS;
    setRecStatus(quiet
      ? 'No sound detected — is the microphone working?'
      : 'Recording', quiet);
  }, 250);
}

async function startPracticeRecording() {
  if (practice.busy || practice.recording || practice.micPending) return;
  const recBtn = document.getElementById('practice-record');
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
    setRecStatus('Recording is not supported in this browser.', true);
    return;
  }
  practice.micPending = true;
  if (recBtn) recBtn.disabled = true;
  setRecStatus('Requesting microphone…', false);
  try {
    // Если браузер не показал запрос и не ответил, не ждём вечно
    const stream = await Promise.race([
      navigator.mediaDevices.getUserMedia({ audio: true }),
      new Promise((_, reject) => setTimeout(() => reject(new Error('microphone timeout')), 20000)),
    ]);
    const types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
    let mime = '';
    for (const t of types) {
      if (MediaRecorder.isTypeSupported(t)) { mime = t; break; }
    }
    const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    practice.stream = stream;
    practice.recorder = rec;
    practice.chunks = [];
    practice.discard = false;
    rec.addEventListener('dataavailable', e => {
      if (e.data && e.data.size) practice.chunks.push(e.data);
    });
    rec.addEventListener('stop', onPracticeRecordingStop);
    rec.start();
    practice.recording = true;
    practice.paused = false;
    practice.elapsed = 0;
    practice.startedAt = Date.now();
    practiceEl.classList.add('recording');
    setupPracticeAnalyser(stream);
    practice.lastSoundAt = Date.now();
    // Красная пульсирующая кнопка-стоп и мигающая точка статуса
    setMicIcon(true);
    document.getElementById('practice-rec-dot').hidden = false;
    const timer = document.getElementById('practice-rec-timer');
    timer.hidden = false;
    timer.textContent = '0:00';
    const pause = document.getElementById('practice-pause');
    pause.hidden = false;
    pause.textContent = 'Pause';
    document.getElementById('practice-check-row').hidden = true;
    document.getElementById('practice-audio').hidden = true;
    document.getElementById('practice-player').hidden = true;
    setRecStatus('Recording', false);
    startPracticeTimer();
  } catch (e) {
    setRecStatus(e && e.message === 'microphone timeout'
      ? 'Microphone did not respond. Check the browser permission and try again.'
      : 'Microphone access was not allowed.', true);
  } finally {
    practice.micPending = false;
    if (recBtn) recBtn.disabled = false;
  }
}

function togglePracticePause() {
  if (!practice.recording || !practice.recorder) return;
  const btn = document.getElementById('practice-pause');
  if (practice.paused) {
    try { practice.recorder.resume(); } catch (e) {}
    practice.paused = false;
    practice.startedAt = Date.now();
    practice.lastSoundAt = Date.now();
    practiceEl.classList.remove('paused');
    if (btn) btn.textContent = 'Pause';
    setRecStatus('Recording', false);
  } else {
    practice.elapsed += Date.now() - practice.startedAt;
    try { practice.recorder.pause(); } catch (e) {}
    practice.paused = true;
    practiceEl.classList.add('paused');
    if (btn) btn.textContent = 'Resume';
    setRecStatus('Paused — tap Resume to continue', true);
  }
}

function stopPracticeRecording(discard) {
  clearInterval(practice.timer);
  practice.timer = null;
  practice.discard = !!discard;
  if (practice.recording && !practice.paused) practice.elapsed += Date.now() - practice.startedAt;
  if (practice.recorder && practice.recording) {
    try { practice.recorder.stop(); } catch (e) {}
  }
  practice.recording = false;
  practice.paused = false;
  practiceEl.classList.remove('recording', 'paused');
  teardownPracticeAnalyser();
  if (practice.stream) {
    try { practice.stream.getTracks().forEach(t => t.stop()); } catch (e) {}
    practice.stream = null;
  }
}

function onPracticeRecordingStop() {
  const rec = practice.recorder;
  practice.recorder = null;
  if (practice.discard) {
    practice.discard = false;
    practice.chunks = [];
    return;
  }
  const type = (rec && rec.mimeType) || 'audio/webm';
  const blob = new Blob(practice.chunks, { type: type });
  practice.chunks = [];
  const duration = practiceElapsedMs();
  // Случайное нажатие или обрывок: не отправляем в Groq, просим записать заново
  if (!blob.size || duration < PRACTICE_MIN_MS) {
    resetPracticeRecording();
    setRecStatus('Recorded too short — hold the microphone and say a full answer', true);
    return;
  }
  practice.blob = blob;
  if (practice.blobUrl) URL.revokeObjectURL(practice.blobUrl);
  practice.blobUrl = URL.createObjectURL(blob);
  const au = document.getElementById('practice-audio');
  au.src = practice.blobUrl;
  au.hidden = true;
  document.getElementById('practice-player').hidden = false;
  syncPracticePlayer();
  setMicIcon(false);
  document.getElementById('practice-pause').hidden = true;
  document.getElementById('practice-rec-dot').hidden = true;
  const timer = document.getElementById('practice-rec-timer');
  timer.hidden = false;
  timer.textContent = fmtTime(duration);
  document.getElementById('practice-check-row').hidden = false;
  document.getElementById('practice-check').disabled = false;
  setRecStatus('Recorded ' + fmtTime(duration)
    + ' — listen, then check or record again', false);
}

async function apiError(res, who) {
  let msg = '';
  try {
    const t = await res.text();
    if (t) msg = t.slice(0, 200);
  } catch (e) {}
  if (res.status === 401) return who + ': the API key was rejected.';
  if (res.status === 429) return who + ': the free limit is exhausted. Try again later.';
  if (res.status === 413) return who + ': the recording is too long.';
  return who + ': error ' + res.status + (msg ? ' — ' + msg : '');
}

function fetchWithTimeout(url, opts, ms) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), ms || 30000);
  const options = Object.assign({}, opts || {}, { signal: ctrl.signal });
  return fetch(url, options).finally(() => clearTimeout(timer));
}

// Короткий обрыв сети или 429/5xx не должен ломать проверку: одна повторная попытка
async function fetchAi(url, opts, who, ms) {
  let lastErr = null;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const res = await fetchWithTimeout(url, opts, ms || 30000);
      if (res.ok) return res;
      if (res.status === 429 || res.status >= 500) {
        lastErr = new Error(await apiError(res, who));
        await new Promise(ok => setTimeout(ok, 700 + attempt * 700));
        continue;
      }
      return res;
    } catch (e) {
      lastErr = (e && e.name === 'AbortError')
        ? new Error(who + ': the request timed out.')
        : e;
      if (attempt === 0) await new Promise(ok => setTimeout(ok, 700));
    }
  }
  throw lastErr || new Error(who + ': the request failed.');
}

async function recognizeSpeech(blob) {
  const keys = aiKeys();
  const ext = blob.type.indexOf('mp4') >= 0 ? 'm4a'
    : blob.type.indexOf('ogg') >= 0 ? 'ogg' : 'webm';
  const fd = new FormData();
  fd.append('file', blob, 'answer.' + ext);
  fd.append('model', GROQ_MODEL);
  fd.append('language', 'en');
  fd.append('response_format', 'json');
  fd.append('temperature', '0');
  const r = await fetchAi(GROQ_URL, {
    method: 'POST',
    headers: { 'Authorization': 'Bearer ' + keys.groq },
    body: fd,
  }, 'Groq', 60000);
  if (!r.ok) throw new Error(await apiError(r, 'Groq'));
  const data = await r.json();
  return String((data && data.text) || '').trim();
}

async function evaluateAnswer(q, transcript, typed) {
  const keys = aiKeys();
  const prompts = await loadPracticePrompts();
  const prompt = prompts[practiceMode()] || PRACTICE_DEFAULTS.soft;
  const points = (q.points || []).map(p => '- ' + p).join('\\n');
  const answerLabel = typed
    ? 'Student\\'s written answer:'
    : 'Student\\'s spoken answer (speech transcript):';
  const user = 'Lesson: ' + (currentQuiz.title || DATA.title || '')
    + '\\n\\nQuestion: ' + q.text
    + '\\n\\nExpected answer points:\\n' + points
    + '\\n\\n' + answerLabel + '\\n' + transcript;
  const r = await fetchAi(DEEPSEEK_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + keys.deepseek },
    body: JSON.stringify({
      model: DEEPSEEK_MODEL,
      temperature: 0.2,
      response_format: { type: 'json_object' },
      messages: [
        { role: 'system', content: prompt + PRACTICE_SCHEMA },
        { role: 'user', content: user },
      ],
    }),
  }, 'DeepSeek', 30000);
  if (!r.ok) throw new Error(await apiError(r, 'DeepSeek'));
  const data = await r.json();
  let text = '';
  try { text = data.choices[0].message.content || ''; } catch (e) {}
  text = String(text).trim();
  let obj = null;
  try { obj = JSON.parse(text); } catch (e) {
    const m = text.match(/\\{[\\s\\S]*\\}/);
    if (m) { try { obj = JSON.parse(m[0]); } catch (e2) {} }
  }
  if (!obj || typeof obj !== 'object') throw new Error('The feedback was not valid JSON. Try again.');
  return obj;
}

function cleanCoverage(v) {
  v = String(v || '').toLowerCase();
  return v === 'full' || v === 'partial' || v === 'none' ? v : 'partial';
}

function appendPracticeList(parent, title, items, cls) {
  if (!Array.isArray(items) || !items.length) return;
  const box = document.createElement('div');
  box.className = 'practice-sect';
  const h = document.createElement('h3');
  h.className = 'practice-h';
  h.textContent = title;
  box.appendChild(h);
  const ul = document.createElement('ul');
  ul.className = 'practice-list' + (cls ? ' ' + cls : '');
  items.slice(0, 6).forEach(t => {
    const li = document.createElement('li');
    li.textContent = String(t);
    ul.appendChild(li);
  });
  box.appendChild(ul);
  parent.appendChild(box);
}

// Транскрипт с подсветкой мест, на которые указала грамматика (quote из ответа DeepSeek)
function buildTranscript(text, grammar) {
  const frag = document.createDocumentFragment();
  const ranges = [];
  (Array.isArray(grammar) ? grammar : []).forEach(g => {
    if (!g || typeof g !== 'object') return;
    const quote = String(g.quote || '').trim();
    if (quote.length < 2) return;
    const at = text.toLowerCase().indexOf(quote.toLowerCase());
    if (at >= 0) ranges.push([at, at + quote.length]);
  });
  ranges.sort((a, b) => a[0] - b[0]);
  const merged = [];
  ranges.forEach(r => {
    const last = merged[merged.length - 1];
    if (last && r[0] < last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push(r.slice());
  });
  let pos = 0;
  merged.forEach(pair => {
    if (pair[0] > pos) frag.appendChild(document.createTextNode(text.slice(pos, pair[0])));
    const mark = document.createElement('mark');
    mark.textContent = text.slice(pair[0], pair[1]);
    frag.appendChild(mark);
    pos = pair[1];
  });
  if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
  return frag;
}

function appendPhraseLinks(parent, q) {
  const nums = (q.phrases || []).filter(n => Number.isInteger(n) && n >= 1 && n <= DATA.phrases.length);
  if (!nums.length) return;
  const box = document.createElement('div');
  box.className = 'practice-sect';
  const h = document.createElement('h3');
  h.className = 'practice-h';
  h.textContent = 'Replay the phrase';
  box.appendChild(h);
  const list = document.createElement('div');
  list.className = 'practice-phrases';
  nums.forEach(n => {
    const p = DATA.phrases[n - 1] || {};
    const item = document.createElement('div');
    item.className = 'practice-phrase';
    const row = document.createElement('div');
    row.className = 'practice-modelrow';
    const b = document.createElement('button');
    b.className = 'practice-pill small';
    b.textContent = 'Phrase ' + n;
    b.addEventListener('click', () => replayPracticePhrase(n));
    row.appendChild(b);
    // Шеврон раскрывает текст фразы — без автозапуска озвучки
    const toggle = document.createElement('button');
    toggle.className = 'practice-model-toggle';
    toggle.setAttribute('aria-label', 'Show phrase text');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.textContent = '▾';
    const text = document.createElement('div');
    text.className = 'practice-model-text practice-phrase-text';
    text.hidden = true;
    text.textContent = String(p.en || '');
    toggle.addEventListener('click', () => {
      const open = text.hidden;
      text.hidden = !open;
      toggle.classList.toggle('open', open);
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    row.appendChild(toggle);
    item.appendChild(row);
    item.appendChild(text);
    list.appendChild(item);
  });
  box.appendChild(list);
  parent.appendChild(box);
}

// --- Озвученный эталонный ответ (генерируется на компьютере) ---
const PRACTICE_SPEAKER_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5L6 9H3v6h3l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.5 5.5a9 9 0 0 1 0 13"/></svg>';
const PRACTICE_STOP_SMALL_ICON = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>';

function stopPracticeModel() {
  if (practice.modelAudio) {
    try { practice.modelAudio.pause(); } catch (e) {}
  }
  practice.modelId = '';
  const btn = document.getElementById('practice-model-play');
  if (btn) {
    btn.innerHTML = PRACTICE_SPEAKER_ICON + '<span>Hear a model answer</span>';
  }
}

function playPracticeModel(q, btn) {
  if (!q || !q.model) return;
  const audio = practice.modelAudio || (practice.modelAudio = new Audio());
  // Повторный тап по играющей кнопке — остановка
  if (practice.modelId === q.id && !audio.paused) {
    stopPracticeModel();
    return;
  }
  stopPracticeModel();
  practice.modelId = q.id;
  btn.innerHTML = PRACTICE_STOP_SMALL_ICON + '<span>Stop</span>';
  audio.onended = () => stopPracticeModel();
  audio.onerror = () => { stopPracticeModel(); speakQuestion(q.model); };
  if (q.model_audio) {
    audio.src = siteUrl('quiz/' + quizStem(practice.item) + '/' + q.model_audio)
      + quizAssetQuery();
    audio.play().catch(() => { stopPracticeModel(); speakQuestion(q.model); });
  } else {
    // Старые квизы без озвучки: читаем системным голосом
    stopPracticeModel();
    speakQuestion(q.model);
  }
}

function appendModelAnswer(parent, q) {
  if (!q || !q.model) return;
  const sect = document.createElement('div');
  sect.className = 'practice-sect';
  const h = document.createElement('h3');
  h.className = 'practice-h';
  h.textContent = 'Model answer';
  sect.appendChild(h);
  const row = document.createElement('div');
  row.className = 'practice-modelrow';
  const btn = document.createElement('button');
  btn.className = 'practice-pill small with-ico';
  btn.id = 'practice-model-play';
  btn.innerHTML = PRACTICE_SPEAKER_ICON + '<span>Hear a model answer</span>';
  btn.addEventListener('click', () => playPracticeModel(q, btn));
  row.appendChild(btn);
  // Шеврон раскрывает текст эталона — без автозапуска озвучки
  const toggle = document.createElement('button');
  toggle.className = 'practice-model-toggle';
  toggle.setAttribute('aria-label', 'Show model answer text');
  toggle.setAttribute('aria-expanded', 'false');
  toggle.textContent = '▾';
  const text = document.createElement('div');
  text.className = 'practice-model-text';
  text.hidden = true;
  text.textContent = String(q.model);
  toggle.addEventListener('click', () => {
    const open = text.hidden;
    text.hidden = !open;
    toggle.classList.toggle('open', open);
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  row.appendChild(toggle);
  sect.appendChild(row);
  sect.appendChild(text);
  parent.appendChild(sect);
}

// Кнопки в конце карточки: пересдача и переход дальше
function appendCardActions(parent, onRetry) {
  const actions = document.createElement('div');
  actions.className = 'practice-cardactions';
  const retry = document.createElement('button');
  retry.className = 'practice-pill ghost';
  retry.textContent = 'Try again';
  retry.addEventListener('click', onRetry || retryPracticeAnswer);
  actions.appendChild(retry);
  const spacer = document.createElement('div');
  spacer.className = 'spacer';
  actions.appendChild(spacer);
  const next = document.createElement('button');
  next.className = 'practice-pill primary';
  next.textContent = practice.index + 1 < questionsTotal() ? 'Next question' : 'Finish';
  next.addEventListener('click', nextPracticeQuestion);
  actions.appendChild(next);
  parent.appendChild(actions);
}

function retryPracticeAnswer() {
  const fb = document.getElementById('practice-feedback');
  fb.hidden = true;
  fb.innerHTML = '';
  document.getElementById('practice-question').classList.remove('is-checked');
  resetPracticeRecording();
  applyPracticeInputMode();
  // Автоматическую запись не запускаем: пользователь сам нажмёт микрофон
}

function nextPracticeQuestion() { gotoPractice(practice.index + 1); }
function prevPracticeQuestion() { gotoPractice(practice.index - 1); }

// Переход к вопросу по позиции. Отвеченный вопрос показывает свой результат,
// свайп влево с последнего вопроса всегда открывает итог.
function gotoPractice(pos) {
  if (!practice.open) return;
  if (pos < 0) return;
  if (pos >= questionsTotal()) { showPracticeSummary(); return; }
  // Уходим с вопроса, не дослушав его аудио
  pAudio.pause();
  practice.index = pos;
  renderPracticeQuestion();
  const qi = practice.order[pos];
  const r = practice.results.find(x => x.index === qi);
  if (r) renderSavedFeedback(practiceQ(), r);
  // Вопрос уже отвечен — сразу показываем кнопки «Try again / Next»
  else if (practiceAllAnswered()) renderAnsweredActions();
  savePracticeSession();
}

// Все вопросы отвечены, но текущий открыт заново: даём перейти дальше или пересдать
function renderAnsweredActions() {
  const box = document.getElementById('practice-feedback');
  box.hidden = false;
  box.innerHTML = '';
  const card = document.createElement('div');
  card.className = 'practice-card';
  const p = document.createElement('div');
  p.className = 'practice-tip';
  p.textContent = 'All questions are answered. Swipe to review them or finish.';
  card.appendChild(p);
  appendCardActions(card);
  box.appendChild(card);
}

// Из итога возвращаемся к вопросам: назад — на последний, вперёд — на первый.
// pos — номер вопроса в уроке (как в списке итога).
function leavePracticeSummary(pos) {
  if (!practice.open) return;
  if (document.getElementById('practice-summary').hidden) return;
  document.getElementById('practice-summary').hidden = true;
  document.getElementById('practice-question').hidden = false;
  practice.saved = false;
  // Возвращаемся к вопросам этой попытки, а не к полному списку
  const at = practice.order.indexOf(pos);
  gotoPractice(at < 0 ? 0 : at);
}

function renderSavedFeedback(q, r) {
  if (!q || !r) return;
  const box = document.getElementById('practice-feedback');
  box.hidden = false;
  box.innerHTML = '';
  box.appendChild(buildFeedbackCard(q, r.transcript || '', r, !!r.typed));
  document.getElementById('practice-question').classList.add('is-checked');
}

function showPracticeFeedback(q, transcript, res, typed) {
  const coverage = cleanCoverage(res.coverage);
  const box = document.getElementById('practice-feedback');
  box.hidden = false;
  box.innerHTML = '';
  box.appendChild(buildFeedbackCard(q, transcript, res, typed));
  // Вопрос сворачивается, чтобы фидбек не тонул в прокрутке
  document.getElementById('practice-question').classList.add('is-checked');
  // Новая попытка заменяет прошлый результат по этому вопросу
  practice.results = practice.results.filter(r => r.index !== practice.order[practice.index]);
  practice.results.push({
    index: practice.order[practice.index],
    coverage: coverage,
    transcript: transcript,
    covered: res.covered,
    missing: res.missing,
    grammar: res.grammar,
    better: res.better,
    tip: res.tip,
    typed: !!typed,
  });
  renderPracticeDots();
  practice.dirty = true;
  savePracticeSession();
  try { box.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (e) {}
}

// Карточка результата: используется и для нового ответа, и для возврата к вопросу
function buildFeedbackCard(q, transcript, res, typed) {
  const coverage = cleanCoverage(res.coverage);
  const card = document.createElement('div');
  card.className = 'practice-card';
  const head = document.createElement('div');
  head.className = 'practice-cardhead';
  const badge = document.createElement('span');
  badge.className = 'practice-badge ' + coverage;
  badge.textContent = coverage === 'full' ? 'Covered'
    : coverage === 'partial' ? 'Partly covered' : 'Not covered';
  head.appendChild(badge);
  card.appendChild(head);
  const said = document.createElement('div');
  said.className = 'practice-sect';
  const saidH = document.createElement('h3');
  saidH.className = 'practice-h';
  saidH.textContent = typed ? 'Your answer' : 'You said';
  said.appendChild(saidH);
  const saidText = document.createElement('div');
  saidText.className = 'practice-said';
  saidText.appendChild(buildTranscript(transcript, res.grammar));
  said.appendChild(saidText);
  card.appendChild(said);
  appendPracticeList(card, 'Covered', res.covered, 'full');
  appendPracticeList(card, 'Missing', res.missing, 'missing');
  // Эталон, озвученный на компьютере голосом урока
  appendModelAnswer(card, q);
  if (Array.isArray(res.grammar) && res.grammar.length) {
    const sect = document.createElement('div');
    sect.className = 'practice-sect';
    const h = document.createElement('h3');
    h.className = 'practice-h';
    h.textContent = 'Grammar';
    sect.appendChild(h);
    const list = document.createElement('div');
    list.className = 'practice-grammar';
    res.grammar.slice(0, 4).forEach(g => {
      if (!g) return;
      const row = document.createElement('div');
      row.className = 'g';
      if (typeof g === 'string') {
        row.textContent = g;
      } else {
        const issue = document.createElement('div');
        issue.className = 'issue';
        issue.textContent = String(g.issue || '');
        row.appendChild(issue);
        if (g.fix) {
          const fix = document.createElement('div');
          fix.className = 'fix';
          fix.textContent = String(g.fix);
          row.appendChild(fix);
        }
      }
      list.appendChild(row);
    });
    sect.appendChild(list);
    card.appendChild(sect);
  }
  if (res.better) {
    const sect = document.createElement('div');
    sect.className = 'practice-sect';
    const h = document.createElement('h3');
    h.className = 'practice-h';
    h.textContent = 'Say it better';
    sect.appendChild(h);
    const p = document.createElement('div');
    p.className = 'practice-model';
    p.textContent = String(res.better);
    sect.appendChild(p);
    card.appendChild(sect);
  }
  if (res.tip) {
    const p = document.createElement('div');
    p.className = 'practice-tip';
    p.textContent = 'Tip: ' + String(res.tip);
    card.appendChild(p);
  }
  // Эталонные пункты из quiz.json — можно сверить с «Missing»
  if (Array.isArray(q.points) && q.points.length) {
    const details = document.createElement('details');
    details.className = 'practice-exp';
    const sum = document.createElement('summary');
    sum.textContent = 'Expected answer';
    details.appendChild(sum);
    const ul = document.createElement('ul');
    ul.className = 'practice-list';
    q.points.forEach(p => {
      const li = document.createElement('li');
      li.textContent = String(p);
      ul.appendChild(li);
    });
    details.appendChild(ul);
    card.appendChild(details);
  }
  appendPhraseLinks(card, q);
  appendCardActions(card);
  return card;
}

function showSelfCheck(reason, withSettings) {
  const q = practiceQ();
  const box = document.getElementById('practice-feedback');
  const card = document.createElement('div');
  card.className = 'practice-card';
  const p = document.createElement('div');
  p.className = 'practice-tip';
  p.textContent = reason || 'Compare your answer with the expected points:';
  card.appendChild(p);
  appendPracticeList(card, 'Expected points', q.points);
  appendModelAnswer(card, q);
  const actions = document.createElement('div');
  actions.className = 'practice-actions';
  [['full', 'I covered it'], ['partial', 'Partly'], ['none', 'Not really']].forEach(pair => {
    const b = document.createElement('button');
    b.className = 'practice-pill';
    b.textContent = pair[1];
    b.addEventListener('click', () => pickSelfCheck(pair[0]));
    actions.appendChild(b);
  });
  card.appendChild(actions);
  if (withSettings) {
    const row = document.createElement('div');
    row.className = 'practice-actions';
    const keys = document.createElement('button');
    keys.className = 'practice-pill ghost';
    keys.textContent = 'Add keys in Settings';
    keys.addEventListener('click', () => { closePractice(); openSettings(); });
    row.appendChild(keys);
    card.appendChild(row);
  }
  box.hidden = false;
  box.innerHTML = '';
  box.appendChild(card);
}

function pickSelfCheck(coverage) {
  const q = practiceQ();
  const box = document.getElementById('practice-feedback');
  practice.results = practice.results.filter(r => r.index !== practice.order[practice.index]);
  practice.results.push({
    index: practice.order[practice.index],
    coverage: coverage,
    transcript: '',
    selfCheck: true,
  });
  renderPracticeDots();
  document.getElementById('practice-question').classList.add('is-checked');
  const card = document.createElement('div');
  card.className = 'practice-card';
  const head = document.createElement('div');
  head.className = 'practice-cardhead';
  const badge = document.createElement('span');
  badge.className = 'practice-badge ' + coverage;
  badge.textContent = coverage === 'full' ? 'Covered'
    : coverage === 'partial' ? 'Partly covered' : 'Not covered';
  head.appendChild(badge);
  card.appendChild(head);
  appendPhraseLinks(card, q);
  appendCardActions(card);
  box.hidden = false;
  box.innerHTML = '';
  box.appendChild(card);
  practice.dirty = true;
  savePracticeSession();
}

function showPracticeError(e) {
  const box = document.getElementById('practice-feedback');
  const card = document.createElement('div');
  card.className = 'practice-card';
  const p = document.createElement('div');
  p.className = 'practice-tip';
  p.textContent = String((e && e.message) || e);
  card.appendChild(p);
  const actions = document.createElement('div');
  actions.className = 'practice-actions';
  const again = document.createElement('button');
  again.className = 'practice-pill';
  again.textContent = 'Try again';
  again.addEventListener('click', checkPracticeAnswer);
  const self = document.createElement('button');
  self.className = 'practice-pill';
  self.textContent = 'Check myself';
  self.addEventListener('click', () => showSelfCheck(
    'Automatic check is unavailable. Compare your answer with the expected points:'));
  actions.appendChild(again);
  actions.appendChild(self);
  card.appendChild(actions);
  box.hidden = false;
  box.innerHTML = '';
  box.appendChild(card);
}

async function checkPracticeAnswer() {
  if (!practice.blob || practice.busy) return;
  const q = practiceQ();
  if (!q) return;
  const keys = aiKeys();
  const box = document.getElementById('practice-feedback');
  box.hidden = false;
  box.innerHTML = '';
  if (!keys.groq || !keys.deepseek) {
    showSelfCheck('Add Groq and DeepSeek keys in Settings to get automatic feedback. '
      + 'For now, compare your answer with the expected points:', true);
    return;
  }
  const card = document.createElement('div');
  card.className = 'practice-card';
  const line = document.createElement('div');
  line.className = 'practice-tip';
  line.textContent = 'Recognizing your answer…';
  card.appendChild(line);
  box.appendChild(card);
  setPracticeBusy(true);
  try {
    const transcript = await recognizeSpeech(practice.blob);
    if (!transcript) throw new Error('Speech recognition returned an empty text. Try recording again.');
    line.textContent = 'Checking meaning and grammar…';
    const result = await evaluateAnswer(q, transcript, false);
    setPracticeBusy(false);
    showPracticeFeedback(q, transcript, result);
  } catch (e) {
    setPracticeBusy(false);
    showPracticeError(e);
  }
}

// Ответ текстом: сразу в DeepSeek, без распознавания речи
async function checkPracticeText() {
  if (practice.busy) return;
  const q = practiceQ();
  if (!q) return;
  const ta = document.getElementById('practice-text');
  const text = ((ta && ta.value) || '').trim();
  if (!text) {
    setRecStatus('Type your answer first', true);
    try { ta.focus(); } catch (e) {}
    return;
  }
  const keys = aiKeys();
  const box = document.getElementById('practice-feedback');
  box.hidden = false;
  box.innerHTML = '';
  if (!keys.deepseek) {
    showSelfCheck('Add a DeepSeek key in Settings to get automatic feedback. '
      + 'For now, compare your answer with the expected points:', true);
    return;
  }
  const card = document.createElement('div');
  card.className = 'practice-card';
  const line = document.createElement('div');
  line.className = 'practice-tip';
  line.textContent = 'Checking meaning and grammar…';
  card.appendChild(line);
  box.appendChild(card);
  setPracticeBusy(true);
  try {
    const result = await evaluateAnswer(q, text, true);
    setPracticeBusy(false);
    showPracticeFeedback(q, text, result, true);
  } catch (e) {
    setPracticeBusy(false);
    showPracticeError(e);
  }
}

// Перепрослушать фразу урока, не выходя из практики: берём её отрезок из аудио урока
function replayPracticePhrase(n) {
  const p = DATA.phrases[n - 1];
  if (!p || !audioUrl) {
    // Старое поведение: уходим в плеер на эту фразу
    closePractice();
    stop();
    state.i = Math.max(0, Math.min(DATA.phrases.length - 1, n - 1));
    state.rep = 0;
    state.loop = true;
    savePos();
    render();
    updateStatus();
    playCurrent();
    return;
  }
  pAudio.pause();
  const from = p.t0 || 0;
  const to = p.t1 && p.t1 > from ? p.t1 : from + 4;
  if (!practice.phraseAudio) practice.phraseAudio = new Audio();
  const a = practice.phraseAudio;
  a.src = audioUrl;
  try { a.currentTime = from; } catch (e) {}
  a.play().catch(() => {});
  clearInterval(practice.phraseTimer);
  practice.phraseTimer = setInterval(() => {
    if (a.paused || a.currentTime >= to - 0.03) {
      a.pause();
      clearInterval(practice.phraseTimer);
      practice.phraseTimer = null;
    }
  }, 80);
}

function stopPracticePhrase() {
  clearInterval(practice.phraseTimer);
  practice.phraseTimer = null;
  if (practice.phraseAudio) {
    try { practice.phraseAudio.pause(); } catch (e) {}
  }
}

function practiceCounts(results) {
  const c = { full: 0, partial: 0, none: 0 };
  (results || []).forEach(r => {
    if (c[r.coverage] !== undefined) c[r.coverage] += 1;
  });
  return c;
}

function showPracticeSummary() {
  stopPracticeRecording(true);
  stopPracticePhrase();
  stopPracticeModel();
  pAudio.pause();
  document.getElementById('practice-question').hidden = true;
  document.getElementById('practice-summary').hidden = false;
  document.getElementById('practice-dots').innerHTML = '';
  const total = questionsTotal();
  const answered = practice.results.length;
  const c = practiceCounts(practice.results);
  const stats = document.getElementById('practice-summary-stats');
  stats.innerHTML = '';
  [['full', 'covered', c.full], ['partial', 'partly', c.partial], ['none', 'missed', c.none]]
    .forEach(pair => {
      const tile = document.createElement('div');
      tile.className = 'practice-stat ' + pair[0];
      const b = document.createElement('b');
      b.textContent = String(pair[2]);
      const s = document.createElement('span');
      s.textContent = pair[1];
      tile.appendChild(b);
      tile.appendChild(s);
      stats.appendChild(tile);
    });
  let text = 'Answered ' + answered + ' of ' + total + ' questions.';
  if (practiceMode() === 'strict') {
    const score = total ? Math.round((c.full + c.partial * 0.5) / total * 100) : 0;
    text += ' Score: ' + score + '%.';
  }
  document.getElementById('practice-summary-text').textContent = text;
  // Список вопросов: краткая строка, детали раскрываются тапом
  const list = document.getElementById('practice-summary-list');
  list.innerHTML = '';
  currentQuiz.questions.forEach((q, i) => {
    const r = practice.results.find(x => x.index === i);
    const coverage = r ? r.coverage : '';
    const row = document.createElement('div');
    row.className = 'practice-sumrow';
    const btn = document.createElement('button');
    btn.type = 'button';
    const dot = document.createElement('span');
    dot.className = 'dot ' + coverage;
    btn.appendChild(dot);
    const qbox = document.createElement('span');
    qbox.className = 'q';
    qbox.textContent = (i + 1) + '. ' + q.text;
    const small = document.createElement('small');
    small.textContent = coverage === 'full' ? 'Covered'
      : coverage === 'partial' ? 'Partly covered'
      : coverage === 'none' ? 'Not covered' : 'Not answered';
    qbox.appendChild(small);
    btn.appendChild(qbox);
    const chev = document.createElement('span');
    chev.className = 'chev';
    chev.textContent = '▾';
    btn.appendChild(chev);
    const detail = document.createElement('div');
    detail.className = 'detail';
    appendResultDetails(detail, r, q);
    // Из итога можно вернуться к любому вопросу и пересдать его
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'practice-pill ghost';
    open.textContent = r ? 'Open question' : 'Answer question';
    open.addEventListener('click', () => leavePracticeSummary(i));
    detail.appendChild(open);
    btn.addEventListener('click', () => row.classList.toggle('open'));
    row.appendChild(btn);
    row.appendChild(detail);
    list.appendChild(row);
  });
  // «Добить» только те вопросы, где не всё покрыто
  const weak = practice.results.filter(r => r.coverage !== 'full').length;
  const weakBtn = document.getElementById('practice-weak');
  weakBtn.hidden = !weak;
  weakBtn.textContent = 'Retry weak (' + weak + ')';
  // История: сначала показываем прошлые попытки, потом сохраняем текущую
  renderPracticeHistory();
  savePracticeHistory(true);
  practice.saved = true;
  clearPracticeSession();
  clearTimeout(practiceDraftTimer);
  try { practiceBodyEl.focus({ preventScroll: true }); } catch (e) {}
  practiceBodyEl.scrollTop = 0;
}

// Детали результата: транскрипт с подсветкой, пропуски, грамматика, совет
function appendResultDetails(box, r, q) {
  if (!r) {
    const p = document.createElement('div');
    p.className = 'practice-tip';
    p.textContent = 'No answer for this question.';
    box.appendChild(p);
    return;
  }
  if (r.selfCheck) {
    const p = document.createElement('div');
    p.className = 'practice-tip';
    p.textContent = 'Checked by yourself.';
    box.appendChild(p);
  }
  if (r.transcript) {
    const h = document.createElement('div');
    h.className = 'practice-h';
    h.textContent = r.typed ? 'You wrote' : 'You said';
    box.appendChild(h);
    const said = document.createElement('div');
    said.className = 'practice-said';
    said.appendChild(buildTranscript(r.transcript, r.grammar));
    box.appendChild(said);
  }
  if (Array.isArray(r.missing) && r.missing.length) {
    appendPracticeList(box, 'Missing', r.missing, 'missing');
  }
  // Для промахов в итоге показываем эталон: так понятнее, что сказать в следующий раз
  if (q && q.model && r.coverage !== 'full') {
    const h = document.createElement('div');
    h.className = 'practice-h';
    h.textContent = 'Model answer';
    box.appendChild(h);
    const p = document.createElement('div');
    p.className = 'practice-model';
    p.textContent = String(q.model);
    box.appendChild(p);
  }
  if (Array.isArray(r.grammar) && r.grammar.length) {
    const g = document.createElement('div');
    g.className = 'practice-grammar';
    r.grammar.slice(0, 4).forEach(item => {
      if (!item || typeof item !== 'object') return;
      const row = document.createElement('div');
      row.className = 'g';
      const issue = document.createElement('div');
      issue.textContent = String(item.issue || '');
      row.appendChild(issue);
      if (item.fix) {
        const fix = document.createElement('div');
        fix.className = 'fix';
        fix.textContent = String(item.fix);
        row.appendChild(fix);
      }
      g.appendChild(row);
    });
    box.appendChild(g);
  }
  if (r.tip) {
    const p = document.createElement('div');
    p.className = 'practice-tip';
    p.textContent = 'Tip: ' + String(r.tip);
    box.appendChild(p);
  }
}

function retryWeakPractice() {
  const weak = practice.order.filter(qi => {
    const r = practice.results.find(x => x.index === qi);
    return !r || r.coverage !== 'full';
  });
  if (!weak.length) return;
  practice.order = weak;
  practice.index = 0;
  practice.results = practice.results.filter(r => weak.indexOf(r.index) < 0);
  practice.saved = false;
  practice.dirty = false;
  practice.resumed = false;
  document.getElementById('practice-summary').hidden = true;
  document.getElementById('practice-question').hidden = false;
  renderPracticeQuestion();
  savePracticeSession();
}

function restartPractice() {
  practice.order = currentQuiz.questions.map((_, i) => i);
  practice.index = 0;
  practice.results = [];
  practice.drafts = {};
  practice.saved = false;
  practice.dirty = false;
  practice.resumed = false;
  clearPracticeSession();
  document.getElementById('practice-summary').hidden = true;
  document.getElementById('practice-question').hidden = false;
  document.getElementById('practice-question').classList.remove('is-checked');
  document.getElementById('practice-feedback').hidden = true;
  document.getElementById('practice-feedback').innerHTML = '';
  renderPracticeQuestion();
}

function savePracticeHistory(complete) {
  if (!DATA.key || !practice.results.length) return;
  try {
    const storeKey = 'ss-player:practice:' + DATA.key;
    const hist = JSON.parse(localStorage.getItem(storeKey) || '[]');
    hist.unshift({
      at: Date.now(),
      total: currentQuiz ? currentQuiz.questions.length : questionsTotal(),
      quizStamp: currentQuiz && currentQuiz.stamp ? String(currentQuiz.stamp) : '',
      complete: !!complete,
      results: practice.results.slice(),
    });
    localStorage.setItem(storeKey, JSON.stringify(hist.slice(0, 10)));
  } catch (e) {}
}

function practiceHistTime(ms) {
  try {
    return new Date(ms).toLocaleString('en-GB', {
      day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
    });
  } catch (e) {
    return '';
  }
}

// Прошлые попытки на этом телефоне: дата, счётчики и раскрываемые детали
function renderPracticeHistory() {
  const box = document.getElementById('practice-history');
  if (!box) return;
  let hist = [];
  try { hist = JSON.parse(localStorage.getItem('ss-player:practice:' + DATA.key) || '[]'); } catch (e) {}
  box.innerHTML = '';
  if (!Array.isArray(hist) || !hist.length) { box.hidden = true; return; }
  box.hidden = false;
  const title = document.createElement('div');
  title.className = 'practice-hist-title';
  title.textContent = 'Previous attempts';
  box.appendChild(title);
  hist.slice(0, 10).forEach(entry => {
    const c = practiceCounts(entry.results);
    const row = document.createElement('div');
    row.className = 'practice-sumrow';
    const btn = document.createElement('button');
    btn.type = 'button';
    const dot = document.createElement('span');
    dot.className = 'dot ' + (c.full && !c.partial && !c.none ? 'full' : (c.none ? 'none' : 'partial'));
    btn.appendChild(dot);
    const qbox = document.createElement('span');
    qbox.className = 'q';
    qbox.textContent = practiceHistTime(entry.at);
    const small = document.createElement('small');
    small.textContent = (entry.complete === false ? 'Unfinished · ' : '')
      + c.full + ' covered · ' + c.partial + ' partly · ' + c.none + ' missed';
    qbox.appendChild(small);
    btn.appendChild(qbox);
    const chev = document.createElement('span');
    chev.className = 'chev';
    chev.textContent = '▾';
    btn.appendChild(chev);
    const detail = document.createElement('div');
    detail.className = 'detail';
    (entry.results || []).forEach(r => {
      const q = currentQuiz.questions[r.index];
      const line = document.createElement('div');
      line.className = 'practice-h';
      line.textContent = (r.index + 1) + '. ' + (q ? q.text : 'Question') + ' — ' + r.coverage;
      detail.appendChild(line);
      appendResultDetails(detail, r);
    });
    btn.addEventListener('click', () => row.classList.toggle('open'));
    row.appendChild(btn);
    row.appendChild(detail);
    box.appendChild(row);
  });
}

// Фраза прослушана до конца: запоминаем прогресс. Зачёт урока и попап —
// только когда урок доигран до самого конца (finishLesson).
function markHeard(i) {
  if (!DATA.key || heardPhrases.has(i)) return;
  heardPhrases.add(i);
  saveHeard();
}

// Урок доигран до конца: последняя фраза, все её повторы и пауза позади.
// Если прозвучали все фразы — засчитываем и показываем попап; после зачёта
// прогресс начинается заново.
function finishLesson() {
  if (!DATA.key || state.preview) return;
  const total = playableCount();
  if (total <= 0 || heardPhrases.size < total) return;
  countPlay(DATA.key);
  resetHeard();
}

// Подсказка под кнопками: показывается и плавно гаснет через 5 секунд
let noteTimer = null;
function note(text) {
  const el = document.getElementById('sheet-note');
  if (!el) return;
  if (noteTimer) { clearTimeout(noteTimer); noteTimer = null; }
  el.classList.remove('fade');
  el.textContent = text || '';
  if (!text) return;
  noteTimer = setTimeout(() => {
    noteTimer = null;
    el.classList.add('fade');
  }, 5000);
}

const ICON = {
  star: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>',
  back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
  eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
  skull: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a8 8 0 0 0-8 8c0 2.6 1.2 4.4 3 5.6V19a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1v-3.4c1.8-1.2 3-3 3-5.6a8 8 0 0 0-8-8z"/><circle cx="9" cy="11" r="1.4"/><circle cx="15" cy="11" r="1.4"/><path d="M10 20v-2M14 20v-2"/></svg>',
  mark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1z"/></svg>',
  practice: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v1a7 7 0 0 0 14 0v-1"/><path d="M12 18v4"/></svg>',
  folder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  folderPlus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 11v6M9 14h6"/></svg>',
  pencil: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
  x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/></svg>',
  palette: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><circle cx="9" cy="9" r="1.2" fill="currentColor" stroke="none"/><circle cx="15" cy="9" r="1.2" fill="currentColor" stroke="none"/><circle cx="8.5" cy="14.5" r="1.2" fill="currentColor" stroke="none"/><circle cx="14.5" cy="15" r="1.2" fill="currentColor" stroke="none"/></svg>',
};

// Фокус внутрь открытой шторки и возврат к кнопке при закрытии —
// чтобы клавиатурой и скринридером было понятно, где находится пользователь.
function focusSheetBody(root) {
  const body = root.querySelector('.sheet-body');
  if (!body) return;
  try { body.focus({ preventScroll: true }); } catch (e) {}
}

function restoreFocus(el) {
  try { if (el) el.focus({ preventScroll: true }); } catch (e) {}
}

function openSheet() {
  sheet.classList.add('open');
  requestAnimationFrame(() => {
    sheet.classList.add('shown');
    focusSheetBody(sheet);
  });
  refreshLessons();
}

// Тап по уроку в списке: выбираем его, но шторку не закрываем — она
// закрывается только вручную (ручка, затемнение, повторный тап по названию).
// Повторный тап по уже выбранному уроку закрывает шторку.
function pickLesson(key) {
  if (DATA.key === key) { closeSheet(); return; }
  openLesson(key);
  // Шторка остаётся открытой: подсвечиваем новую строку и переносим на неё
  // прокрутку названия (двигается только текущий урок)
  refreshLessons();
}

function closeSheet() {
  const hadFocus = sheet.contains(document.activeElement);
  sheet.classList.remove('shown');
  listSeq++;   // останавливаем очередь прокрутки названий
  if (hadFocus) restoreFocus(titleBtn);
  setTimeout(() => {
    if (!sheet.classList.contains('shown')) {
      sheet.classList.remove('open');
      // Корзина не запоминается: следующее открытие — всегда уроки
      if (trashMode) {
        trashMode = false;
        refreshLessons();
      }
    }
  }, 260);
}

// --- Шторки: выезжают снизу, закрываются свайпом вниз ---
// Свайп снизу вверх по нижней части экрана открывает меню уроков.
// Горизонтальные свайпы: Bin → уроки (вправо), уроки → Bin (влево).
function sheetDrag(overlay, body, grab, onClose, onSwipeRight, onSwipeLeft) {
  let startY = 0, startX = 0, dy = 0, dx = 0, active = false, axis = null, allowVertical = true;
  const canHorizontal = () => trashMode ? !!onSwipeRight : !!onSwipeLeft;

  const begin = (x, y, allowV) => {
    if (!overlay.classList.contains('shown')) return false;
    startX = x; startY = y; dy = 0; dx = 0; active = true; axis = null;
    allowVertical = allowV !== false;
    body.classList.add('dragging');
    return true;
  };
  const move = (x, y) => {
    if (!active) return;
    if (!axis) {
      const adx = Math.abs(x - startX), ady = Math.abs(y - startY);
      if (adx < 6 && ady < 6) return;
      axis = (adx > ady * 1.2) ? 'x' : 'y';
      if (axis === 'x' && !canHorizontal()) {
        active = false;
        body.classList.remove('dragging');
        return;
      }
    }
    if (axis === 'y' && !allowVertical) {
      active = false;
      body.classList.remove('dragging');
      return;
    }
    if (axis === 'x') {
      dx = trashMode ? Math.max(0, x - startX) : Math.min(0, x - startX);
      body.style.transform = 'translateX(' + dx + 'px)';
      return;
    }
    dy = Math.max(0, y - startY);
    body.style.transform = 'translateY(' + dy + 'px)';
  };
  const end = () => {
    if (!active) return;
    active = false;
    body.classList.remove('dragging');
    body.style.transform = '';
    if (axis === 'x') {
      if (trashMode && onSwipeRight && dx > 70) onSwipeRight();
      else if (!trashMode && onSwipeLeft && dx < -70) onSwipeLeft();
    } else if (dy > Math.min(140, body.offsetHeight * 0.3)) {
      onClose();
    }
    dy = 0; dx = 0; axis = null;
  };

  // Тянем за ручку
  grab.addEventListener('touchstart', e => {
    const p = uiPt(e.touches[0].clientX, e.touches[0].clientY);
    if (begin(p.x, p.y, true)) e.preventDefault();
  }, { passive: false });
  grab.addEventListener('touchmove', e => {
    if (!active) return;
    e.preventDefault();
    const p = uiPt(e.touches[0].clientX, e.touches[0].clientY);
    move(p.x, p.y);
  }, { passive: false });
  grab.addEventListener('touchend', end);
  grab.addEventListener('touchcancel', end);

  // Тянем за содержимое; вниз — только когда список прокручен в самый верх
  body.addEventListener('touchstart', e => {
    const list = e.target.closest('.lessons, .marks-list, .settings, .menu-list, .preview-list, .explain-scroll, .lookup-list');
    const p = uiPt(e.touches[0].clientX, e.touches[0].clientY);
    begin(p.x, p.y, !(list && list.scrollTop > 0));
  }, { passive: true });
  body.addEventListener('touchmove', e => {
    if (!active) return;
    const pt = uiPt(e.touches[0].clientX, e.touches[0].clientY);
    const x = pt.x, y = pt.y;
    if (!axis) {
      const adx = Math.abs(x - startX), ady = Math.abs(y - startY);
      if (adx < 6 && ady < 6) return;
      axis = (adx > ady * 1.2) ? 'x' : 'y';
      if (axis === 'x' && !canHorizontal()) {
        active = false;
        body.classList.remove('dragging');
        return;
      }
      if (axis === 'y' && !allowVertical) {
        active = false;
        body.classList.remove('dragging');
        return;
      }
    }
    if (axis === 'x' || (axis === 'y' && y - startY > 0)) {
      if (e.cancelable) e.preventDefault();
      move(x, y);
    }
  }, { passive: false });
  body.addEventListener('touchend', end);
  body.addEventListener('touchcancel', end);
}

// Корзина уезжает вправо, слева выезжает список уроков
function switchToLessons() {
  const body = sheet.querySelector('.sheet-body');
  if (!body || !trashMode) return;
  body.classList.add('slide-out-right');
  setTimeout(() => {
    trashMode = false;
    refreshLessons();
    body.classList.remove('slide-out-right');
    body.classList.add('slide-in-left');
    requestAnimationFrame(() => requestAnimationFrame(() => body.classList.remove('slide-in-left')));
  }, 160);
}

// Уроки уезжают влево, справа выезжает корзина
function switchToBin() {
  const body = sheet.querySelector('.sheet-body');
  if (!body || trashMode) return;
  body.classList.add('slide-out-left');
  setTimeout(() => {
    trashMode = true;
    refreshLessons();
    body.classList.remove('slide-out-left');
    body.classList.add('slide-in-right');
    requestAnimationFrame(() => requestAnimationFrame(() => body.classList.remove('slide-in-right')));
  }, 160);
}

// Горизонтальные свайпы строк обрабатываются в attachLessonRow, поэтому
// шторка реагирует только на вертикальное закрытие.
sheetDrag(sheet, sheet.querySelector('.sheet-body'), document.getElementById('sheet-grab'),
  closeSheet);
sheetDrag(document.getElementById('marks-sheet'),
  document.querySelector('#marks-sheet .sheet-body'),
  document.getElementById('marks-grab'), closeMarks);

// --- Шторка настроек: выезжает снизу, свайпом вниз убирается ---
const settingsSheet = document.getElementById('settings-sheet');

function openSettings() {
  state.settings = true;
  document.getElementById('gear').setAttribute('aria-expanded', 'true');
  settingsSheet.classList.add('open');
  requestAnimationFrame(() => {
    settingsSheet.classList.add('shown');
    focusSheetBody(settingsSheet);
  });
}

function closeSettings() {
  const hadFocus = settingsSheet.contains(document.activeElement);
  state.settings = false;
  document.getElementById('gear').setAttribute('aria-expanded', 'false');
  settingsSheet.classList.remove('shown');
  if (hadFocus) restoreFocus(document.getElementById('gear'));
  setTimeout(() => {
    if (!settingsSheet.classList.contains('shown')) settingsSheet.classList.remove('open');
  }, 260);
}

sheetDrag(settingsSheet, document.querySelector('#settings-sheet .sheet-body'),
  document.getElementById('settings-grab'), closeSettings);
settingsSheet.addEventListener('click', e => { if (e.target === settingsSheet) closeSettings(); });

// Свайп снизу вверх по нижней части экрана открывает меню уроков
let pullStart = null;
document.addEventListener('touchstart', e => {
  if (e.touches.length !== 1) { pullStart = null; return; }
  const y = uiPt(e.touches[0].clientX, e.touches[0].clientY).y;
  const nearBottom = y > uiH() * 0.85;
  const anyOpen = sheet.classList.contains('shown') || marksSheet.classList.contains('shown')
    || settingsSheet.classList.contains('shown') || previewSheet.classList.contains('shown')
    || explainSheet.classList.contains('shown') || lookupSheet.classList.contains('shown');
  pullStart = (nearBottom && !anyOpen) ? y : null;
}, { passive: true });
document.addEventListener('touchmove', e => {
  if (pullStart === null) return;
  const dy = pullStart - uiPt(e.touches[0].clientX, e.touches[0].clientY).y;
  if (dy > 60) {
    pullStart = null;
    openSheet();
  }
}, { passive: true });
document.addEventListener('touchend', () => { pullStart = null; });

// --- Режим концентрации: два пальца на экране, разводим — интерфейс уходит ---
// Состояние не запоминается: при следующем открытии плеер снова развёрнут.
// Слушаем весь документ: палец может лежать и на тексте, и рядом с ним.
let pinchStart = 0;
let pinchDone = false;

function pinchDistance(touches) {
  const dx = touches[0].clientX - touches[1].clientX;
  const dy = touches[0].clientY - touches[1].clientY;
  return Math.hypot(dx, dy);
}

// Сдвиг блока по вертикали в режиме концентрации. Учитывается во всех
// transform блока (свайп, возврат), иначе текст «прыгал» бы при жестах.
let focusShift = 0;
function blockTransform(x) {
  const parts = [];
  if (x) parts.push('translateX(' + x + 'px)');
  if (focusShift) parts.push('translateY(' + focusShift + 'px)');
  return parts.join(' ');
}

// --- Горизонтальный фокус: режим концентрации всегда в горизонтальном виде ---
// Включается кнопкой «Horizontal focus» в настройках. Если телефон вертикально,
// весь экран повёрнут на 90° (направление выбирается стрелками в настройках).
// Поворот телефона режим не выключает: в горизонтали раскладка обычная,
// в вертикали — тот же горизонтальный вид, повёрнутый на 90°. Выход из режима —
// два пальца или двойной тап.
function isRotFocus() { return document.documentElement.classList.contains('rot-focus'); }
function rotCcw() { return document.documentElement.classList.contains('rot-ccw'); }
// Стороны плеера в его собственной системе координат (в повёрнутом виде — наоборот)
function uiW() { return isRotFocus() ? window.innerHeight : window.innerWidth; }
function uiH() { return isRotFocus() ? window.innerWidth : window.innerHeight; }
// Экранные координаты указателя → координаты плеера: в повёрнутом виде оси меняются
function uiPt(x, y) {
  if (!isRotFocus()) return { x: x, y: y };
  // Против часовой: вертикаль плеера — это экранная горизонталь слева направо
  if (rotCcw()) return { x: window.innerHeight - y, y: x };
  return { x: y, y: window.innerWidth - x };
}

function applyFocusOrientation() {
  const root = document.documentElement;
  const rot = state.hFocus && document.body.classList.contains('focus')
    && window.innerHeight > window.innerWidth;
  const ccw = rot && state.hFocusDir === 'ccw';
  const was = root.classList.contains('rot-focus');
  const wasCcw = root.classList.contains('rot-ccw');
  // Смена ориентации вида мгновенная: на время переключения гасим CSS-переходы
  // отступов и текста, чтобы не было видно «проезда» раскладки
  if (was !== rot || wasCcw !== ccw) root.classList.add('rot-switching');
  if (rot) {
    root.style.setProperty('--rot-w', window.innerHeight + 'px');
    root.style.setProperty('--rot-h', window.innerWidth + 'px');
  } else {
    root.style.removeProperty('--rot-w');
    root.style.removeProperty('--rot-h');
  }
  root.classList.toggle('rot-focus', rot);
  root.classList.toggle('rot-ccw', ccw);
  if (was !== rot || wasCcw !== ccw) {
    void root.offsetWidth;   // раскладка уже новая, переходы ещё выключены
    requestAnimationFrame(() => root.classList.remove('rot-switching'));
  }
}

function setFocus(on) {
  const block = document.getElementById('phrase-block');
  if (!on) {
    focusShift = 0;
    hideFocusToast();
    document.body.classList.remove('focus');
    document.body.style.removeProperty('--focus-k');
    applyFocusOrientation();
    block.style.transform = blockTransform(0);
    return;
  }
  const wasFocused = document.body.classList.contains('focus');
  document.body.classList.add('focus');
  applyFocusOrientation();
  refitFocus(!wasFocused);
}

// Подгоняет увеличенный текст под экран: если фраза не помещается по высоте,
// коэффициент уменьшается, чтобы всё было видно без прокрутки.
function fitFocusText() {
  document.body.style.setProperty('--focus-k', '1.18');
  const block = document.getElementById('phrase-block');
  const avail = uiH() * 0.86;
  const h = block.offsetHeight;   // замер уже с увеличенным шрифтом
  if (h > avail) {
    const k = Math.max(0.6, 1.18 * avail / h);
    document.body.style.setProperty('--focus-k', k.toFixed(3));
  }
}

// Пересчитывает размер шрифта и сдвиг блока, чтобы его центр совпал с центром экрана.
// animate=true — плавно переехать (вход в режим), иначе сдвиг ставится мгновенно.
function refitFocus(animate) {
  if (!document.body.classList.contains('focus')) return;
  const block = document.getElementById('phrase-block');
  // Замеряем без перехода transform: иначе getBoundingClientRect() вернёт
  // ещё старое (анимированное) положение и сдвиг посчитается неверно
  const prevTransition = block.style.transition;
  block.style.transition = 'none';
  focusShift = 0;
  block.style.transform = '';
  fitFocusText();
  void block.offsetHeight;
  const r = block.getBoundingClientRect();
  // Оптический центр: поднимаем текст на полстроки — так композиция
  // кажется ровнее, хотя геометрически блок оказывается чуть выше центра.
  const fs = parseFloat(getComputedStyle(phraseEl).fontSize) || 26;
  const line = fs * 1.35 * 0.5;
  // В повёрнутом виде вертикаль блока — это его экранная горизонталь:
  // по часовой — с зеркальным отсчётом от правого края, против — слева направо
  let cy = r.top + r.height / 2;
  if (isRotFocus()) {
    cy = rotCcw() ? r.left + r.width / 2 : window.innerWidth - r.left - r.width / 2;
  }
  focusShift = Math.round(uiH() / 2 - cy - line);
  if (animate) {
    block.style.transition = prevTransition;
    block.style.transform = blockTransform(0);
  } else {
    block.style.transform = blockTransform(0);
    void block.offsetHeight;
    block.style.transition = prevTransition;
  }
}

// Поворот экрана или изменение размера окна — пересчитываем сдвиг
window.addEventListener('resize', () => {
  if (document.body.classList.contains('focus')) setFocus(true);
});

// Авто-концентрация: повернул телефон горизонтально — режим включился,
// вернул вертикально — выключился. Срабатывает только на смене ориентации.
const landscape = window.matchMedia('(orientation: landscape)');
function autoFocusOnRotate() {
  if (state.autoFocus) {
    // Авто-режим как раньше: горизонталь включает, вертикаль выключает
    setFocus(landscape.matches);
    return;
  }
  // Авто выключено: режим не трогаем, только перестраиваем вид под ориентацию.
  // При включённом «Horizontal focus» в вертикали экран остаётся горизонтальным.
  if (document.body.classList.contains('focus')) {
    applyFocusOrientation();
    refitFocus();
  }
}
landscape.addEventListener('change', autoFocusOnRotate);
// Самые ранние события поворота: применяем горизонтальный вид сразу,
// чтобы браузер не успел отрисовать вертикальную раскладку
window.addEventListener('orientationchange', autoFocusOnRotate);
if (screen.orientation && typeof screen.orientation.addEventListener === 'function') {
  screen.orientation.addEventListener('change', autoFocusOnRotate);
}

// Кнопка в настройках: включить/выключить авто-концентрацию
document.getElementById('auto-focus').addEventListener('click', () => {
  state.autoFocus = !state.autoFocus;
  render();
  // Включили, а телефон уже лежит горизонтально — сразу переходим в режим
  if (state.autoFocus) setFocus(landscape.matches);
});

// Кнопка в настройках: горизонтальный фокус — всегда горизонтально в концентрации
document.getElementById('h-focus').addEventListener('click', () => {
  state.hFocus = !state.hFocus;
  applyFocusOrientation();   // до render(): он пересчитает текст под новый вид
  render();
});
// Стрелки: направление поворота горизонтального вида (по часовой / против)
document.getElementById('h-focus-cw').addEventListener('click', () => {
  state.hFocusDir = 'cw';
  applyFocusOrientation();
  render();
});
document.getElementById('h-focus-ccw').addEventListener('click', () => {
  state.hFocusDir = 'ccw';
  applyFocusOrientation();
  render();
});

document.addEventListener('touchstart', e => {
  if (e.touches.length !== 2) { pinchStart = 0; return; }
  pinchStart = pinchDistance(e.touches);
  pinchDone = false;
}, { passive: true });

document.addEventListener('touchmove', e => {
  if (!pinchStart || e.touches.length !== 2 || pinchDone) return;
  const d = pinchDistance(e.touches);
  const focused = document.body.classList.contains('focus');
  // Развели на 50 px — включаем, свели на 50 px — выключаем
  if (!focused && d - pinchStart > 50) { pinchDone = true; setFocus(true); }
  else if (focused && pinchStart - d > 50) { pinchDone = true; setFocus(false); }
  if (e.cancelable) e.preventDefault();
}, { passive: false });

document.addEventListener('touchend', e => {
  if (e.touches.length < 2) pinchStart = 0;
}, { passive: true });
document.addEventListener('touchcancel', () => { pinchStart = 0; }, { passive: true });

// Двойной тап по пустому месту — переключает режим концентрации.
// По самому тексту двойной тап по-прежнему ставит закладку.
// Внутри концентрации тапы обрабатывает focusTap* (см. ниже): одиночный —
// пауза/плей, двойной по пустому — выход, двойной по тексту — закладка.
let focusTapTimer = null;
document.addEventListener('click', e => {
  if (document.body.classList.contains('focus')) return;
  if (phraseBlock.contains(e.target)) return;
  if (e.target.closest('button, input, .sheet, .bar')) return;
  if (focusTapTimer) {
    clearTimeout(focusTapTimer);
    focusTapTimer = null;
    setFocus(!document.body.classList.contains('focus'));
    return;
  }
  focusTapTimer = setTimeout(() => { focusTapTimer = null; }, 280);
});

// --- Тапы в режиме концентрации: руки заняты — управление вслепую ----------
// Одиночный тап по любому месту — пауза/плей; двойной по пустому — выход из
// концентрации; двойной по английскому тексту — закладка. Двойной по подписям
// (Rus/IPA/Notes) — как раньше, ничего. Свайп по тексту — соседняя фраза.
// Случайные касания отсекаем: только короткое касание одним пальцем без сдвига.
const FTAP_MS = 400;       // дольше — долгое нажатие или выделение
const FTAP_DIST = 12;      // сдвиг больше — свайп, а не тап
const FTAP_WINDOW = 280;   // окно между тапами для двойного (как у закладки)
const FTAP_DBL_DIST = 40;  // второй тап должен быть рядом с первым

const focusToast = document.getElementById('focus-toast');
let focusToastTimer = null;
function hideFocusToast() {
  if (focusToastTimer !== null) { clearTimeout(focusToastTimer); focusToastTimer = null; }
  focusToast.classList.remove('shown');
}
function showFocusToast(kind) {
  let html = '';
  if (kind === 'play') {
    html = '<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="7 4 20 12 7 20 7 4"/></svg>';
  } else if (kind === 'pause') {
    html = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>';
  } else if (kind === 'fav') {
    html = '<span class="fav">★</span>';
  } else if (kind === 'prev' || kind === 'next') {
    const num = (state.i + 1) + ' / ' + DATA.phrases.length;
    html = kind === 'prev' ? '← ' + num : num + ' →';
  }
  if (!html) return;
  focusToast.innerHTML = html;
  focusToast.classList.add('shown');
  if (focusToastTimer !== null) clearTimeout(focusToastTimer);
  focusToastTimer = setTimeout(() => {
    focusToastTimer = null;
    focusToast.classList.remove('shown');
  }, 900);
}

let ftapPress = null;   // текущее касание — кандидат в тап
let ftapLast = null;    // предыдущий одиночный тап (чтобы поймать двойной)
let ftapTimer = null;   // окно ожидания второго тапа перед паузой/плеем

function focusTapBlocked(target) {
  if (!document.body.classList.contains('focus')) return true;
  if (practice.open) return true;
  if (document.querySelector('.sheet.shown')) return true;
  const pop = document.getElementById('done-pop');
  if (pop && !pop.hidden) return true;
  if (target && target.closest
      && target.closest('button, a, input, textarea, select, label, .sheet, .bar, .practice, .done-pop')) return true;
  if (phraseBusy || phSwiping) return true;
  return false;
}
function focusTapKind(target) {
  if (target && phraseEl.contains(target)) return 'text';
  if (target && phraseBlock.contains(target)) return 'sub';
  return 'empty';
}

document.addEventListener('pointerdown', e => {
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  if (!e.isPrimary || ftapPress) { ftapPress = null; return; }  // второй палец — не тап
  if (focusTapBlocked(e.target)) { ftapPress = null; return; }
  // Выделение снимается касанием текста — такой тап звук не переключает
  if (phraseSel && e.target && e.target.closest && e.target.closest('#phrase-block')) {
    ftapPress = null;
    return;
  }
  ftapPress = { id: e.pointerId, x: e.clientX, y: e.clientY, t: Date.now(),
    target: e.target, kind: focusTapKind(e.target) };
}, true);

document.addEventListener('pointermove', e => {
  if (!ftapPress || e.pointerId !== ftapPress.id) return;
  if (Math.abs(e.clientX - ftapPress.x) > FTAP_DIST
      || Math.abs(e.clientY - ftapPress.y) > FTAP_DIST) ftapPress = null;
}, true);

function onFocusTapUp(e) {
  if (!ftapPress || e.pointerId !== ftapPress.id) return;
  const p = ftapPress;
  ftapPress = null;
  if (e.type === 'pointercancel') return;
  if (Date.now() - p.t > FTAP_MS) return;
  if (Math.abs(e.clientX - p.x) > FTAP_DIST || Math.abs(e.clientY - p.y) > FTAP_DIST) return;
  if (focusTapBlocked(p.target)) return;

  const now = Date.now();
  if (ftapLast && ftapLast.kind === p.kind && now - ftapLast.t <= FTAP_WINDOW
      && Math.hypot(e.clientX - ftapLast.x, e.clientY - ftapLast.y) <= FTAP_DBL_DIST) {
    // Двойной тап: отменяем одиночный и делаем своё действие
    ftapLast = null;
    if (ftapTimer !== null) { clearTimeout(ftapTimer); ftapTimer = null; }
    if (p.kind === 'text') { toggleMark(state.i); showFocusToast('fav'); }
    else if (p.kind === 'empty') setFocus(false);   // выход из концентрации
    return;
  }
  // Одиночный тап подождёт окно: вдруг это первый из двойных
  ftapLast = { t: now, x: e.clientX, y: e.clientY, kind: p.kind };
  if (ftapTimer !== null) clearTimeout(ftapTimer);
  ftapTimer = setTimeout(() => {
    ftapTimer = null;
    ftapLast = null;
    if (!document.body.classList.contains('focus')) return;
    if (practice.open || document.querySelector('.sheet.shown')) return;
    if (state.playing) { stop(); showFocusToast('pause'); }
    else { playCurrent(); showFocusToast('play'); }
  }, FTAP_WINDOW);
}
document.addEventListener('pointerup', onFocusTapUp, true);
document.addEventListener('pointercancel', onFocusTapUp, true);

function isFav(item) { return !!(item && item.favorite); }
function isTrashed(item) { return !!(item && item.trashed); }

// --- Папки уроков ---------------------------------------------------------
function normFolderList(src) {
  if (!Array.isArray(src)) return [];
  return src.filter(f => f && typeof f.id === 'string' && typeof f.name === 'string')
    .map(f => ({ id: f.id, name: f.name,
                 color: typeof f.color === 'string' ? f.color : '',
                 at: Number(f.at) || 0 }));
}

function normDeletedMap(src) {
  const out = {};
  if (src && typeof src === 'object' && !Array.isArray(src)) {
    Object.keys(src).forEach(id => {
      const at = Number(src[id]) || 0;
      if (at > 0) out[id] = at;
    });
  }
  return out;
}

function loadFolders() {
  try {
    folders = normFolderList(JSON.parse(localStorage.getItem(FOLDERS_KEY) || '[]'));
  } catch (e) { folders = []; }
  loadFoldersDeleted();
}

function loadFoldersDeleted() {
  try {
    foldersDeleted = normDeletedMap(JSON.parse(localStorage.getItem(FOLDERS_DELETED_KEY) || '{}'));
  } catch (e) { foldersDeleted = {}; }
}

function saveFolders() {
  try { localStorage.setItem(FOLDERS_KEY, JSON.stringify(folders)); } catch (e) {}
  try { localStorage.setItem(FOLDERS_DELETED_KEY, JSON.stringify(foldersDeleted)); } catch (e) {}
}

function sameFolders(a, b) {
  return a.length === b.length && a.every((f, i) => f.id === b[i].id
    && f.name === b[i].name && (f.color || '') === (b[i].color || '')
    && (Number(f.at) || 0) === (Number(b[i].at) || 0));
}

function sameDeleted(a, b) {
  const ka = Object.keys(a), kb = Object.keys(b);
  return ka.length === kb.length && ka.every(id => a[id] === b[id]);
}

// Слияние списков папок двух устройств: объединение по id, более свежая
// версия (по at) побеждает, удалённые папки (надгробие не старше папки)
// не возвращаются. Операция симметричная — сколько бы устройств ни писали,
// все приходят к одному списку.
function mergeFolders(localList, localDel, remoteList, remoteDel) {
  const deleted = normDeletedMap(localDel);
  const rd = normDeletedMap(remoteDel);
  Object.keys(rd).forEach(id => {
    if (rd[id] > (deleted[id] || 0)) deleted[id] = rd[id];
  });
  const byId = new Map();
  const order = [];
  const addList = src => {
    normFolderList(src).forEach(f => {
      const cur = byId.get(f.id);
      if (!cur) { byId.set(f.id, f); order.push(f.id); return; }
      if (f.at > cur.at) byId.set(f.id, f);
    });
  };
  addList(localList);
  addList(remoteList);
  const list = [];
  order.forEach(id => {
    const f = byId.get(id);
    if (!f) return;
    if (deleted[id] && deleted[id] >= f.at) return;   // папка удалена
    list.push({ id: f.id, name: f.name, color: f.color || '', at: f.at });
  });
  return { folders: list, deleted: deleted };
}

// Применяет слитый список папок к устройству
function applyFolders(merged) {
  const changed = !sameFolders(folders, merged.folders)
    || !sameDeleted(foldersDeleted, merged.deleted);
  folders = merged.folders;
  foldersDeleted = merged.deleted;
  saveFolders();
  if (changed) {
    if (folderFilter && !folderById(folderFilter)) folderFilter = '';
    refreshLessons();
  }
  return changed;
}

// Освобождает уроки удалённых папок: папки больше нет — урок без папки.
// Правки в очереди не трогаем: они уйдут на сервер как есть.
async function clearRemovedFolders(items) {
  let n = 0;
  for (const item of items || []) {
    if (!item || !item.folder) continue;
    if (folderById(item.folder)) continue;
    if (!foldersDeleted[item.folder]) continue;
    const pend = outbox.lessons[item.key] || {};
    if (typeof pend.folder === 'string') continue;
    item.folder = '';
    if (item.data) item.data.folder = '';
    try { await dbPatch(item.key, { folder: '' }); } catch (e) {}
    n += 1;
  }
  return n;
}

function folderById(id) {
  return id ? folders.find(f => f.id === id) || null : null;
}

// Папка урока: только существующая, иначе урок считается «без папки»
function itemFolder(item) {
  if (!item || typeof item.folder !== 'string') return '';
  return folderById(item.folder) ? item.folder : '';
}

// --- Закладки фраз: список и выгрузка в .json ---
const marksSheet = document.getElementById('marks-sheet');
const marksList = document.getElementById('marks-list');
let marksScope = 'lesson';   // 'lesson' — текущий урок, 'all' — все уроки

function anyMarks() {
  return lessons.some(x => !isTrashed(x) && Array.isArray(x.data && x.data.marks)
    && x.data.marks.some(Boolean));
}

function marksNote(text) {
  const el = document.getElementById('marks-note');
  if (!el) return;
  el.textContent = text || '';
}

function openMarks(scope) {
  marksScope = scope;
  document.getElementById('marks-title').textContent = scope === 'all' ? 'All marks' : 'Lesson marks';
  marksNote('');
  renderMarks();
  marksSheet.classList.add('open');
  requestAnimationFrame(() => {
    marksSheet.classList.add('shown');
    focusSheetBody(marksSheet);
  });
}

function closeMarks() {
  const hadFocus = marksSheet.contains(document.activeElement);
  marksSheet.classList.remove('shown');
  if (hadFocus) {
    const back = document.getElementById('marks-lesson');
    restoreFocus(back && !back.disabled ? back : document.getElementById('gear'));
  }
  setTimeout(() => {
    if (!marksSheet.classList.contains('shown')) marksSheet.classList.remove('open');
  }, 260);
}

// Собирает закладки: [{key, title, i, p}] — по текущему уроку или по всем
function collectMarks() {
  const out = [];
  const src = marksScope === 'all'
    ? lessons.filter(x => !isTrashed(x))
    : lessons.filter(x => x.key === DATA.key);
  src.forEach(item => {
    const data = item.data || {};
    const list = Array.isArray(data.marks) ? data.marks : [];
    (data.phrases || []).forEach((p, i) => {
      if (list[i]) out.push({ key: item.key, title: item.title || item.key, i, p });
    });
  });
  return out;
}

function renderMarks() {
  const rows = collectMarks();
  marksList.innerHTML = '';
  if (!rows.length) {
    const d = document.createElement('div');
    d.className = 'empty';
    d.textContent = 'No marks yet. Double-tap a phrase to bookmark it.';
    marksList.appendChild(d);
  }
  rows.forEach(row => {
    const el = document.createElement('div');
    el.className = 'mark-row';

    const btn = document.createElement('button');
    btn.className = 'mark-btn';
    btn.innerHTML = ICON.mark;
    btn.title = 'Remove mark';
    btn.setAttribute('aria-label', 'Remove mark');
    btn.addEventListener('click', () => removeMark(row.key, row.i));

    const text = document.createElement('div');
    text.className = 'mark-text';
    const en = document.createElement('div');
    en.className = 'mark-en';
    en.textContent = row.p.en || '';
    text.appendChild(en);
    if (row.p.ipa) {
      const ipa = document.createElement('div');
      ipa.className = 'mark-ipa';
      ipa.textContent = row.p.ipa;
      text.appendChild(ipa);
    }
    if (row.p.ru) {
      const ru = document.createElement('div');
      ru.className = 'mark-ru';
      ru.textContent = row.p.ru;
      text.appendChild(ru);
    }
    if (row.p.notes) {
      const nt = document.createElement('div');
      nt.className = 'mark-note';
      nt.textContent = row.p.notes;
      text.appendChild(nt);
    }
    if (marksScope === 'all') {
      const ls = document.createElement('div');
      ls.className = 'mark-lesson';
      ls.textContent = row.title;
      text.appendChild(ls);
    }

    el.appendChild(btn);
    el.appendChild(text);
    marksList.appendChild(el);
  });
  document.getElementById('marks-download').disabled = !rows.length;
}

// Снятие закладки в списке убирает её везде — и в уроке, и на GitHub
async function removeMark(key, i) {
  const item = lessons.find(x => x.key === key);
  if (!item || !item.data) return;
  if (!Array.isArray(item.data.marks)) item.data.marks = [];
  item.data.marks[i] = false;
  if (key === DATA.key) {
    marks[i] = false;
    render();
  }
  try { await dbPatch(key, { marks: item.data.marks.slice() }); } catch (e) {}
  renderMarks();
  // В очередь — только снятая фраза: остальные закладки (в т.ч. с других
  // устройств) при слиянии не пострадают
  const diff = {};
  diff[i] = false;
  const n = Array.isArray(item.data.phrases) ? item.data.phrases.length : 0;
  queueLessonPatch(key, { marks: diff, n: n });
  if (!hasToken() || !gh.repo) return;
  try {
    const ok = await flushOutbox();
    if (!ok || outbox.lessons[key]) marksNote('Saved on this device, but not written to GitHub');
  } catch (e) {
    marksNote('Saved on this device, but not written to GitHub: ' + (e.message || e));
  }
}

// Выгрузка закладок в .json — структура как в .lesson, только отмеченные фразы
function downloadMarks() {
  const rows = collectMarks();
  if (!rows.length) return;
  const stamp = new Date();
  const pad = n => String(n).padStart(2, '0');
  const exported = stamp.getFullYear() + '-' + pad(stamp.getMonth() + 1) + '-' + pad(stamp.getDate())
    + 'T' + pad(stamp.getHours()) + ':' + pad(stamp.getMinutes()) + ':' + pad(stamp.getSeconds());
  // Структура как в .lesson: texts — массив, ipa/translation/notes — объекты 01…NN
  const pack = (title, list) => {
    const obj = {
      format: 'shadowing-lesson',
      version: 1,
      title,
      exported,
      texts: list.map(r => r.p.en || ''),
      ipa: {},
      translation: {},
      notes: {},
      marks: [],
    };
    list.forEach((r, i) => {
      const k = String(i + 1).padStart(2, '0');
      obj.ipa[k] = r.p.ipa || '';
      obj.translation[k] = r.p.ru || '';
      obj.notes[k] = r.p.notes || '';
      obj.marks.push(true);
    });
    return obj;
  };
  let data, name;
  if (marksScope === 'all') {
    const byLesson = [];
    rows.forEach(r => {
      let g = byLesson.find(x => x.key === r.key);
      if (!g) { g = { key: r.key, title: r.title, rows: [] }; byLesson.push(g); }
      g.rows.push(r);
    });
    data = { format: 'shadowing-marks', version: 1, exported,
             lessons: byLesson.map(g => pack(g.title, g.rows)) };
    name = 'all_marks.json';
  } else {
    data = pack(DATA.title || DATA.key, rows);
    name = (DATA.key || 'lesson') + '_marks.json';
  }
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// Подпись урока для списка: уровень (B1+), лейбл длины (SHORT/MEDIUM/LONG),
// а если лейбла нет — прежние длительность и число фраз («2:14 · 12»).
function lessonMeta(item) {
  const data = (item && item.data) || {};
  const lvl = String(data.level || '').trim().toUpperCase();
  const label = String(data.length_label || '').trim().toLowerCase();
  if (label === 'short' || label === 'medium' || label === 'long') {
    const len = label.toUpperCase();
    return lvl ? lvl + ' · ' + len : len;
  }
  const n = Array.isArray(data.phrases) ? data.phrases.length : 0;
  let d = Number(data.duration) || 0;
  if (!d && n) {
    const last = data.phrases[n - 1];
    d = Number(last && last.t1) || 0;
  }
  const parts = [];
  if (lvl) parts.push(lvl);
  if (d > 0) parts.push(fmt(d));
  if (n) parts.push(String(n));
  return parts.join(' · ');
}

// --- Прокрутка длинных названий ---------------------------------------------
// Если название не влезает: стоит → плавно уезжает влево до конца текста →
// стоит → плавно гаснет → невидимым возвращается к началу → проявляется →
// пауза и снова по кругу. В списке все длинные названия двигаются одновременно.
const MARQ = {
  hold: 3000,       // пауза на начале текста
  speed: 28,        // px/с
  min: 900,
  max: 9000,
  endHold: 1500,    // пауза на конце текста
  fade: 400,        // плавное исчезновение и появление
  gap: 1000,        // пауза перед новым циклом в списке
  gapTitle: 10000,  // пауза перед новым циклом в шапке — в 10 раз длиннее
  eps: 8,
};
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
let titleSeq = 0;   // поколение цикла в шапке
let listSeq = 0;    // поколение циклов в списке уроков

const sleep = ms => new Promise(r => setTimeout(r, ms));

function marqMover(el) { return el ? el.querySelector('.mover') : null; }

function marqReset(el) {
  const mover = marqMover(el);
  if (!mover) return;
  mover.style.transition = 'none';
  mover.style.transform = 'translateX(0)';
  mover.style.opacity = '1';
  el.classList.remove('is-moving');
}

// Сколько пикселей текст не влезает в свою рамку (с учётом отступов кнопки)
function marqOverflow(el, mover) {
  return Math.round(mover.getBoundingClientRect().width - el.clientWidth);
}

// Бесконечный цикл: пока элемент нужен (alive), название ходит по кругу.
// opts.first — не ждать паузу в начале, начать движение сразу (первый проход
// после тапа в списке); opts.gap — своя пауза перед новым циклом.
async function marqLoop(el, alive, opts) {
  const o = opts || {};
  const gap = o.gap == null ? MARQ.gap : o.gap;
  let first = !!o.first;
  const mover = marqMover(el);
  if (!mover) return;
  marqReset(el);
  el.classList.remove('can-scroll');
  if (reduceMotion.matches) {
    // Без анимации — только мягкая подрезка правого края
    if (marqOverflow(el, mover) > MARQ.eps) el.classList.add('can-scroll');
    return;
  }
  while (alive()) {
    const dist = marqOverflow(el, mover);
    if (dist <= MARQ.eps) { el.classList.remove('can-scroll'); return; }
    el.classList.add('can-scroll');
    if (!first) {
      await sleep(MARQ.hold);
      if (!alive()) return;
    }
    first = false;
    // Ширина могла измениться, пока название стояло
    const d = marqOverflow(el, mover);
    if (d <= MARQ.eps) continue;
    const dur = Math.min(MARQ.max, Math.max(MARQ.min, Math.round(d / MARQ.speed * 1000)));
    el.classList.add('is-moving');
    mover.style.transition = `transform ${dur}ms linear`;
    mover.style.transform = `translateX(${-d}px)`;
    await sleep(dur + 30);
    if (!alive()) return;
    await sleep(MARQ.endHold);
    if (!alive()) return;
    // Плавно гаснет на конце текста
    mover.style.transition = `opacity ${MARQ.fade}ms ease`;
    mover.style.opacity = '0';
    await sleep(MARQ.fade + 20);
    if (!alive()) return;
    // Невидимым возвращается к началу
    mover.style.transition = 'none';
    mover.style.transform = 'translateX(0)';
    el.classList.remove('is-moving');
    void mover.offsetWidth;
    // Проявляется на начале
    mover.style.transition = `opacity ${MARQ.fade}ms ease`;
    mover.style.opacity = '1';
    await sleep(MARQ.fade + 20);
    if (!alive()) return;
    await sleep(gap);
  }
}

// Шапка: свой цикл, не зависит от списка
function startTitleMarquee() {
  const seq = ++titleSeq;
  const alive = () => seq === titleSeq;
  marqReset(titleBtn);
  titleBtn.classList.remove('can-scroll');
  // Меряем после того, как браузер применит новый текст.
  // В шапке пауза перед новым циклом в 10 раз длиннее, чем в списке
  requestAnimationFrame(() => {
    if (alive()) marqLoop(titleBtn, alive, { gap: MARQ.gapTitle });
  });
}

function setTitle(text) {
  const mover = marqMover(titleBtn);
  if (mover) mover.textContent = text;
  document.title = text;
  startTitleMarquee();
}

// Список уроков: двигается только строка текущего урока, чтобы не было
// мельтешения. Остальные длинные названия просто подрезаны справа.
function startListMarquee() {
  const seq = ++listSeq;
  const alive = () => seq === listSeq;
  if (!sheet.classList.contains('open')) return;
  Array.from(lessonsEl.querySelectorAll('.lesson-name')).forEach(el => {
    const row = el.closest('.lesson');
    if (!row || !row.classList.contains('current')) {
      // Не текущий урок: без движения, только мягкая подрезка
      marqReset(el);
      const mover = marqMover(el);
      const over = mover ? marqOverflow(el, mover) > MARQ.eps : false;
      el.classList.toggle('can-scroll', over);
      return;
    }
    // Первый проход — сразу после тапа, без начальной паузы; дальше как обычно
    marqLoop(el, alive, { first: true });
  });
}

// Поворот экрана или другая ширина — обрезка другая, цикл начинаем заново
let marqResizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(marqResizeTimer);
  marqResizeTimer = setTimeout(() => {
    if (DATA.key) startTitleMarquee();
    if (sheet.classList.contains('open')) startListMarquee();
  }, 300);
});

// Свайп строки: вправо — в корзину, влево — из папки в All.
// В корзине свайп влево — вернуть. Долгое нажатие — резервный способ (доступность).
function attachLessonRow(inner, key, inBin, canRoot) {
  const MAX = 112;
  let startX = 0, startY = 0, dx = 0, active = false, axis = null, moved = false;
  let pressTimer = null;
  let suppressUntil = 0;

  const reset = () => {
    inner.style.transform = '';
    inner.classList.remove('dragging');
    active = false;
    axis = null;
    moved = false;
    dx = 0;
  };

  const openFallback = () => {
    pressTimer = null;
    if (!active) return;
    active = false;
    inner.classList.remove('dragging');
    inner.style.transform = '';
    suppressUntil = Date.now() + 500;
    if (inBin) {
      const item = lessons.find(x => x.key === key);
      const title = (item && item.title) || key;
      if (confirm('Restore "' + title + '" to lessons?')) restoreLesson(key);
    } else {
      openLessonMenu(key);
    }
  };

  const onMove = (x, y, ev) => {
    if (!active) return;
    if (!axis) {
      const adx = Math.abs(x - startX), ady = Math.abs(y - startY);
      if (adx < 6 && ady < 6) return;
      axis = adx > ady * 1.2 ? 'x' : 'y';
      if (axis === 'y') {
        clearTimeout(pressTimer);
        pressTimer = null;
        reset();
        return;
      }
    }
    moved = true;
    clearTimeout(pressTimer);
    pressTimer = null;
    // В обычном списке тянем в обе стороны: вправо — Bin, влево — All
    const leftLimit = inBin || canRoot ? -MAX : 0;
    dx = Math.max(leftLimit, Math.min(MAX, x - startX));
    if (ev && ev.cancelable) ev.preventDefault();
    inner.style.transform = 'translateX(' + dx + 'px)';
  };

  const onEnd = () => {
    clearTimeout(pressTimer);
    pressTimer = null;
    if (!active) { reset(); return; }
    const threshold = 72;
    const fireRestore = inBin && dx < -threshold;
    const fireTrash = !inBin && dx > threshold;
    const fireRoot = !inBin && canRoot && dx < -threshold;
    if (moved) suppressUntil = Date.now() + 400;
    if (fireRestore || fireTrash || fireRoot) {
      const to = fireTrash ? MAX : -MAX;
      inner.style.transform = 'translateX(' + to + 'px)';
      active = false;
      axis = null;
      setTimeout(() => {
        if (fireRestore) restoreLesson(key);
        else if (fireTrash) trashLesson(key);
        else setLessonFolder(key, '');
      }, 120);
      return;
    }
    reset();
  };

  inner.addEventListener('pointerdown', e => {
    if (e.target.closest('.lesson-practice, .lesson-star, .lesson-kill')) return;
    if (e.button !== undefined && e.button !== 0) return;
    const p = uiPt(e.clientX, e.clientY);
    startX = p.x; startY = p.y; dx = 0;
    active = true; axis = null; moved = false;
    inner.classList.add('dragging');
    try { inner.setPointerCapture(e.pointerId); } catch (err) {}
    clearTimeout(pressTimer);
    pressTimer = setTimeout(openFallback, 550);
  });
  inner.addEventListener('pointermove', e => {
    const p = uiPt(e.clientX, e.clientY);
    onMove(p.x, p.y, e);
  });
  inner.addEventListener('pointerup', onEnd);
  inner.addEventListener('pointercancel', onEnd);
  // Клик после свайпа или долгого нажатия не должен открывать урок
  inner.addEventListener('click', e => {
    if (Date.now() < suppressUntil) {
      e.preventDefault();
      e.stopPropagation();
    }
  }, true);
}

// --- Папки уроков: чипы, меню действий и ввод имени -----------------------
const menuSheet = document.getElementById('menu-sheet');
const menuList = document.getElementById('menu-list');
const promptSheet = document.getElementById('prompt-sheet');
let promptSubmit = null;

// Маленькое меню снизу: список пунктов с иконками. Если меню уже открыто,
// содержимое меняется на месте (переход «урок → выбор папки» без мигания).
// lessonKey — меню про урок: над пунктами показываем метаданные и summary.
let menuKey = '';          // ключ урока в открытом меню ('' — не про урок)
let summaryBusyKey = '';   // урок, для которого сейчас генерируется описание

function lessonSummaryOf(item) {
  if (!item) return '';
  const raw = item.summary || (item.data && item.data.summary) || '';
  return String(raw).replace(/\\s+/g, ' ').trim();
}

function lessonMenuMeta(item) {
  const data = (item && item.data) || {};
  const parts = [];
  const lvl = String(data.level || '').trim().toUpperCase();
  if (lvl) parts.push(lvl);
  const label = String(data.length_label || '').trim().toLowerCase();
  if (label === 'short' || label === 'medium' || label === 'long') {
    parts.push(label.toUpperCase());
  } else if (Number(data.duration) > 0) {
    parts.push(fmt(Number(data.duration)));
  }
  const n = Array.isArray(data.phrases) ? data.phrases.length : 0;
  if (n) parts.push(n + (n === 1 ? ' phrase' : ' phrases'));
  if (item && item.quiz) parts.push('Practice');
  return parts.join(' · ');
}

function renderMenuInfo() {
  const info = document.getElementById('menu-info');
  const item = menuKey ? lessons.find(x => x.key === menuKey) : null;
  if (!item) { info.hidden = true; return; }
  info.hidden = false;
  const meta = document.getElementById('menu-meta');
  meta.textContent = lessonMenuMeta(item);
  meta.hidden = !meta.textContent;
  const tagsEl = document.getElementById('menu-tags');
  if (tagsEl) {
    tagsEl.textContent = '';
    const tags = Array.isArray(item.data && item.data.tags) ? item.data.tags : [];
    tags.forEach(t => {
      const s = String(t || '').trim();
      if (!s) return;
      const chip = document.createElement('span');
      chip.className = 'menu-tag';
      chip.textContent = '#' + s;
      tagsEl.appendChild(chip);
    });
    tagsEl.hidden = !tagsEl.childNodes.length;
  }
  const sumEl = document.getElementById('menu-summary');
  const genBtn = document.getElementById('menu-gen');
  const hint = document.getElementById('menu-gen-hint');
  const summary = lessonSummaryOf(item);
  if (summary) {
    sumEl.textContent = summary;
    sumEl.hidden = false;
    genBtn.hidden = true;
    hint.hidden = true;
  } else {
    sumEl.textContent = '';
    sumEl.hidden = true;
    genBtn.hidden = false;
    if (summaryBusyKey === item.key) {
      genBtn.disabled = true;
      genBtn.textContent = 'Generating…';
      hint.hidden = true;
    } else {
      const hasKey = !!aiKeys().deepseek;
      genBtn.disabled = !hasKey;
      genBtn.textContent = 'Generate summary';
      hint.hidden = hasKey;
    }
  }
}

const SUMMARY_SYSTEM = 'You are an editor for an English listening and speaking course. '
  + 'Write a short summary of a lesson so the learner can recall what it is about. '
  + 'Return only a JSON object {"summary": "..."} with 1-2 sentences in plain English (B1): '
  + 'what the text is about and its main point. Do not quote phrases verbatim.';

async function generateMenuSummary() {
  const key = menuKey;
  if (!key || summaryBusyKey) return;
  const item = lessons.find(x => x.key === key);
  if (!item || lessonSummaryOf(item)) return;
  if (!aiKeys().deepseek) {
    note('Add a DeepSeek API key in Settings to generate summaries.');
    return;
  }
  const data = item.data || {};
  const texts = (Array.isArray(data.phrases) ? data.phrases : [])
    .map(p => String((p && p.en) || '').trim()).filter(Boolean);
  if (!texts.length) { note('This lesson has no text to summarize.'); return; }
  summaryBusyKey = key;
  if (menuKey === key) renderMenuInfo();
  try {
    const lines = texts.map((t, i) => (i + 1) + '. ' + t).join('\\n');
    const user = 'Lesson title: ' + (item.title || key) + '\\n\\nLesson phrases:\\n' + lines;
    const obj = await dictAsk(SUMMARY_SYSTEM, user, 45000);
    const summary = dictNorm(obj && obj.summary);
    if (!summary) throw new Error('empty summary');
    const live = lessons.find(x => x.key === key);
    if (live) {
      live.summary = summary;
      if (live.data) live.data.summary = summary;
    }
    if (DATA.key === key) DATA.summary = summary;
    try { await dbPatch(key, { summary: summary }); } catch (e) {}
    summaryBusyKey = '';
    if (menuKey === key) renderMenuInfo();
    pushLessonSummary(key, summary).catch(() => {});
  } catch (e) {
    summaryBusyKey = '';
    if (menuKey === key) renderMenuInfo();
    const msg = (e && e.message) ? e.message : String(e);
    note('Could not generate summary: ' + msg);
  }
}

document.getElementById('menu-gen').addEventListener('click', generateMenuSummary);

function openMenuSheet(title, items, lessonKey) {
  menuKey = lessonKey || '';
  document.getElementById('menu-title').textContent = title || '';
  renderMenuInfo();
  menuList.innerHTML = '';
  items.forEach(it => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'menu-item' + (it.danger ? ' danger' : '');
    if (it.icon) b.innerHTML = it.icon;
    const name = document.createElement('span');
    name.className = 'm-name';
    name.textContent = it.label;
    b.appendChild(name);
    if (it.checked) {
      const c = document.createElement('span');
      c.className = 'm-check';
      c.textContent = '✓';
      b.appendChild(c);
    }
    b.addEventListener('click', () => {
      if (it.run) it.run();
      // Если обработчик открыл другое меню, старое содержимое уже заменено
      if (menuList.contains(b)) closeMenuSheet();
    });
    menuList.appendChild(b);
  });
  if (!menuSheet.classList.contains('shown')) {
    menuSheet.classList.add('open');
    requestAnimationFrame(() => {
      menuSheet.classList.add('shown');
      focusSheetBody(menuSheet);
    });
  }
}

function closeMenuSheet() {
  menuSheet.classList.remove('shown');
  setTimeout(() => {
    if (!menuSheet.classList.contains('shown')) menuSheet.classList.remove('open');
  }, 220);
}

// --- Предпросмотр текста урока -------------------------------------------
// Быстро глянуть, что внутри, и решить: открыть урок или убрать в корзину.
// Данные уже в памяти (IndexedDB), поэтому открывается мгновенно и офлайн.
let previewKey = null;

function openPreviewSheet(key) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  previewKey = key;
  closeMenuSheet();
  const data = item.data || {};
  const phrases = Array.isArray(data.phrases) ? data.phrases : [];
  document.getElementById('preview-title').textContent = item.title || key;
  const parts = [];
  const lvl = String(data.level || '').trim().toUpperCase();
  if (lvl) parts.push(lvl);
  const label = String(data.length_label || '').toLowerCase();
  if (label === 'short' || label === 'medium' || label === 'long') {
    parts.push(label.toUpperCase());
  } else if (Number(data.duration) > 0) {
    parts.push(fmt(Number(data.duration)));
  }
  if (phrases.length) {
    parts.push(phrases.length + (phrases.length === 1 ? ' phrase' : ' phrases'));
  }
  if (item.quiz) parts.push('Practice');
  document.getElementById('preview-meta').textContent = parts.join(' · ');
  const list = document.getElementById('preview-list');
  list.innerHTML = '';
  if (!phrases.length) {
    const empty = document.createElement('div');
    empty.className = 'preview-empty';
    empty.textContent = 'This lesson has no text.';
    list.appendChild(empty);
  } else {
    const frag = document.createDocumentFragment();
    phrases.forEach((p, i) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'preview-line';
      const num = document.createElement('span');
      num.className = 'preview-num';
      num.textContent = String(i + 1);
      const txt = document.createElement('span');
      txt.className = 'preview-text';
      const en = document.createElement('span');
      en.textContent = p.en || '';
      txt.appendChild(en);
      const ru = String(p.ru || '').trim();
      if (ru) {
        const sub = document.createElement('span');
        sub.className = 'preview-ru';
        sub.textContent = ru;
        txt.appendChild(sub);
      }
      b.appendChild(num);
      b.appendChild(txt);
      // Тап по фразе — урок откроется сразу на ней
      b.addEventListener('click', () => {
        closePreview();
        closeSheet();
        openLesson(key, i);
      });
      frag.appendChild(b);
    });
    list.appendChild(frag);
  }
  const del = document.getElementById('preview-delete');
  del.textContent = item.trashed ? 'Delete forever' : 'Move to bin';
  previewSheet.classList.add('open');
  requestAnimationFrame(() => {
    previewSheet.classList.add('shown');
    focusSheetBody(previewSheet);
  });
}

function closePreview() {
  previewSheet.classList.remove('shown');
  setTimeout(() => {
    if (!previewSheet.classList.contains('shown')) previewSheet.classList.remove('open');
  }, 260);
}

document.getElementById('preview-open').addEventListener('click', () => {
  const key = previewKey;
  closePreview();
  if (!key) return;
  closeSheet();
  openLesson(key);
});

document.getElementById('preview-delete').addEventListener('click', () => {
  const key = previewKey;
  const item = lessons.find(x => x.key === key);
  closePreview();
  if (!key) return;
  if (item && item.trashed) killLesson(key);
  else trashLesson(key);
});

// --- Объяснение слова/фразы: карточка, секции, кэш, история ---------------
// Смысл объясняется простым английским; русский, этимология и разбор —
// по кнопкам и только тогда, когда действительно нужны.
const DICT_CACHE_KEY = 'ss-player:dict:cache';
const DICT_SAVED_KEY = 'ss-player:dict:saved';
const DICT_RECENT_KEY = 'ss-player:dict:recent';
const DICT_CACHE_LIMIT = 300;
const DICT_SAVED_LIMIT = 300;
const DICT_RECENT_LIMIT = 50;

const DICT_BASE_PROMPT = [
  "You are a concise English learner's dictionary for a Russian speaker.",
  'Explain the English fragment accurately in PLAIN B1 ENGLISH. Use short, clear sentences.',
  'Never use circular definitions and never invent facts. Do not use Russian in this answer.',
  'Return only JSON with this shape:',
  '{',
  '  "text": string,',
  '  "type": "word" | "collocation" | "idiom" | "sentence",',
  '  "ipa": string (British IPA, empty if unsure),',
  '  "pos": string (noun, verb, adjective, phrase...),',
  '  "register": "neutral" | "informal" | "formal" | "slang",',
  '  "level": "A2" | "B1" | "B2" | "C1",',
  '  "frequency": "common" | "less common" | "rare",',
  '  "definition": string (1-2 short sentences in simple English),',
  '  "in_context": string (what it means in the given sentence, in simple English; empty if there is no sentence),',
  '  "fixed_expression": true|false (true for a single word, idiom or stable collocation; false for a free phrase or a sentence),',
  '  "synonyms": string[] (3-5 common English words or phrases),',
  '  "antonyms": string[] (2-4, empty if none),',
  '  "collocations": string[] (3-5 natural word combinations; empty for a full sentence),',
  '  "examples": string[] (2 natural everyday sentences)',
  '}',
  'If the fragment is a free sentence, set type to "sentence", collocations to [], and in_context to "".',
].join('\\n');

const DICT_RU_PROMPT = [
  'You translate English words and phrases into natural Russian, using the sentence context.',
  'Return only JSON: {"translations":[{"text":"...","nuance":"short English label such as neutral, figurative, informal"}]}',
  'Give 2 to 4 options, the most natural first. Keep Russian short: no explanations in Russian.',
].join('\\n');

const DICT_ORIGIN_PROMPT = [
  'You explain the origin of English words and fixed expressions in PLAIN B1 ENGLISH, accurately.',
  'Return only JSON: {"is_fixed_expression": true|false, "summary": string, "detail": string, "certainty": "confident"|"uncertain"}',
  'Only for a single word or a fixed expression or idiom. For a free combination or a sentence set is_fixed_expression to false and leave summary and detail empty.',
  'summary: one short sentence. detail: 2-4 short sentences.',
  'Never invent: if the origin is unknown or disputed, set certainty to "uncertain" and say so honestly.',
].join('\\n');

const DICT_MAP_PROMPT = [
  'You give a cognitive-semantic analysis of an English word or fixed expression.',
  'Write in PLAIN B1 ENGLISH: short sentences, accurate, practical, no mysticism.',
  'Return only JSON: {"is_expression": true|false, "core": string, "image": string, "structure": string, "etymology": string, "pragmatic": string, "boundaries": string, "usage": string}',
  'Each field: 1-2 short sentences.',
  'core: the core meaning. image: a mental picture that helps feel the meaning. structure: how the situation is organised (who does what, with what result). etymology: brief origin, mark uncertainty if disputed. pragmatic: why and when people say it. boundaries: what makes it different from close synonyms. usage: 1-2 natural real-life examples in English.',
  'If the fragment is a free sentence, set is_expression to false and all fields to "".',
].join('\\n');

let dictState = null;
let dictLookupTab = 'recent';

function dictNorm(s) {
  return String(s == null ? '' : s).replace(/\\s+/g, ' ').trim();
}

function dictRead(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return fallback;
    const val = JSON.parse(raw);
    return val == null ? fallback : val;
  } catch (e) { return fallback; }
}

function dictWrite(key, val) {
  try { localStorage.setItem(key, JSON.stringify(val)); } catch (e) {}
}

function dictCache() { return dictRead(DICT_CACHE_KEY, {}); }

function dictCacheGet(key) {
  const c = dictCache();
  return c[key] ? c[key].data : null;
}

function dictCacheSet(key, data) {
  const c = dictCache();
  c[key] = { ts: Date.now(), data: data };
  const keys = Object.keys(c);
  if (keys.length > DICT_CACHE_LIMIT) {
    keys.sort((a, b) => (c[a].ts || 0) - (c[b].ts || 0));
    for (let i = 0; i < keys.length - DICT_CACHE_LIMIT; i++) delete c[keys[i]];
  }
  dictWrite(DICT_CACHE_KEY, c);
}

function dictBaseKey(text, context) {
  return 'b|' + text.toLowerCase() + '|' + (context || '').toLowerCase();
}

function dictSectionKey(kind, text) { return kind + '|' + text.toLowerCase(); }

function dictSavedList() { return dictRead(DICT_SAVED_KEY, []); }
function dictRecentList() { return dictRead(DICT_RECENT_KEY, []); }
function dictSavedWrite(list) { dictWrite(DICT_SAVED_KEY, list.slice(0, DICT_SAVED_LIMIT)); }

async function dictAsk(system, user, timeout) {
  const keys = aiKeys();
  if (!keys.deepseek) {
    const err = new Error('no-key');
    err.code = 'no-key';
    throw err;
  }
  const r = await fetchAi(DEEPSEEK_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + keys.deepseek },
    body: JSON.stringify({
      model: DEEPSEEK_MODEL,
      temperature: 0.2,
      max_tokens: 900,
      response_format: { type: 'json_object' },
      messages: [
        { role: 'system', content: system },
        { role: 'user', content: user },
      ],
    }),
  }, 'DeepSeek', timeout || 30000);
  if (!r.ok) throw new Error(await apiError(r, 'DeepSeek'));
  const data = await r.json();
  let raw = '';
  try { raw = data.choices[0].message.content || ''; } catch (e) {}
  raw = String(raw).trim();
  let obj = null;
  try { obj = JSON.parse(raw); } catch (e) {
    const m = raw.match(/\\{[\\s\\S]*\\}/);
    if (m) { try { obj = JSON.parse(m[0]); } catch (e2) {} }
  }
  if (!obj || typeof obj !== 'object') throw new Error('The answer was not valid JSON. Try again.');
  return obj;
}

function dictStr(v, max) {
  let s = dictNorm(v);
  if (max && s.length > max) s = s.slice(0, max).trim();
  return s;
}

// Кавычки внутри выделенного текста не должны ломать разметку запроса
function dictQuote(s) { return String(s == null ? '' : s).replace(/"/g, "'"); }

function dictList(v, maxItems) {
  if (!Array.isArray(v)) return [];
  const out = [];
  v.forEach(x => {
    const s = dictStr(x, 80);
    if (s && out.indexOf(s) < 0) out.push(s);
  });
  return out.slice(0, maxItems || 6);
}

function dictPick(v, allowed, fallback) {
  const s = String(v || '').toLowerCase().trim();
  return allowed.indexOf(s) >= 0 ? s : fallback;
}

function dictBaseObj(obj, text) {
  return {
    text: dictStr(obj.text || text, 120) || text,
    type: dictPick(obj.type, ['word', 'collocation', 'idiom', 'sentence'], 'word'),
    ipa: dictStr(obj.ipa, 60),
    pos: dictStr(obj.pos, 40),
    register: dictPick(obj.register, ['neutral', 'informal', 'formal', 'slang'], 'neutral'),
    level: dictPick(obj.level, ['a2', 'b1', 'b2', 'c1'], 'b1').toUpperCase(),
    frequency: dictStr(obj.frequency, 20).toLowerCase(),
    definition: dictStr(obj.definition, 400),
    in_context: dictStr(obj.in_context, 400),
    fixed_expression: obj.fixed_expression !== false,
    synonyms: dictList(obj.synonyms, 6),
    antonyms: dictList(obj.antonyms, 5),
    collocations: dictList(obj.collocations, 6),
    examples: dictList(obj.examples, 3),
  };
}

async function dictGetBase(text, context) {
  const hit = dictCacheGet(dictBaseKey(text, context));
  if (hit && hit.definition) return hit;
  let user = 'Fragment: "' + dictQuote(text) + '"';
  user += context ? '\\nSentence: "' + dictQuote(context) + '"' : '\\nSentence: (none)';
  const obj = await dictAsk(DICT_BASE_PROMPT, user, 30000);
  const base = dictBaseObj(obj, text);
  if (!base.definition) throw new Error('No definition in the answer. Try again.');
  dictCacheSet(dictBaseKey(text, context), base);
  return base;
}

async function dictGetSection(kind, text, context) {
  const key = kind === 'ru'
    ? dictSectionKey('ru', text + '|' + (context || ''))
    : dictSectionKey(kind, text);
  const hit = dictCacheGet(key);
  if (hit) return hit;
  let user = 'Fragment: "' + dictQuote(text) + '"';
  if (kind === 'ru' && context) user += '\\nSentence: "' + dictQuote(context) + '"';
  const prompt = kind === 'ru' ? DICT_RU_PROMPT
    : kind === 'origin' ? DICT_ORIGIN_PROMPT : DICT_MAP_PROMPT;
  const obj = await dictAsk(prompt, user, 30000);
  let data;
  if (kind === 'ru') {
    data = { translations: [] };
    const arr = Array.isArray(obj.translations) ? obj.translations : [];
    arr.forEach(x => {
      if (!x || typeof x !== 'object') return;
      const ru = dictStr(x.text, 120);
      if (ru) data.translations.push({ text: ru, nuance: dictStr(x.nuance, 40) });
    });
    data.translations = data.translations.slice(0, 4);
    if (!data.translations.length) throw new Error('No translation in the answer. Try again.');
  } else if (kind === 'origin') {
    data = {
      is_fixed_expression: obj.is_fixed_expression !== false,
      summary: dictStr(obj.summary, 300),
      detail: dictStr(obj.detail, 800),
      certainty: obj.certainty === 'uncertain' ? 'uncertain' : 'confident',
    };
  } else {
    data = {
      is_expression: obj.is_expression !== false,
      core: dictStr(obj.core, 400),
      image: dictStr(obj.image, 400),
      structure: dictStr(obj.structure, 400),
      etymology: dictStr(obj.etymology, 400),
      pragmatic: dictStr(obj.pragmatic, 400),
      boundaries: dictStr(obj.boundaries, 400),
      usage: dictStr(obj.usage, 400),
    };
  }
  dictCacheSet(key, data);
  return data;
}

function dictEl(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

function dictIsSaved(text) {
  const t = dictNorm(text).toLowerCase();
  return dictSavedList().some(x => dictNorm(x.text).toLowerCase() === t);
}

function dictUpdateSaved() {
  if (!dictState) return;
  const on = dictIsSaved(dictState.text);
  dictState.saved = on;
  const b = document.getElementById('explain-save');
  b.disabled = !dictState.base;
  b.classList.toggle('on', on);
  b.textContent = on ? '★' : '☆';
  b.setAttribute('aria-pressed', on ? 'true' : 'false');
}

function dictRefreshSaved(st) {
  const list = dictSavedList();
  const t = dictNorm(st.text).toLowerCase();
  const i = list.findIndex(x => dictNorm(x.text).toLowerCase() === t);
  if (i < 0) return;
  list[i].data = { base: st.base, ru: st.ru, origin: st.origin, map: st.map };
  dictSavedWrite(list);
}

function dictToggleSaved() {
  const st = dictState;
  if (!st) return;
  let list = dictSavedList();
  const t = dictNorm(st.text).toLowerCase();
  const idx = list.findIndex(x => dictNorm(x.text).toLowerCase() === t);
  if (idx >= 0) {
    list.splice(idx, 1);
    note('Removed from My words');
  } else {
    list.unshift({
      text: st.text, context: st.context, ts: Date.now(),
      data: { base: st.base, ru: st.ru, origin: st.origin, map: st.map },
    });
    note('Saved to My words');
  }
  dictSavedWrite(list);
  dictUpdateSaved();
  if (dictLookupTab === 'saved' && lookupSheet.classList.contains('shown')) dictRenderLookup();
}

function dictAddRecent(text, context) {
  let list = dictRecentList();
  const t = dictNorm(text).toLowerCase();
  list = list.filter(x => dictNorm(x.text).toLowerCase() !== t);
  list.unshift({ text: dictNorm(text), context: dictNorm(context || ''), ts: Date.now() });
  dictWrite(DICT_RECENT_KEY, list.slice(0, DICT_RECENT_LIMIT));
}

function dictUpdateActions() {
  const st = dictState;
  const base = st && st.base;
  const rus = document.getElementById('explain-rus');
  const origin = document.getElementById('explain-origin');
  const map = document.getElementById('explain-map');
  const isSentence = !base || base.type === 'sentence';
  const originOff = isSentence || !base || base.fixed_expression === false
    || !!(st && st.originUnavailable);
  const mapOff = isSentence || !base || base.fixed_expression === false
    || !!(st && st.mapUnavailable);
  if (rus) rus.disabled = !base;
  if (origin) {
    origin.hidden = isSentence;
    origin.disabled = originOff;
  }
  if (map) {
    map.hidden = isSentence;
    map.disabled = mapOff;
  }
}

function dictChip(word, ant, target) {
  const b = dictEl('button', 'dict-chip' + (ant ? ' ant' : ''), word);
  b.type = 'button';
  b.addEventListener('click', () => dictLookupWord(word));
  target.appendChild(b);
}

function dictRenderShell() {
  const st = dictState;
  document.getElementById('explain-word').textContent = st.text;
  document.getElementById('explain-ipa').textContent = '';
  document.getElementById('explain-chips').textContent = '';
  document.getElementById('explain-sections').textContent = '';
  const back = document.getElementById('explain-back');
  back.hidden = !st.stack.length;
  const rus = document.getElementById('explain-rus');
  const origin = document.getElementById('explain-origin');
  const map = document.getElementById('explain-map');
  [rus, origin, map].forEach(b => {
    b.classList.remove('on');
    b.disabled = true;
    b.textContent = b.id === 'explain-rus' ? 'Rus'
      : b.id === 'explain-origin' ? 'Origin' : 'Meaning map';
  });
  rus.hidden = false;
  origin.hidden = false;
  map.hidden = false;
  const baseEl = document.getElementById('explain-base');
  baseEl.textContent = '';
  baseEl.appendChild(dictEl('div', 'dict-loading', 'Looking it up…'));
  dictUpdateActions();
  dictUpdateSaved();
}

function dictRenderSections() {
  const st = dictState;
  if (!st) return;
  const wrap = document.getElementById('explain-sections');
  wrap.textContent = '';
  ['ru', 'origin', 'map'].forEach(kind => {
    if (!st[kind] || !st.open || !st.open[kind]) return;
    const sec = dictEl('div', 'dict-section');
    if (kind === 'ru') {
      sec.appendChild(dictEl('h4', null, 'Russian'));
      const box = dictEl('div', 'dict-rus');
      st.ru.translations.forEach(tr => {
        const row = dictEl('div', 'dict-ru-row');
        row.appendChild(dictEl('span', null, tr.text));
        if (tr.nuance) row.appendChild(dictEl('span', 'nuance', tr.nuance));
        box.appendChild(row);
      });
      sec.appendChild(box);
    } else if (kind === 'origin') {
      sec.appendChild(dictEl('h4', null, 'Origin'));
      if (!st.origin.is_fixed_expression) {
        sec.appendChild(dictEl('p', null, 'Not a fixed expression, so there is no separate origin.'));
      } else {
        if (st.origin.summary) sec.appendChild(dictEl('p', null, st.origin.summary));
        if (st.origin.detail) sec.appendChild(dictEl('p', null, st.origin.detail));
        if (st.origin.certainty === 'uncertain') {
          sec.appendChild(dictEl('div', 'dict-note', 'The origin is uncertain or disputed.'));
        }
      }
    } else {
      sec.appendChild(dictEl('h4', null, 'Meaning map'));
      if (!st.map.is_expression) {
        sec.appendChild(dictEl('p', null, 'Not a fixed expression, so there is no meaning map.'));
      } else {
        [
          ['core', 'Core meaning'], ['image', 'Mental image'],
          ['structure', 'Conceptual structure'], ['etymology', 'Etymology'],
          ['pragmatic', 'Pragmatic meaning'], ['boundaries', 'Semantic boundaries'],
          ['usage', 'Real-life usage'],
        ].forEach(pair => {
          const v = st.map[pair[0]];
          if (!v) return;
          sec.appendChild(dictEl('div', 'dict-sub', pair[1]));
          sec.appendChild(dictEl('p', null, v));
        });
      }
    }
    wrap.appendChild(sec);
  });
}

function dictRenderBase() {
  const st = dictState;
  const base = st.base;
  const wrap = document.getElementById('explain-base');
  wrap.textContent = '';
  document.getElementById('explain-ipa').textContent = base.ipa ? '/ ' + base.ipa + ' /' : '';
  const tags = document.getElementById('explain-chips');
  tags.textContent = '';
  [base.pos, base.register !== 'neutral' ? base.register : '',
   base.level, base.frequency].forEach(t => {
    if (t) tags.appendChild(dictEl('span', 'tag', t));
  });
  wrap.appendChild(dictEl('div', 'dict-def', base.definition));
  if (st.context) {
    wrap.appendChild(dictEl('div', 'dict-quote', '“' + st.context + '”'));
  }
  if (base.in_context) {
    wrap.appendChild(dictEl('div', 'dict-context',
      (st.context ? 'In this sentence: ' : '') + base.in_context));
  }
  if (base.type === 'sentence') {
    wrap.appendChild(dictEl('div', 'dict-note',
      'This is a free sentence, not a fixed expression. General meaning only.'));
  }
  if (base.synonyms.length) {
    wrap.appendChild(dictEl('div', 'dict-label', 'Synonyms'));
    const chips = dictEl('div', 'dict-chips');
    base.synonyms.forEach(s => dictChip(s, false, chips));
    wrap.appendChild(chips);
  }
  if (base.antonyms.length) {
    wrap.appendChild(dictEl('div', 'dict-label', 'Antonyms'));
    const chips = dictEl('div', 'dict-chips');
    base.antonyms.forEach(s => dictChip(s, true, chips));
    wrap.appendChild(chips);
  }
  if (base.collocations.length) {
    wrap.appendChild(dictEl('div', 'dict-label', 'Collocations'));
    wrap.appendChild(dictEl('div', 'dict-colloc', base.collocations.join(' · ')));
  }
  if (base.examples.length) {
    wrap.appendChild(dictEl('div', 'dict-label', 'Examples'));
    base.examples.forEach(x => wrap.appendChild(dictEl('div', 'dict-example', x)));
  }
  dictUpdateActions();
  dictRenderSections();
  dictUpdateSaved();
}

function dictRenderError(box, e, retry) {
  box.textContent = '';
  const noKey = e && e.code === 'no-key';
  box.appendChild(dictEl('div', 'dict-error',
    noKey ? 'Add a DeepSeek API key in Settings to use explanations.'
          : 'Could not load: ' + ((e && e.message) || 'connection problem') + '.'));
  const b = dictEl('button', 'dict-mini', noKey ? 'Open Settings' : 'Try again');
  b.type = 'button';
  b.addEventListener('click', noKey ? () => { closeExplain(); openSettings(); } : retry);
  box.appendChild(b);
  dictUpdateActions();
}

async function dictLoadBase() {
  const st = dictState;
  try {
    let base = st.preload && st.preload.base;
    if (!base) base = await dictGetBase(st.text, st.context);
    if (dictState !== st) return;
    st.base = base;
    if (st.preload) {
      ['ru', 'origin', 'map'].forEach(k => {
        if (st.preload[k]) {
          st[k] = st.preload[k];
          st.open = st.open || {};
          st.open[k] = true;
        }
      });
    }
    dictRenderBase();
  } catch (e) {
    if (dictState !== st) return;
    dictRenderError(document.getElementById('explain-base'), e, dictLoadBase);
  }
}

async function dictToggleSection(kind) {
  const st = dictState;
  if (!st || !st.base) return;
  const btn = document.getElementById(kind === 'ru' ? 'explain-rus'
    : kind === 'origin' ? 'explain-origin' : 'explain-map');
  if (st[kind]) {
    st.open = st.open || {};
    st.open[kind] = !st.open[kind];
    btn.classList.toggle('on', !!st.open[kind]);
    dictRenderSections();
    return;
  }
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '…';
  try {
    const data = await dictGetSection(kind, st.text, kind === 'ru' ? st.context : '');
    if (dictState !== st) return;
    st[kind] = data;
    st.open = st.open || {};
    st.open[kind] = true;
    if (kind === 'origin'
        && (!data.is_fixed_expression || (!data.summary && !data.detail))) {
      st.originUnavailable = true;
    }
    if (kind === 'map' && (!data.is_expression || !data.core)) {
      st.mapUnavailable = true;
    }
    btn.classList.add('on');
    dictRenderSections();
    dictRefreshSaved(st);
  } catch (e) {
    if (dictState !== st) return;
    const wrap = document.getElementById('explain-sections');
    const old = wrap.querySelector('[data-err="' + kind + '"]');
    if (old) old.remove();
    const box = dictEl('div', 'dict-section');
    box.setAttribute('data-err', kind);
    box.appendChild(dictEl('h4', null, kind === 'ru' ? 'Russian'
      : kind === 'origin' ? 'Origin' : 'Meaning map'));
    const noKey = e && e.code === 'no-key';
    box.appendChild(dictEl('div', 'dict-error',
      noKey ? 'Add a DeepSeek API key in Settings for this section.'
            : 'Could not load: ' + ((e && e.message) || 'connection problem') + '.'));
    const retry = dictEl('button', 'dict-mini', 'Try again');
    retry.type = 'button';
    retry.addEventListener('click', () => { box.remove(); dictToggleSection(kind); });
    box.appendChild(retry);
    wrap.appendChild(box);
  } finally {
    if (dictState === st) {
      btn.disabled = false;
      btn.textContent = label;
      dictUpdateActions();
      if (st[kind] && st.open && st.open[kind]) btn.classList.add('on');
    }
  }
}

function dictShow(text, context, stack, preload) {
  text = dictNorm(text).slice(0, 200);
  if (!text) return;
  hideSelectionChip();
  dictState = {
    text: text,
    context: dictNorm(context || '').slice(0, 500),
    stack: stack || [],
    base: null, ru: null, origin: null, map: null,
    open: {}, preload: preload || null,
  };
  dictRenderShell();
  if (!explainSheet.classList.contains('shown')) {
    explainSheet.classList.add('open');
    requestAnimationFrame(() => {
      explainSheet.classList.add('shown');
      focusSheetBody(explainSheet);
    });
  }
  dictAddRecent(dictState.text, dictState.context);
  dictLoadBase();
}

function dictOpen(text, context) { dictShow(text, context, [], null); }

function dictLookupWord(word) {
  if (!dictState) { dictOpen(word, ''); return; }
  const stack = dictState.stack.concat([{ text: dictState.text, context: dictState.context }]);
  dictShow(word, '', stack, null);
}

function dictBack() {
  if (!dictState || !dictState.stack.length) return;
  const prev = dictState.stack[dictState.stack.length - 1];
  dictShow(prev.text, prev.context, dictState.stack.slice(0, -1), null);
}

function closeExplain() {
  explainSheet.classList.remove('shown');
  setTimeout(() => {
    if (!explainSheet.classList.contains('shown')) explainSheet.classList.remove('open');
  }, 260);
  hideSelectionChip();
}

function dictRenderLookup() {
  const list = document.getElementById('lookup-list');
  list.textContent = '';
  document.getElementById('lookup-recent').classList.toggle('on', dictLookupTab === 'recent');
  document.getElementById('lookup-saved').classList.toggle('on', dictLookupTab === 'saved');
  const items = dictLookupTab === 'saved' ? dictSavedList() : dictRecentList();
  if (!items.length) {
    list.appendChild(dictEl('div', 'lookup-empty', dictLookupTab === 'saved'
      ? 'No saved words yet. Tap the star in a word card.'
      : 'No lookups yet. Type a word or use a lesson text.'));
    return;
  }
  items.forEach(item => {
    const row = dictEl('div', 'lookup-item-row');
    const b = dictEl('button', 'lookup-item');
    b.type = 'button';
    b.appendChild(dictEl('span', null, item.text));
    const sub = item.context
      || (item.data && item.data.base && item.data.base.definition) || '';
    if (sub) b.appendChild(dictEl('small', null, sub));
    b.addEventListener('click', () => {
      closeLookup();
      dictShow(item.text, item.context || '', [], item.data || null);
    });
    row.appendChild(b);
    if (dictLookupTab === 'saved') {
      const del = dictEl('button', 'lookup-del', '×');
      del.type = 'button';
      del.title = 'Remove';
      del.setAttribute('aria-label', 'Remove from My words');
      del.addEventListener('click', () => {
        const t = dictNorm(item.text).toLowerCase();
        dictSavedWrite(dictSavedList().filter(x => dictNorm(x.text).toLowerCase() !== t));
        if (dictState && dictNorm(dictState.text).toLowerCase() === t) dictUpdateSaved();
        dictRenderLookup();
      });
      row.appendChild(del);
    }
    list.appendChild(row);
  });
}

function openLookup() {
  dictLookupTab = 'recent';
  dictRenderLookup();
  lookupSheet.classList.add('open');
  requestAnimationFrame(() => {
    lookupSheet.classList.add('shown');
    focusSheetBody(lookupSheet);
    const inp = document.getElementById('lookup-input');
    try { inp.focus({ preventScroll: true }); } catch (e) {}
  });
}

function closeLookup() {
  lookupSheet.classList.remove('shown');
  setTimeout(() => {
    if (!lookupSheet.classList.contains('shown')) lookupSheet.classList.remove('open');
  }, 260);
}

function dictLookupSubmit() {
  const inp = document.getElementById('lookup-input');
  const text = dictNorm(inp.value);
  if (!text) return;
  inp.value = '';
  closeLookup();
  dictOpen(text, '');
}

function updateSelectionChip() {
  const sel = window.getSelection && window.getSelection();
  const text = sel && !sel.isCollapsed ? dictNorm(sel.toString()) : '';
  if (!text || !phraseHasSelection()) { hideSelectionChip(); return; }
  // Показываем всё выделение целиком: при протяжке текст плашки обновляется сразу
  const label = 'Explain “' + text + '”';
  const textEl = document.getElementById('sel-chip-text');
  if (textEl.textContent !== label) textEl.textContent = label;
  // Запоминаем выделение: на телефоне касание плашки может снять выделение
  selChip.dataset.text = text;
  selChip.dataset.context = (phrase() || {}).en || '';
  selChip.classList.add('shown');
  document.body.classList.add('selecting-text');
}

function showSelectionChip() { updateSelectionChip(); }

function hideSelectionChip() {
  selChip.classList.remove('shown');
  document.body.classList.remove('selecting-text');
  // Длинный текст прошлого выделения не должен растягивать ряд, пока плашка скрыта
  const textEl = document.getElementById('sel-chip-text');
  if (textEl.textContent !== 'Explain') textEl.textContent = 'Explain';
}

document.getElementById('explain-back').addEventListener('click', dictBack);
document.getElementById('explain-save').addEventListener('click', dictToggleSaved);
document.getElementById('explain-rus').addEventListener('click', () => dictToggleSection('ru'));
document.getElementById('explain-origin').addEventListener('click', () => dictToggleSection('origin'));
document.getElementById('explain-map').addEventListener('click', () => dictToggleSection('map'));
document.getElementById('dict-open').addEventListener('click', openLookup);
document.getElementById('lookup-go').addEventListener('click', dictLookupSubmit);
document.getElementById('lookup-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); dictLookupSubmit(); }
});
document.getElementById('lookup-recent').addEventListener('click', () => {
  dictLookupTab = 'recent'; dictRenderLookup();
});
document.getElementById('lookup-saved').addEventListener('click', () => {
  dictLookupTab = 'saved'; dictRenderLookup();
});
selChip.addEventListener('click', () => {
  const sel = window.getSelection && window.getSelection();
  const text = selChip.dataset.text || (sel && !sel.isCollapsed ? sel.toString() : '');
  const ctx = selChip.dataset.context !== undefined ? selChip.dataset.context
    : ((phrase() || {}).en || '');
  clearPhraseSelection();
  dictOpen(text, ctx);
});
document.addEventListener('pointerdown', e => {
  if (e.target.closest('#sel-chip')) return;
  if (selChip.classList.contains('shown')) hideSelectionChip();
}, true);
// Выделение могло измениться и без pointermove (браузер сам поправил границы)
document.addEventListener('selectionchange', () => {
  if (phraseSel) updateSelectionChip();
});
explainSheet.addEventListener('click', e => { if (e.target === explainSheet) closeExplain(); });
sheetDrag(explainSheet, explainSheet.querySelector('.sheet-body'),
  document.getElementById('explain-grab'), closeExplain);
lookupSheet.addEventListener('click', e => { if (e.target === lookupSheet) closeLookup(); });
sheetDrag(lookupSheet, lookupSheet.querySelector('.sheet-body'),
  document.getElementById('lookup-grab'), closeLookup);

// Долгое нажатие на урок: переместить в папку или отправить в корзину
function openLessonMenu(key) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  openMenuSheet(item.title || key, [
    { icon: ICON.eye, label: 'Preview text', run: () => openPreviewSheet(key) },
    { icon: ICON.folder, label: 'Move to folder…', run: () => openMoveMenu(key) },
    { icon: ICON.trash, label: 'Move to bin', danger: true, run: () => trashLesson(key) },
  ], key);
}

// Выбор папки для урока: текущая отмечена галочкой, «No folder» — убрать
function openMoveMenu(key) {
  const item = lessons.find(x => x.key === key);
  const cur = itemFolder(item);
  const items = [];
  if (cur) {
    items.push({ icon: ICON.x, label: 'No folder', run: () => setLessonFolder(key, '') });
  }
  folders.forEach(f => {
    items.push({ icon: ICON.folder, label: f.name, checked: f.id === cur,
                 run: () => setLessonFolder(key, f.id) });
  });
  items.push({
    icon: ICON.folderPlus, label: 'New folder…',
    run: () => {
      closeMenuSheet();
      openFolderPrompt('New folder', '', name => {
        const f = createFolder(name);
        if (f) setLessonFolder(key, f.id);
      });
    },
  });
  openMenuSheet('Move to folder', items);
}

// Долгое нажатие на чип папки: переименовать, сменить цвет или удалить
function openFolderMenu(id) {
  const f = folderById(id);
  if (!f) return;
  openMenuSheet(f.name, [
    {
      icon: ICON.pencil, label: 'Rename folder',
      run: () => {
        closeMenuSheet();
        openFolderPrompt('Rename folder', f.name, name => renameFolder(id, name));
      },
    },
    { icon: ICON.palette, label: 'Color',
      run: () => openFolderColorMenu(id) },
    { icon: ICON.trash, label: 'Delete folder', danger: true,
      run: () => deleteFolder(id) },
  ]);
}

// Палитра обводки: базовый вариант — как сейчас, без своего цвета
const FOLDER_COLORS = [
  { value: '', name: 'Default' },
  { value: '#f08a3c', name: 'Orange' },
  { value: '#4ecdc4', name: 'Teal' },
  { value: '#e8a04c', name: 'Yellow' },
  { value: '#e05a4f', name: 'Red' },
  { value: '#5aa9e6', name: 'Blue' },
];

function colorDot(value) {
  if (!value) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="7"/></svg>';
  }
  const v = String(value);
  return '<svg viewBox="0 0 24 24" fill="' + v + '" stroke="' + v
    + '" stroke-width="1"><circle cx="12" cy="12" r="7"/></svg>';
}

// #rrggbb → rgba(...): подложка активного чипа в тон цвета папки
function colorWithAlpha(hex, alpha) {
  const m = /^#([0-9a-f]{6})$/i.exec(String(hex || ''));
  if (!m) return '';
  const n = parseInt(m[1], 16);
  return 'rgba(' + ((n >> 16) & 255) + ', ' + ((n >> 8) & 255) + ', '
    + (n & 255) + ', ' + alpha + ')';
}

function openFolderColorMenu(id) {
  const f = folderById(id);
  if (!f) return;
  openMenuSheet('Folder color', FOLDER_COLORS.map(c => ({
    icon: colorDot(c.value),
    label: c.name,
    checked: (f.color || '') === c.value,
    run: () => setFolderColor(id, c.value),
  })));
}

function setFolderColor(id, color) {
  const f = folderById(id);
  if (!f) return;
  const value = FOLDER_COLORS.some(c => c.value === color) ? color : '';
  if ((f.color || '') === value) return;
  f.color = value;
  f.at = Date.now();
  saveFolders();
  refreshLessons();
  pushFolders().then(ok => {
    note(ok ? 'Folder color updated'
      : 'Saved on this device. Add a token in settings to sync it.');
  });
}

function openFolderPrompt(title, value, submit) {
  promptSubmit = submit;
  document.getElementById('prompt-title').textContent = title || 'Folder name';
  const input = document.getElementById('prompt-input');
  input.type = 'text';
  input.maxLength = 40;
  input.value = value || '';
  promptSheet.classList.add('open');
  requestAnimationFrame(() => {
    promptSheet.classList.add('shown');
    input.focus();
    try { input.setSelectionRange(input.value.length, input.value.length); } catch (e) {}
  });
}

function closePrompt() {
  promptSheet.classList.remove('shown');
  setTimeout(() => {
    if (!promptSheet.classList.contains('shown')) promptSheet.classList.remove('open');
  }, 200);
}

function submitPrompt() {
  const input = document.getElementById('prompt-input');
  const limit = input.maxLength > 0 ? input.maxLength : 40;
  const name = String(input.value || '').trim().slice(0, limit);
  if (!name) { input.focus(); return; }
  const fn = promptSubmit;
  promptSubmit = null;
  closePrompt();
  if (fn) fn(name);
}

function newFolderFromChips() {
  openFolderPrompt('New folder', '', name => {
    const f = createFolder(name);
    if (!f) return;
    folderFilter = f.id;
    refreshLessons();
    note('Folder created. Long-press a lesson to move it here.');
  });
}

function createFolder(name) {
  const clean = String(name || '').trim().slice(0, 40);
  if (!clean) return null;
  const same = folders.find(f => f.name.toLowerCase() === clean.toLowerCase());
  if (same) return same;   // папка с таким именем уже есть — не плодим дубли
  // Случайный хвост в id: два устройства могут создать папку в одну и ту же мс
  const f = { id: 'f' + Date.now().toString(36) + Math.floor(Math.random() * 1296).toString(36),
              name: clean, color: '', at: Date.now() };
  delete foldersDeleted[f.id];
  folders.push(f);
  saveFolders();
  pushFolders();
  return f;
}

function renameFolder(id, name) {
  const f = folderById(id);
  const clean = String(name || '').trim().slice(0, 40);
  if (!f || !clean || f.name === clean) return;
  if (folders.some(x => x.id !== id && x.name.toLowerCase() === clean.toLowerCase())) {
    note('A folder with this name already exists.');
    return;
  }
  f.name = clean;
  f.at = Date.now();
  saveFolders();
  refreshLessons();
  pushFolders();
}

function deleteFolder(id) {
  const f = folderById(id);
  if (!f) return;
  folders = folders.filter(x => x.id !== id);
  // Надгробие: без него папка вернулась бы с другого устройства
  foldersDeleted[id] = Date.now();
  saveFolders();
  if (folderFilter === id) folderFilter = '';
  // Уроки удалённой папки остаются на месте, но без папки — и в облаке тоже
  lessons.forEach(item => {
    if (item.folder !== id) return;
    item.folder = '';
    if (item.data) item.data.folder = '';
    dbPatch(item.key, { folder: '' }).catch(() => {});
    queueLessonPatch(item.key, { folder: '' });
  });
  refreshLessons();
  // Сначала отправляем освобождённые уроки, потом список папок — по очереди,
  // чтобы записи в marks.json не конфликтовали между собой
  (async () => {
    if (hasToken() && gh.repo) {
      try { await flushOutbox(); } catch (e) {}
    }
    const ok = await pushFolders();
    note(ok ? 'Folder "' + f.name + '" deleted.'
      : 'Folder removed on this device. Add a token in settings to sync it.');
  })();
}

// Список папок лежит в marks.json. Не перезаписываем его «как есть»: сначала
// сливаем со списком из облака (объединение + свежесть по at + надгробия),
// пишем только при реальных отличиях; при конфликте перечитываем и повторяем.
async function pushFolders() {
  if (!hasToken() || !gh.repo) {
    note('Saved on this device. Add a token in settings to sync folders.');
    return false;
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const data = await readMarksRemote();
    if (!data) return false;
    const merged = mergeFolders(folders, foldersDeleted, data.folders, data.folders_deleted);
    applyFolders(merged);
    const same = sameFolders(normFolderList(data.folders), merged.folders)
      && sameDeleted(normDeletedMap(data.folders_deleted), merged.deleted);
    if (same) return true;
    data.folders = merged.folders;
    if (Object.keys(merged.deleted).length) data.folders_deleted = merged.deleted;
    else delete data.folders_deleted;
    try {
      await ghPutFile(MARKS, new TextEncoder().encode(JSON.stringify(data, null, 1)),
        'Marks: folders');
      return true;
    } catch (e) {
      if (attempt === 2) return false;
    }
  }
  return false;
}

// Папка урока живёт в marks.json рядом с избранным: {folder: id}
async function setLessonFolder(key, folderId) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  const id = folderById(folderId) ? folderId : '';
  item.folder = id;
  if (item.data) item.data.folder = id;
  try { await dbPatch(key, { folder: id }); } catch (e) {}
  await loadLessons();
  refreshLessons();
  const label = id ? '"' + folderById(id).name + '"' : 'All';
  queueLessonPatch(key, { folder: id });
  if (!hasToken() || !gh.repo) {
    note('Saved on this device. Add a token in settings to sync folders.');
    return;
  }
  let ok = false;
  try { ok = await flushOutbox(); } catch (e) { ok = false; }
  const sent = ok && !outbox.lessons[key];
  note(sent ? 'Moved to ' + label : 'Saved on this device, but not written to GitHub');
}

// Чипы папок под шапкой списка: All · папки · Unfiled · +
function renderFolderChips() {
  const el = document.getElementById('folders');
  el.hidden = trashMode;
  el.innerHTML = '';
  if (trashMode) return;
  const chips = [{ id: '', name: 'All' }];
  folders.forEach(f => chips.push({ id: f.id, name: f.name, color: f.color || '' }));
  chips.forEach(c => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'folder-chip' + (folderFilter === c.id ? ' on' : '');
    b.textContent = c.name;
    b.title = c.name;
    // Свой цвет: обводка и название одним цветом, у выбранной — ярче
    if (c.color) {
      b.style.color = c.color;
      b.style.borderColor = c.color;
      if (folderFilter === c.id) {
        b.style.background = colorWithAlpha(c.color, 0.12);
      } else {
        b.style.opacity = '.72';
      }
    }
    b.addEventListener('click', () => {
      folderFilter = c.id;
      refreshLessons();
    });
    attachFolderChipHold(b, c.id);
    el.appendChild(b);
  });
  const add = document.createElement('button');
  add.type = 'button';
  add.className = 'folder-chip add';
  add.textContent = '+';
  add.title = 'New folder';
  add.setAttribute('aria-label', 'New folder');
  add.addEventListener('click', newFolderFromChips);
  el.appendChild(add);
  const active = el.querySelector('.folder-chip.on');
  if (active) {
    try { active.scrollIntoView({ inline: 'center', block: 'nearest' }); } catch (e) {}
  }
}

// Долгое нажатие на чип: та же логика, что у строк уроков
function attachFolderChipHold(chip, id) {
  if (!id) return;
  let timer = null, sx = 0, sy = 0, suppress = 0;
  const clear = () => { if (timer) { clearTimeout(timer); timer = null; } };
  chip.addEventListener('pointerdown', e => {
    if (e.button !== undefined && e.button !== 0) return;
    sx = e.clientX; sy = e.clientY; suppress = 0;
    clear();
    timer = setTimeout(() => {
      timer = null;
      suppress = Date.now() + 600;
      openFolderMenu(id);
    }, 500);
  });
  chip.addEventListener('pointermove', e => {
    if (!timer) return;
    if (Math.abs(e.clientX - sx) > 6 || Math.abs(e.clientY - sy) > 6) clear();
  });
  chip.addEventListener('pointerup', clear);
  chip.addEventListener('pointercancel', clear);
  chip.addEventListener('click', e => {
    if (Date.now() < suppress) { e.preventDefault(); e.stopPropagation(); }
  }, true);
}

function refreshLessons() {
  const titleEl = document.getElementById('sheet-title');
  const favBtn = document.getElementById('fav-filter');
  const sortBtn = document.getElementById('sort-btn');
  const trashBtn = document.getElementById('trash-open');
  const killAllBtn = document.getElementById('trash-kill-all');
  const badge = document.getElementById('trash-badge');
  const addBtn = document.getElementById('add');
  const syncBtn = document.getElementById('sync');
  const foot = document.querySelector('#sheet .sheet-foot');
  const trashed = lessons.filter(isTrashed);
  const favs = lessons.filter(x => !isTrashed(x) && isFav(x));
  // Фильтр избранного не должен оставлять пустой список без возможности выйти
  if (favOnly && !favs.length) favOnly = false;
  // Удалённая папка — возвращаемся ко всем
  if (folderFilter && !folderById(folderFilter)) folderFilter = '';

  titleEl.textContent = trashMode ? 'Bin' : 'Lessons';
  favBtn.hidden = trashMode;
  favBtn.disabled = !favs.length;
  favBtn.title = favs.length ? 'Favorites only' : 'No favorite lessons';
  favBtn.setAttribute('aria-label', favBtn.title);
  favBtn.classList.toggle('on', favOnly);
  favBtn.setAttribute('aria-pressed', favOnly ? 'true' : 'false');
  sortBtn.hidden = trashMode;
  sortBtn.classList.toggle('on', sortMode === 'plays');
  sortBtn.title = sortMode === 'plays'
    ? 'Sort: by plays (fewest first)'
    : 'Sort: by date added (newest first)';
  // Кнопка корзины — переключатель «Уроки ↔ Корзина»
  trashBtn.hidden = false;
  trashBtn.classList.toggle('on', trashMode);
  trashBtn.disabled = !trashMode && !trashed.length;
  trashBtn.title = trashMode ? 'Back to lessons' : (trashed.length ? 'Trash' : 'Bin is empty');
  trashBtn.setAttribute('aria-label', trashBtn.title);
  killAllBtn.hidden = !trashMode;
  killAllBtn.disabled = !trashed.length;
  badge.hidden = !trashed.length;
  badge.textContent = String(trashed.length);
  // В корзине нет ни «Добавить», ни синхронизации — только удаление всех
  addBtn.hidden = trashMode;
  if (syncBtn) syncBtn.hidden = trashMode;
  if (foot) foot.hidden = trashMode;
  syncPracticeButtons();
  renderFolderChips();

  lessonsEl.innerHTML = '';
  let list = trashMode ? trashed
    : lessons.filter(x => !isTrashed(x) && (!favOnly || isFav(x))
        && (!folderFilter || itemFolder(x) === folderFilter));
  if (sortMode === 'plays' && !trashMode) {
    list = list.slice().sort((a, b) => playCount(a.key) - playCount(b.key)
      || (b.added || 0) - (a.added || 0));
  } else {
    list = list.slice().sort((a, b) => (b.added || 0) - (a.added || 0)
      || (a.title || '').localeCompare(b.title || ''));
  }
  if (!list.length) {
    const d = document.createElement('div');
    d.className = 'empty';
    d.textContent = trashMode ? 'Trash is empty.'
      : favOnly ? 'No favorite lessons.'
      : folderFilter ? 'This folder is empty. Long-press a lesson to move it here.'
      : 'No lessons yet. Tap "Add".';
    lessonsEl.appendChild(d);
    startListMarquee();   // останавливает прежнюю очередь, если она шла
    return;
  }
  list.forEach(item => {
    const row = document.createElement('div');
    row.className = 'lesson' + (item.key === DATA.key ? ' current' : '');

    const action = document.createElement('div');
    const inner = document.createElement('div');
    inner.className = 'lesson-inner';
    // Правое действие: свайп влево убирает урок из папки в All
    let rootAction = null;

    const name = document.createElement('button');
    name.className = 'lesson-name';
    const nm = document.createElement('span');
    nm.className = 'mover';
    nm.textContent = item.title || item.key;
    name.appendChild(nm);

    if (trashMode) {
      // Вернуть можно свайпом влево; череп — насовсем
      action.className = 'lesson-action restore';
      action.innerHTML = ICON.back + '<span>Restore</span>';

      const kill = document.createElement('button');
      kill.className = 'lesson-kill';
      kill.innerHTML = ICON.skull;
      kill.title = hasToken() ? 'Delete permanently' : 'Delete from this device';
      kill.setAttribute('aria-label', kill.title);
      kill.disabled = false;
      kill.addEventListener('click', () => killLesson(item.key));

      // Название и счётчик — в одной строке, чтобы счётчик прилегал к названию
      const line = document.createElement('div');
      line.className = 'lesson-line';
      line.appendChild(name);
      line.addEventListener('click', () => pickLesson(item.key));
      inner.appendChild(line);
      inner.appendChild(kill);
    } else {
      action.className = 'lesson-action trash';
      action.innerHTML = ICON.trash + '<span>Bin</span>';
      if (itemFolder(item)) {
        rootAction = document.createElement('div');
        rootAction.className = 'lesson-action root';
        rootAction.innerHTML = ICON.home + '<span>All</span>';
      }

      const star = document.createElement('button');
      star.className = 'lesson-star' + (isFav(item) ? ' on' : '');
      star.innerHTML = ICON.star;
      star.title = isFav(item) ? 'Remove from favorites' : 'Add to favorites';
      star.setAttribute('aria-label', star.title);
      star.setAttribute('aria-pressed', isFav(item) ? 'true' : 'false');
      star.addEventListener('click', () => toggleLessonFav(item.key));

      // Счётчик прослушиваний — степенью сразу после названия (Money² или new).
      // Внутри одной строки с названием: у короткого названия цифра прилегает
      // к тексту, у длинного остаётся справа и не уезжает с прокруткой.
      const n = playCount(item.key);
      const cnt = document.createElement('span');
      cnt.className = 'lesson-plays' + (n > 0 ? '' : ' is-new');
      cnt.textContent = n > 0 ? String(n) : 'new';

      const line = document.createElement('div');
      line.className = 'lesson-line';
      line.appendChild(name);
      line.appendChild(cnt);
      line.addEventListener('click', () => pickLesson(item.key));
      // Длительность и число фраз — мелким серым
      const meta = document.createElement('span');
      meta.className = 'lesson-meta';
      meta.textContent = lessonMeta(item);

      // Значок Practice: цвет = состояние последней попытки
      const status = practiceStatusOf(item);
      const pr = document.createElement('button');
      pr.className = 'lesson-practice ' + status;
      pr.innerHTML = ICON.practice;
      pr.title = PRACTICE_STATUS_TEXT[status] || 'Practice';
      pr.setAttribute('aria-label', pr.title);
      if (status === 'disabled') pr.setAttribute('aria-disabled', 'true');
      pr.addEventListener('click', e => {
        e.stopPropagation();
        if (status === 'disabled') {
          note(PRACTICE_STATUS_TEXT.disabled);
          return;
        }
        startPracticeForLesson(item.key, pr);
      });

      inner.appendChild(star);
      inner.appendChild(line);
      inner.appendChild(meta);
      inner.appendChild(pr);
    }
    row.appendChild(action);
    if (rootAction) row.appendChild(rootAction);
    row.appendChild(inner);
    attachLessonRow(inner, item.key, trashMode, !!rootAction);
    lessonsEl.appendChild(row);
  });
  startListMarquee();
}

async function loadLessons() {
  try {
    lessons = (await dbAll()).sort((a, b) => (a.title || '').localeCompare(b.title || ''));
  } catch (e) {
    lessons = [];
  }
}

async function openLesson(key, startAt) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  clearPhraseSelection();
  stop();
  if (audioUrl) { URL.revokeObjectURL(audioUrl); audioUrl = null; }
  if (bgUrl) { URL.revokeObjectURL(bgUrl); bgUrl = null; }
  if (pvUrl) { URL.revokeObjectURL(pvUrl); pvUrl = null; }
  bgAudio.pause();
  try { bgAudio.removeAttribute('src'); } catch (e) {}
  pvAudio.pause();
  try { pvAudio.removeAttribute('src'); } catch (e) {}
  backgroundMode = false;
  previewBgMode = false;
  continuousMode = false;
  DATA = item.data;
  currentQuiz = null;
  syncPracticeButtons();
  audioUrl = URL.createObjectURL(item.blob);
  audio.src = audioUrl;
  // Фоновый трек готовим заранее: на заблокированном экране ждать загрузку нельзя
  bgBlob = item.bgBlob || null;
  if (bgBlob) {
    bgUrl = URL.createObjectURL(bgBlob);
    bgAudio.src = bgUrl;
    try { bgAudio.load(); } catch (e) {}
  }
  // Трек ознакомления — тоже заранее, у него своя пауза 50%
  pvBlob = item.pvBlob || null;
  if (pvBlob) {
    pvUrl = URL.createObjectURL(pvBlob);
    pvAudio.src = pvUrl;
    try { pvAudio.load(); } catch (e) {}
  }
  loadMarks();
  loadHeard();              // прогресс прослушивания переживает закрытие плеера
  state.preview = false;    // режим ознакомления не запоминаем
  if (Number.isInteger(startAt)) {
    // Открытие с конкретной фразы (например, из предпросмотра текста)
    const last = Math.max(0, (Array.isArray(DATA.phrases) ? DATA.phrases.length : 0) - 1);
    state.i = Math.max(0, Math.min(startAt, last));
  } else {
    state.i = loadPos(key);   // возвращаемся на фразу, где остановились
  }
  state.rep = 0;
  state.phase = 'speech';
  try { localStorage.setItem(LAST_KEY, key); } catch (e) {}
  setTitle(DATA.title || key);
  try { audio.currentTime = phrase().t0 || 0; } catch (e) {}
  if ('mediaSession' in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: DATA.title, artist: 'Shadowing Studio', album: 'Shadowing Studio',
      artwork: ARTWORK,
    });
  }
  updateMediaPosition();
  // Новый урок — прогресс начинается с его сохранённой фразы
  resetProgress();
  render();
  // Вопросы Practice подгружаем в фоне: попап завершения покажет кнопку,
  // только если они есть.
  loadQuizForLesson(item);
}

// Убирает открытый урок с экрана (после удаления или отправки в корзину)
function clearCurrent() {
  stop();
  if (audioUrl) { URL.revokeObjectURL(audioUrl); audioUrl = null; }
  if (bgUrl) { URL.revokeObjectURL(bgUrl); bgUrl = null; }
  if (pvUrl) { URL.revokeObjectURL(pvUrl); pvUrl = null; }
  bgAudio.pause();
  try { bgAudio.removeAttribute('src'); } catch (e) {}
  pvAudio.pause();
  try { pvAudio.removeAttribute('src'); } catch (e) {}
  bgBlob = null;
  pvBlob = null;
  backgroundMode = false;
  previewBgMode = false;
  continuousMode = false;
  audio.removeAttribute('src');
  DATA = { title: '', key: '', duration: 0, phrases: [] };
  currentQuiz = null;
  syncPracticeButtons();
  marks = [];
  state.rep = 0;
  state.preview = false;
  state.phase = 'speech';
  titleBtn.querySelector('.mover').textContent = 'Lessons';
  document.title = 'Lessons';
  startTitleMarquee();   // сбрасывает возможную прокрутку прошлого урока
  shownPos = 0;
  render();
}

async function trashLesson(key) {
  try { await dbPatch(key, { trashed: true }); } catch (e) {}
  await loadLessons();
  if (key === DATA.key) {
    clearCurrent();
    const next = lessons.find(x => !isTrashed(x));
    if (next) await openLesson(next.key);
  }
  refreshLessons();
}

async function restoreLesson(key) {
  try { await dbPatch(key, { trashed: false }); } catch (e) {}
  await loadLessons();
  refreshLessons();
}

async function toggleLessonFav(key) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  const value = !isFav(item);
  try { await dbPatch(key, { favorite: value }); } catch (e) {}
  await loadLessons();
  refreshLessons();
  // Пометка уходит в файл урока на GitHub — тогда её видно на любом устройстве
  pushFavorite(key, value);
}

async function killLesson(key) {
  const item = lessons.find(x => x.key === key);
  if (!item) return;
  const title = item.title || key;
  const remote = hasToken();
  const question = remote
    ? 'Delete the lesson "' + title + '" permanently?\\n\\n'
      + 'It will disappear from the player and the file will be deleted from GitHub. This cannot be undone.'
    : 'Delete the lesson "' + title + '" from this device?\\n\\n'
      + 'The file will stay on GitHub and will come back after syncing.';
  if (!confirm(question)) return;
  note('Deleting "' + title + '"…');
  if (remote) {
    try {
      await ghDeleteLesson(item);
    } catch (e) {
      note('Could not delete from GitHub: ' + (e.message || e) + '. The lesson stays in the trash.');
      return;
    }
  }
  try { await dbDelete(key); } catch (e) {}
  try { localStorage.removeItem(POS_KEY + key); } catch (e) {}
  await loadLessons();
  if (key === DATA.key) {
    clearCurrent();
    const next = lessons.find(x => !isTrashed(x));
    if (next) await openLesson(next.key);
  }
  refreshLessons();
  note(remote ? 'Lesson "' + title + '" deleted.'
    : 'Lesson "' + title + '" deleted from this device.');
}

async function killAllTrashed() {
  const trashed = lessons.filter(isTrashed);
  if (!trashed.length) return;
  const remote = hasToken();
  const question = remote
    ? 'Delete all ' + trashed.length + ' lessons from the bin permanently?\\n\\n'
      + 'They will be removed from GitHub. This cannot be undone.'
    : 'Delete all ' + trashed.length + ' lessons from the bin on this device?\\n\\n'
      + 'The files will stay on GitHub and can be downloaded again after syncing.';
  if (!confirm(question)) return;
  note('Deleting ' + trashed.length + ' lessons…');
  let done = 0, failed = 0;
  for (const item of trashed) {
    try {
      if (remote) await ghDeleteLesson(item);
      try { await dbDelete(item.key); } catch (e) {}
      try { localStorage.removeItem(POS_KEY + item.key); } catch (e) {}
      done += 1;
    } catch (e) {
      failed += 1;
    }
  }
  try { await loadLessons(); } catch (e) {}
  if (DATA.key && !lessons.some(x => x.key === DATA.key)) clearCurrent();
  refreshLessons();
  const where = remote ? '' : ' from this device';
  note(failed
    ? 'Deleted ' + done + where + ', could not delete ' + failed + '. The rest stays in the bin.'
    : 'Deleted ' + done + ' lesson' + (done === 1 ? '' : 's') + where + '.');
  // Корзина опустела — возвращаемся к урокам
  if (!lessons.some(isTrashed)) switchToLessons();
}

async function importFiles(files) {
  let ok = 0;
  const errors = [];
  for (const f of files) {
    try {
      const { data, blob, bgBlob } = await parseLesson(f);
      const key = data.key || f.name.replace(/[.]lesson$/i, '');
      data.key = key;
      await dbPut({ key, title: data.title || key, data, blob, bgBlob, file: f.name,
                    favorite: !!data.favorite, trashed: false, added: Date.now() });
      ok += 1;
    } catch (e) {
      errors.push(f.name + ': ' + (e.message || e));
    }
  }
  await loadLessons();
  if (ok && !DATA.key) {
    const first = lessons.find(x => !isTrashed(x));
    if (first) await openLesson(first.key);
  }
  refreshLessons();
  if (errors.length) {
    note('Not added: ' + errors.join('; '));
  } else if (ok) {
    note('Lessons added: ' + ok);
  }
}

// --- Уроки с компьютера (манифест lessons.json рядом с плеером) ---
// Программа выгружает уроки в ту же папку, где лежит player.html; плеер при
// запуске читает lessons.json и скачивает новые или изменённые уроки.
const MANIFEST = 'lessons.json';
// Избранное и закладки — отдельный маленький файл. Раньше каждое изменение
// пересобирало и заново заливало весь урок (до 8 МБ) — это тратило трафик
// и засоряло историю репозитория.
const MARKS = 'marks.json';
let syncing = false;

// Уроки лежат в папке docs/, а Pages отдаёт её как корень сайта.
// Поэтому файлы ищем рядом с плеером, а если там нет — в docs/.
function lessonUrl(name) {
  const here = location.pathname;
  const base = here.endsWith('/') ? here : here.slice(0, here.lastIndexOf('/') + 1);
  return base + encodeURIComponent(name);
}

function lessonUrlAlt(name) {
  const here = location.pathname;
  const base = here.endsWith('/') ? here : here.slice(0, here.lastIndexOf('/') + 1);
  return base + 'docs/' + encodeURIComponent(name);
}

// Скачивание с повтором: на телефоне связь рвётся, и один сбой не должен
// оставлять урок недокачанным.
async function fetchRetry(url, tries = 3) {
  let last = null;
  for (let n = 0; n < tries; n++) {
    try {
      const r = await fetch(url, { cache: 'no-store' });
      if (r.ok) return r;
      last = new Error(r.status + ' ' + url);
      if (r.status === 404) break;
    } catch (e) {
      last = e;
    }
    if (n < tries - 1) await new Promise(ok => setTimeout(ok, 400 * (n + 1)));
  }
  throw last || new Error('could not download ' + url);
}

// Пробует оба адреса: рядом с плеером и в docs/.
async function fetchLesson(name, query) {
  const q = query || '';
  try {
    return await fetchRetry(lessonUrl(name) + q);
  } catch (e) {
    return await fetchRetry(lessonUrlAlt(name) + q);
  }
}

function setSyncState(kind) {
  const btn = document.getElementById('sync');
  if (!btn) return;
  btn.classList.remove('busy', 'done', 'fail');
  if (kind) btn.classList.add(kind);
  btn.disabled = kind === 'busy';
  btn.title = kind === 'busy' ? 'Syncing…'
    : kind === 'done' ? 'Synced'
    : kind === 'fail' ? 'Sync failed — tap to retry'
    : 'Load lessons uploaded from the computer';
}

async function syncFromManifest(manual) {
  if (syncing) return;
  syncing = true;
  setSyncState('busy');
  let addedCount = 0, updated = 0, failed = 0, metaChanged = 0;
  try {
    const res = await fetchLesson(MANIFEST, '?t=' + Date.now());
    const manifest = await res.json();
    applyManifestConfig(manifest);
    const list = Array.isArray(manifest.lessons) ? manifest.lessons : [];
    const known = new Map((await dbAll()).map(x => [x.key, x]));
    // Качаем только новые и изменившиеся уроки (сравниваем отпечаток stamp)
    const todo = [];
    for (const item of list) {
      const key = item.key || item.file;
      if (!key || !item.file) continue;
      const have = known.get(key);
      if (have && have.stamp === item.stamp) {
        // Файл урока не менялся, но флаги Practice и описание могли обновиться
        const patch = {};
        const q = !!item.quiz;
        const qs = String(item.quiz_stamp || '');
        if (!!have.quiz !== q || String(have.quizStamp || '') !== qs) {
          patch.quiz = q;
          patch.quizStamp = qs;
        }
        // Локальное описание, ещё не ушедшее в GitHub (очередь), не перетираем
        const sm = dictNorm(item.summary);
        if (sm && !outbox.summary[key] && dictNorm(have.summary) !== sm) patch.summary = sm;
        if (Object.keys(patch).length) {
          try {
            await dbPatch(key, patch);
            Object.assign(have, patch);
            metaChanged += 1;
          } catch (e) {}
        }
        continue;
      }
      todo.push({ item, key, have });
    }
    // По 3 урока одновременно: быстрее, но телефон не захлёбывается
    const LANES = 3;
    let next = 0, finished = 0;
    const total = todo.length;
    if (total) note('Downloading lessons: 0 of ' + total);
    const lane = async () => {
      while (next < todo.length) {
        const { item, key, have } = todo[next++];
        try {
          // ?s=stamp обходит кэш GitHub Pages (10 минут): иначе после
          // пересборки урока телефон мог сохранить старую копию под новым stamp.
          const stampQuery = '?s=' + encodeURIComponent(item.stamp || String(Date.now()));
          const r = await fetchLesson(item.file, stampQuery);
          const { data, blob, bgBlob, pvBlob } = lessonFromZip(await readZip(await r.arrayBuffer()));
          data.key = key;
          // Пометки, сделанные на этом устройстве, важнее старых из файла
          const fav = have && typeof have.favorite === 'boolean' ? have.favorite : !!data.favorite;
          const trashed = have ? !!have.trashed : false;
          const folder = have && typeof have.folder === 'string' ? have.folder : '';
          const addedAt = have && have.added ? have.added : Date.now();
          // Закладки, поставленные на телефоне, могли ещё не уйти в файл
          if (have && have.data && Array.isArray(have.data.marks)) data.marks = have.data.marks;
          const summary = outbox.summary[key] || dictNorm(item.summary) || dictNorm(data.summary)
            || (have && dictNorm(have.summary)) || '';
          if (summary) data.summary = summary;
          await dbPut({ key, title: data.title || key, data, blob, bgBlob, pvBlob,
                        stamp: item.stamp || '',
                        file: item.file, favorite: fav, trashed, folder, added: addedAt,
                        quiz: !!item.quiz, quizStamp: String(item.quiz_stamp || ''),
                        summary: summary });
          if (have) updated += 1; else addedCount += 1;
        } catch (e) {
          failed += 1;
        }
        finished += 1;
        // Прогресс: «12 из 40» — видно, что синхронизация идёт, а не зависла
        if (total > 1) note('Downloading lessons: ' + finished + ' of ' + total);
      }
    };
    await Promise.all(Array.from({ length: Math.min(LANES, todo.length) }, lane));
    // Уроки, скачанные с компьютера (у них есть stamp), но исчезнувшие из
    // списка на сервере, убираем в корзину. Добавленные вручную не трогаем.
    let pruned = 0;
    if (list.length) {
      const wanted = new Set(list.map(x => x.key || x.file));
      for (const rec of known.values()) {
        if (!rec.stamp || !rec.file || rec.trashed || wanted.has(rec.key)) continue;
        try { await dbPatch(rec.key, { trashed: true }); pruned += 1; } catch (e) {}
      }
    }
    // Избранное и закладки — из общего marks.json
    await syncMarksFromFile();
    if (addedCount || updated || pruned || metaChanged) {
      await loadLessons();
      const curGone = DATA.key && !lessons.some(x => x.key === DATA.key && !isTrashed(x));
      if (!DATA.key || curGone) {
        if (curGone) clearCurrent();
        const first = lessons.find(x => !isTrashed(x));
        if (first) await openLesson(first.key);
      } else {
        // Текущий урок перезалили — подхватываем новую версию (если не играет)
        const cur = lessons.find(x => x.key === DATA.key);
        if (cur && cur.data !== DATA && !state.playing) await openLesson(DATA.key);
      }
      refreshLessons();
    }
    // Счётчики прослушиваний: забираем общие из GitHub и дописываем свои
    await syncPlays();
    // Описания, которые не ушли в прошлый раз (офлайн/конфликт), досылаем
    await flushPendingSummaries().catch(() => {});
    // Если vault.json на сайте обновили — подхватываем новые ключи
    await refreshVault({}).catch(() => {});
    if (failed) {
      setSyncState('fail');
      note('Lessons not downloaded: ' + failed + ' — tap ⟳ to retry');
    } else {
      setSyncState('done');
      note('From computer: ' + addedCount + ' new, ' + updated + ' updated');
    }
  } catch (e) {
    setSyncState('fail');
    if (manual) note('Sync failed: ' + (e.message || e));
  } finally {
    syncing = false;
  }
}

// --- Счётчики прослушиваний в stats.json ---
// Один файл на все уроки. Пишем редко: при синхронизации и при закрытии плеера.
const STATS = 'stats.json';

function pendingTotal() {
  return Object.keys(playsPending).reduce((n, k) => n + (Number(playsPending[k]) || 0), 0);
}

// С токеном читаем stats.json через API — это свежая версия и её sha;
// статический URL GitHub Pages может отдавать файл до 10 минут устаревшим,
// и запись по нему затёрла бы чужие прослушивания.
async function readStats() {
  if (hasToken() && gh.repo) {
    try {
      const cur = await ghGetFile(STATS);
      if (!cur || !cur.content) return {};
      const data = marksFromBase64(cur.content);
      return data && typeof data.plays === 'object' && data.plays ? data.plays : {};
    } catch (e) {
      return null;   // не смогли прочитать — не перезаписываем чужую статистику
    }
  }
  try {
    const r = await fetchLesson(STATS, '?t=' + Date.now());
    const data = await r.json();
    return data && typeof data.plays === 'object' && data.plays ? data.plays : {};
  } catch (e) {
    return null;   // не смогли прочитать — не перезаписываем чужую статистику
  }
}

// Забирает общие счётчики из GitHub и дописывает прослушивания этого устройства.
async function syncPlays() {
  if (!hasToken()) return;
  if (!gh.repo) ghFromLocation();
  if (!gh.repo) return;
  try {
    const remote = await readStats();
    if (!remote) return;
    plays = mergeStats(remote);
    savePlays();
    if (pendingTotal() > 0) await pushStats();
    refreshLessons();
    updateTitlePlays();
  } catch (e) {
    // Без сети счётчики останутся на телефоне до следующей синхронизации
  }
}

// Слияние облачных счётчиков с местными. Число, которое это устройство уже
// отправило, не прибавляется повторно: к облачному значению добавляются
// только ещё не отправленные прослушивания (playsPending).
function mergeStats(remote) {
  const merged = {};
  const keys = new Set([...Object.keys(remote), ...Object.keys(plays)]);
  keys.forEach(k => {
    const pend = Number(playsPending[k]) || 0;
    const base = Math.max(0, playCount(k) - pend);
    merged[k] = Math.max(Number(remote[k]) || 0, base) + pend;
  });
  return merged;
}

// Отправка счётчиков: при конфликте (другое устройство успело записать)
// перечитываем stats.json и повторяем. С очереди снимаем только то, что
// реально ушло: прослушивания, случившиеся во время запроса, остаются.
async function pushStats() {
  if (!hasToken() || !gh.repo) return false;
  if (pendingTotal() <= 0) return true;
  for (let attempt = 0; attempt < 3; attempt++) {
    const sent = {};
    const base = {};
    Object.keys(playsPending).forEach(k => {
      const n = Number(playsPending[k]) || 0;
      if (n > 0) {
        sent[k] = n;
        base[k] = Math.max(0, playCount(k) - n);
      }
    });
    if (!Object.keys(sent).length) return true;
    const remote = await readStats();
    if (!remote) return false;
    const merged = {};
    const keys = new Set([...Object.keys(remote), ...Object.keys(plays)]);
    keys.forEach(k => {
      const pend = sent[k] || 0;
      merged[k] = Math.max(Number(remote[k]) || 0, base[k] || 0) + pend;
    });
    try {
      await ghPutFile(STATS, new TextEncoder().encode(JSON.stringify({ version: 1, plays: merged }, null, 1)),
        'Plays: updated', true);
      const left = {};
      Object.keys(playsPending).forEach(k => {
        const n = (Number(playsPending[k]) || 0) - (sent[k] || 0);
        if (n > 0) left[k] = n; else delete playsPending[k];
      });
      plays = merged;
      Object.keys(left).forEach(k => {
        plays[k] = (Number(plays[k]) || 0) + left[k];
        playsPending[k] = left[k];
      });
      savePlays();
      return true;
    } catch (e) {
      if (attempt === 2) return false;
    }
  }
  return false;
}

// --- GitHub: токен, пометки избранного и удаление уроков ---
// Токен хранится только в памяти этого браузера (localStorage) и нужен для
// записи пометок в файлы уроков и для удаления уроков из репозитория.
const GH_KEY = 'ss-player:github';
const GH_API = 'https://api.github.com';
let gh = { token: '', repo: '', branch: 'main', dir: 'docs' };

function loadGh() {
  try {
    const saved = JSON.parse(localStorage.getItem(GH_KEY) || '{}');
    if (saved && typeof saved === 'object') {
      gh.token = String(saved.token || '');
      gh.repo = String(saved.repo || '');
      gh.branch = String(saved.branch || 'main');
      // В репозитории файлы лежат в docs/ (Pages отдаёт её как корень сайта)
      gh.dir = 'docs';
    }
  } catch (e) {}
}

function saveGh() {
  try { localStorage.setItem(GH_KEY, JSON.stringify(gh)); } catch (e) {}
}

function hasToken() { return !!gh.token; }

async function ghRequest(method, path, body, keepalive) {
  const res = await fetch(GH_API + path, {
    method,
    cache: 'no-store',
    keepalive: !!keepalive,
    headers: {
      'Accept': 'application/vnd.github+json',
      'Authorization': 'Bearer ' + gh.token,
      'X-GitHub-Api-Version': '2022-11-28',
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  let info = null;
  try { info = await res.json(); } catch (e) {}
  if (!res.ok) {
    const msg = (info && info.message) || ('HTTP ' + res.status);
    throw new Error(res.status === 401 ? 'token rejected'
      : res.status === 403 ? 'no write access (the repo scope is required)'
      : res.status === 404 ? 'file or repository not found'
      : msg);
  }
  return info;
}

// Репозиторий определяем по адресу страницы: <владелец>.github.io/<репозиторий>/...
// Pages отдаёт папку docs/ как корень сайта, поэтому в репозитории файлы
// лежат в docs/, а по URL — в корне. Второй сегмент пути (player.html) —
// это файл, а не папка, поэтому gh.dir всегда 'docs'.
function ghFromLocation() {
  const host = location.hostname;
  const parts = location.pathname.split('/').filter(Boolean);
  if (host.endsWith('.github.io') && parts.length) {
    // user.github.io/player.html — это не репозиторий; не угадываем
    if (/\\.html?$/i.test(parts[0])) return;
    gh.repo = host.split('.')[0] + '/' + parts[0];
    gh.dir = 'docs';
  }
}

function ghPath(name) {
  return (gh.dir ? gh.dir + '/' : '') + name;
}

// Папка, ветка и репозиторий берутся из lessons.json — так настройки
// компьютера и телефона не расходятся (раньше здесь жёстко было 'docs').
function applyManifestConfig(manifest) {
  if (!manifest || typeof manifest !== 'object') return;
  if (typeof manifest.dir === 'string' && manifest.dir) {
    gh.dir = manifest.dir.replace(/^\\/+|\\/+$/g, '');
  }
  if (typeof manifest.repo === 'string' && manifest.repo) gh.repo = manifest.repo;
  if (typeof manifest.branch === 'string' && manifest.branch) gh.branch = manifest.branch;
}

async function ghGetFile(name, keepalive) {
  try {
    return await ghRequest('GET', '/repos/' + gh.repo + '/contents/'
      + encodeURIComponent(ghPath(name)).replace(/%2F/g, '/') + '?ref=' + encodeURIComponent(gh.branch),
      null, keepalive);
  } catch (e) {
    if (String(e.message).indexOf('not found') >= 0) return null;
    throw e;
  }
}

async function ghPutFile(name, bytes, message, keepalive) {
  const cur = await ghGetFile(name, keepalive);
  let bin = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  const body = { message, branch: gh.branch, content: btoa(bin) };
  if (cur && cur.sha) body.sha = cur.sha;
  return await ghRequest('PUT', '/repos/' + gh.repo + '/contents/'
    + encodeURIComponent(ghPath(name)).replace(/%2F/g, '/'), body, keepalive);
}

async function ghDeleteFile(name, message) {
  const cur = await ghGetFile(name);
  if (!cur || !cur.sha) return false;
  await ghRequest('DELETE', '/repos/' + gh.repo + '/contents/'
    + encodeURIComponent(ghPath(name)).replace(/%2F/g, '/'),
    { message, branch: gh.branch, sha: cur.sha });
  return true;
}

// --- Общие пометки (marks.json) ---
// Маленький файл {version, lessons: {ключ: {favorite, marks, n}}}. Пишем его
// вместо перезаписи всего урока: быстрее, дешевле по трафику и не засоряет
// историю репозитория. Старые поля favorite/marks в lesson.json остаются
// запасным источником для совместимости.
function marksFromBase64(content) {
  const bin = atob(String(content || '').replace(/\\s+/g, ''));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return JSON.parse(new TextDecoder().decode(bytes));
}

// Читает marks.json из репозитория (null — файла нет или нет доступа)
async function readMarksRemote() {
  try {
    const cur = await ghGetFile(MARKS);
    if (!cur || !cur.content) return { version: 1, lessons: {} };
    const data = marksFromBase64(cur.content);
    if (!data || typeof data.lessons !== 'object' || !data.lessons) {
      return { version: 1, lessons: {} };
    }
    return data;
  } catch (e) {
    return null;
  }
}

// --- Очередь несохранённых правок (переживает перезагрузку и офлайн) -------
// Пока поле лежит в очереди, серверная версия это поле не перетирает.
// Закладки хранятся диффом по фразам ({индекс: true/false}), поэтому правки
// разных устройств складываются, а не заменяют друг друга целиком.
const OUTBOX_KEY = 'ss-player:outbox';
let outbox = { lessons: {}, summary: {} };

function loadOutbox() {
  outbox = { lessons: {}, summary: {} };
  try {
    const o = JSON.parse(localStorage.getItem(OUTBOX_KEY) || 'null');
    if (o && typeof o === 'object') {
      if (o.lessons && typeof o.lessons === 'object') outbox.lessons = o.lessons;
      if (o.summary && typeof o.summary === 'object') outbox.summary = o.summary;
    }
  } catch (e) { outbox = { lessons: {}, summary: {} }; }
}

function saveOutbox() {
  try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox)); } catch (e) {}
}

// Ставит правку урока в очередь: {favorite?, folder?, marks?: {i: bool}, n?}
function queueLessonPatch(key, patch) {
  if (!key || !patch) return;
  const cur = outbox.lessons[key] || {};
  if (typeof patch.favorite === 'boolean') cur.favorite = patch.favorite;
  if (typeof patch.folder === 'string') cur.folder = patch.folder;
  if (patch.marks && typeof patch.marks === 'object') {
    const n = Number(patch.n) || 0;
    // Урок пересобрали с другим числом фраз — старые диффы не подходят
    if (cur.n !== n) { cur.marks = {}; cur.n = n; }
    Object.keys(patch.marks).forEach(i => { cur.marks[i] = !!patch.marks[i]; });
  }
  outbox.lessons[key] = cur;
  saveOutbox();
}

function outboxLessonCount() { return Object.keys(outbox.lessons).length; }
function outboxSummaryCount() { return Object.keys(outbox.summary).length; }

// Убирает из очереди только то, что реально ушло: пока запрос летел,
// пользователь мог успеть поставить ещё закладку.
function clearSentLesson(key, sent) {
  const cur = outbox.lessons[key];
  if (!cur) return;
  if (typeof sent.favorite === 'boolean' && cur.favorite === sent.favorite) delete cur.favorite;
  if (typeof sent.folder === 'string' && cur.folder === sent.folder) delete cur.folder;
  if (sent.marks) {
    Object.keys(sent.marks).forEach(i => {
      if (cur.marks && cur.marks[i] === sent.marks[i]) delete cur.marks[i];
    });
    if (cur.marks && !Object.keys(cur.marks).length) {
      delete cur.marks;
      if (cur.n === sent.n) delete cur.n;
    }
  }
  if (!Object.keys(cur).length) delete outbox.lessons[key];
  saveOutbox();
}

// Отправляет очередь. Каждая попытка заново читает свежий marks.json через
// API и накладывает правки поверх чужих изменений (только свои поля и свои
// фразы); при конфликте (409) повторяем. Запуски идут строго по очереди.
async function runOutboxPush() {
  if (!hasToken() || !gh.repo) return false;
  for (const key of Object.keys(outbox.lessons)) {
    const pending = outbox.lessons[key];
    if (!pending) continue;
    const sent = JSON.parse(JSON.stringify(pending));
    let ok = false;
    for (let attempt = 0; attempt < 3; attempt++) {
      const data = await readMarksRemote();
      if (!data) break;
      const entry = data.lessons[key] && typeof data.lessons[key] === 'object'
        ? data.lessons[key] : {};
      if (typeof sent.favorite === 'boolean') entry.favorite = sent.favorite;
      if (typeof sent.folder === 'string') entry.folder = sent.folder;
      if (sent.marks && sent.n) {
        const n = Number(sent.n) || 0;
        let arr = (Array.isArray(entry.marks) && Number(entry.n) === n)
          ? entry.marks.map(Boolean) : [];
        while (arr.length < n) arr.push(false);
        arr.length = n;
        Object.keys(sent.marks).forEach(i => {
          const k = Number(i);
          if (Number.isInteger(k) && k >= 0 && k < n) arr[k] = !!sent.marks[i];
        });
        entry.marks = arr;
        entry.n = n;
      }
      data.lessons[key] = entry;
      try {
        await ghPutFile(MARKS, new TextEncoder().encode(JSON.stringify(data, null, 1)),
          'Marks: ' + key);
        ok = true;
        break;
      } catch (e) {
        if (attempt === 2) break;
      }
    }
    if (ok) clearSentLesson(key, sent);
  }
  return !Object.keys(outbox.lessons).length;
}

let outboxChain = Promise.resolve();
function flushOutbox() {
  const run = outboxChain.then(runOutboxPush, runOutboxPush);
  outboxChain = run.catch(() => {});
  return run;
}

// Краткое описание урока (summary) сохраняется в записи lessons.json —
// так его видят все устройства без перезаписи файла урока. Очередь на
// диске: если связи нет, описание уйдёт при следующей синхронизации.
async function pushLessonSummary(key, summary) {
  const sm = String(summary || '').replace(/\\s+/g, ' ').trim();
  if (!sm) return false;
  outbox.summary[key] = sm;
  saveOutbox();
  if (!hasToken() || !gh.repo) {
    note('Saved on this device. To keep it on all devices, add a token in settings.');
    return false;
  }
  const ok = await flushSummary(key, false);
  return ok;
}

// Одна запись в lessons.json с повтором: при конфликте (файл успели изменить
// с другого устройства или из десктопа) перечитываем манифест заново.
async function flushSummary(key, quiet) {
  const sm = outbox.summary[key];
  if (!sm) return true;
  if (!hasToken() || !gh.repo) return false;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const manifest = await ghReadManifest();
      if (!manifest || !Array.isArray(manifest.lessons)) {
        if (!quiet) note('Saved on this device, but not written to GitHub');
        return false;
      }
      const entry = manifest.lessons.find(x => x && (x.key || x.file) === key);
      if (!entry) {
        if (!quiet) note('Saved on this device, but not written to GitHub');
        return false;
      }
      if (String(entry.summary || '').trim() === sm) {
        delete outbox.summary[key];
        saveOutbox();
        if (!quiet) note('Summary saved');
        return true;
      }
      entry.summary = sm;
      await ghPutFile(MANIFEST, new TextEncoder().encode(JSON.stringify(manifest, null, 1)),
        'Summary: ' + key);
      delete outbox.summary[key];
      saveOutbox();
      if (!quiet) note('Summary saved');
      return true;
    } catch (e) {
      if (attempt === 2) {
        if (!quiet) note('Saved on this device, but not written to GitHub: ' + (e.message || e));
        return false;
      }
    }
  }
  return false;
}

async function flushPendingSummaries() {
  if (!hasToken() || !gh.repo) return false;
  let ok = true;
  for (const key of Object.keys(outbox.summary)) {
    if (!(await flushSummary(key, true))) ok = false;
  }
  return ok;
}

// Читает marks.json с сайта (без токена): нужен для синхронизации пометок.
async function readMarksFile() {
  try {
    const r = await fetchLesson(MARKS, '?t=' + Date.now());
    const data = await r.json();
    if (!data || typeof data.lessons !== 'object' || !data.lessons) {
      return { version: 1, lessons: {} };
    }
    return data;
  } catch (e) {
    return null;
  }
}

// Свежая версия marks.json: с токеном — через API (статический URL GitHub
// Pages может отдавать файл до 10 минут устаревшим), без токена — с сайта.
async function pullMarksData() {
  if (hasToken() && gh.repo) {
    const fresh = await readMarksRemote();
    if (fresh) return fresh;
  }
  return await readMarksFile();
}

// Досылает свои правки и забирает чужие пометки, папки и избранное.
// Локальные правки, ещё не ушедшие в GitHub (очередь), не перетираем.
async function syncMarksFromFile() {
  if (hasToken() && gh.repo) {
    await flushOutbox();
    await pushFolders();
  }
  const remote = await pullMarksData();
  if (!remote) return 0;
  const known = new Map((await dbAll()).map(x => [x.key, x]));
  let changed = 0;
  // Список папок: объединение с облаком, удаления не воскресают
  const mergedF = mergeFolders(folders, foldersDeleted, remote.folders, remote.folders_deleted);
  if (applyFolders(mergedF)) changed += 1;
  // Уроки удалённых папок освобождаем (правки в очереди не трогаем)
  changed += await clearRemovedFolders(Array.from(known.values()));
  for (const key of Object.keys(remote.lessons || {})) {
    const entry = remote.lessons[key] || {};
    const item = known.get(key);
    if (!item) continue;
    const pend = outbox.lessons[key] || {};
    const patch = {};
    if (typeof entry.favorite === 'boolean' && typeof pend.favorite !== 'boolean'
        && !!item.favorite !== entry.favorite) {
      patch.favorite = entry.favorite;
    }
    // Папка урока: не трогаем, пока своя правка не ушла; чужую неизвестную
    // папку не стираем — её список может прийти чуть позже
    if (typeof entry.folder === 'string' && typeof pend.folder !== 'string') {
      let want = null;
      if (!entry.folder) want = '';
      else if (folderById(entry.folder)) want = entry.folder;
      else if (foldersDeleted[entry.folder]) want = '';
      if (want !== null && (item.folder || '') !== want) patch.folder = want;
    }
    if (Array.isArray(entry.marks) && entry.marks.length && !pend.marks) {
      const count = item.data && Array.isArray(item.data.phrases) ? item.data.phrases.length : 0;
      const fits = entry.n == null || Number(entry.n) === count;
      const local = item.data && Array.isArray(item.data.marks) ? item.data.marks : [];
      const same = fits && local.length === entry.marks.length
        && entry.marks.every((v, i) => !!v === !!local[i]);
      if (fits && !same) patch.marks = entry.marks.map(Boolean);
    }
    if (Object.keys(patch).length) {
      await dbPatch(key, patch);
      changed += 1;
    }
  }
  if (changed) {
    await loadLessons();
    refreshLessons();
    if (DATA.key) {
      // DATA указывает на старый объект после перечитывания IndexedDB
      const cur = lessons.find(x => x.key === DATA.key);
      if (cur && cur.data) DATA = cur.data;
      loadMarks();
      render();
    }
  }
  return changed;
}

// Пометка избранного — только в marks.json, без перезаписи урока.
// Ставится в очередь: уйдёт сразу или при следующей синхронизации.
async function pushFavorite(key, value) {
  queueLessonPatch(key, { favorite: !!value });
  if (!hasToken() || !gh.repo) {
    note('Saved on this device. To keep it on all devices, add a token in settings.');
    return;
  }
  try {
    const ok = await flushOutbox();
    const sent = ok && !outbox.lessons[key];
    note(sent
      ? (value ? 'Lesson "' + key + '" added to favorites'
        : 'Lesson "' + key + '" removed from favorites')
      : 'Saved on this device, but not written to GitHub');
  } catch (e) {
    note('Saved on this device, but not written to GitHub: ' + (e.message || e));
  }
}

// Читает lessons.json из репозитория (null — файла нет)
async function ghReadManifest() {
  const cur = await ghGetFile(MANIFEST);
  if (!cur || !cur.content) return null;
  const bin = atob(cur.content.replace(/[ \\t\\r\\n]/g, ''));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const data = JSON.parse(new TextDecoder().decode(bytes));
  applyManifestConfig(data);
  return data;
}

async function ghDeleteLesson(item) {
  if (!hasToken()) throw new Error('no token');
  if (!gh.repo) ghFromLocation();
  if (!gh.repo) throw new Error('could not detect the repository');
  // Имя файла: из записи урока, а если её нет — из манифеста по ключу
  let file = item.file;
  let manifest = null;
  try { manifest = await ghReadManifest(); } catch (e) { manifest = null; }
  if (!file && manifest && Array.isArray(manifest.lessons)) {
    const entry = manifest.lessons.find(x => (x.key || x.file) === item.key);
    if (entry) file = entry.file;
  }
  if (!file) throw new Error('the lesson file is not in the repository list');
  const removed = await ghDeleteFile(file, 'Lesson deleted: ' + item.key);
  if (!removed) throw new Error('file "' + file + '" not found in the repository');
  // Убираем урок из списка lessons.json, чтобы он не вернулся при синхронизации
  try {
    if (manifest && Array.isArray(manifest.lessons)) {
      manifest.lessons = manifest.lessons.filter(x => (x.key || x.file) !== item.key);
      await ghPutFile(MANIFEST, new TextEncoder().encode(JSON.stringify(manifest, null, 1)),
        'Lessons: deleted ' + item.key);
    }
  } catch (e) {
    // Манифест не обновился — урок всё равно удалён из плеера
  }
}

// --- События ---
// Фраза закончилась: пауза после каждого повтора, затем следующий повтор
// или следующая фраза. Схема: (фраза → пауза) × повторы → следующая фраза.
let lastPhraseEndAt = -1e9;
function onPhraseEnd() {
  if (backgroundMode || continuousMode) return;
  // Конец фразы ловят сразу три механизма (timeupdate, rAF и таймер).
  // Без этой защиты запоздавшее событие могло вызвать переход дважды.
  const now = performance.now();
  if (now - lastPhraseEndAt < 100) return;
  lastPhraseEndAt = now;
  // Фраза прослушана до конца — отмечаем её для зачёта урока.
  // В режиме ознакомления прослушивания не засчитываются.
  if (!state.preview) markHeard(state.i);
  // Режим ознакомления: пауза 50% длины фрагмента, если есть что играть дальше
  if (state.preview) {
    if (!previewHasNext()) { stop(); return; }
    startPause(50);
    return;
  }
  if (isClean() && state.pause > 0) { startPause(); return; }
  afterPause();
}

// Есть ли в ознакомлении следующий шаг: повтор по петле или следующая фраза
function previewHasNext() {
  if (state.loop) return true;
  return firstPlayable(state.i + 1) >= 0;
}

// Пауза закончилась (или её нет): повторяем фразу или идём дальше.
function afterPause() {
  // Повторы — только в обычном режиме (в ознакомлении их нет)
  if (!state.preview && isClean() && state.rep + 1 < state.repeats) {
    state.rep += 1;
    playPhrase();
    return;
  }
  // Петля: фраза повторяется бесконечно, пока её не выключат (и в ознакомлении)
  if (state.loop) {
    state.rep = 0;
    playPhrase();
    return;
  }
  // Режим ознакомления: без пауз, сразу следующая фраза
  if (state.preview) {
    if (state.i < DATA.phrases.length - 1) {
      const n = firstPlayable(state.i + 1);
      if (n >= 0) {
        state.i = n;
        state.rep = 0;
        savePos();
        updateMediaPosition();
        render();
        playCurrent();
        return;
      }
    }
    stop();
    return;
  }
  if (state.auto && state.i < DATA.phrases.length - 1) {
    const n = firstPlayable(state.i + 1);
    if (n >= 0) {
      state.i = n;
      state.rep = 0;
      savePos();
      updateMediaPosition();
      render();
      playCurrent();
      return;
    }
  }
  // Дальше фраз нет (последняя фраза, все повторы и последняя пауза позади) —
  // урок доигран, засчитываем и показываем попап
  if (firstPlayable(state.i + 1) < 0) finishLesson();
  stop();
}

audio.addEventListener('timeupdate', () => {
  if (backgroundMode || continuousMode) return;
  updateStatus();
  if (!state.playing || state.phase !== 'speech') return;
  // Таймер — основной переход, это страховка притормозившего браузера.
  // Запас 0.02 с — чтобы не проскочить конец фразы между событиями timeupdate
  if (audio.currentTime >= phraseEndTime() - 0.02) onPhraseEnd();
});

// Аудио не загрузилось или не декодировалось — говорим об этом, а не молчим
audio.addEventListener('error', () => {
  if (!audio.currentSrc) return;  // src уже убрали при закрытии урока
  clearPhraseTimer();
  setPlaying(false);
  updateStatus();
  stPhrase.textContent = 'Audio error';
});

// Во время паузы звук играет тихий участок в конце урока. Если он закончился
// раньше паузы — возвращаемся в его начало, чтобы воспроизведение не встало.
audio.addEventListener('ended', () => {
  if (state.playing && state.phase === 'pause') {
    try { audio.currentTime = silenceAt(); } catch (e) {}
    audio.play().catch(() => {});
    return;
  }
  // Запасной режим играет чистый звук подряд до конца файла — это конец урока
  if (continuousMode) finishLesson();
  setPlaying(false);
  updateStatus();
});

// Пауза между фразами: ждём её окончания и продолжаем со следующей фразы.
// setTimeout, а не requestAnimationFrame: при заблокированном экране кадры
// не рисуются, и на rAF урок замирал бы на паузе.
function pauseTick() {
  if (backgroundMode || continuousMode) {
    setTimeout(pauseTick, 500);
    return;
  }
  if (state.playing && state.phase === 'pause') {
    updateStatus();
    if (performance.now() >= state.pauseUntil) {
      state.phase = 'speech';
      afterPause();
    }
  }
  setTimeout(pauseTick, 50);
}
setTimeout(pauseTick, 50);

// Полоса и время двигаются плавно, но не чаще ~16 раз в секунду:
// каждый кадр перерисовывать незачем, а на телефоне это экономит батарею.
let lastDraw = 0;
function smoothTick(ts) {
  if (!backgroundMode && !continuousMode && state.playing && state.phase === 'speech' && ts - lastDraw > 60) {
    lastDraw = ts;
    updateStatus();
  }
  requestAnimationFrame(smoothTick);
}
requestAnimationFrame(smoothTick);

audio.addEventListener('loadedmetadata', updateStatus);

// Play: тап — пауза/продолжить, долгое нажатие — режим ознакомления.
// Долгое нажатие не должно превращаться в обычный клик, поэтому после него
// следующий click игнорируется.
let playHoldTimer = null;
let playHeld = false;
function clearPlayHold() {
  if (playHoldTimer !== null) { clearTimeout(playHoldTimer); playHoldTimer = null; }
}
playBtn.addEventListener('pointerdown', () => {
  playHeld = false;
  clearPlayHold();
  playHoldTimer = setTimeout(() => {
    playHoldTimer = null;
    playHeld = true;
    state.preview = !state.preview;
    render();
    // Включили ознакомление из остановленного состояния — начинаем играть
    if (state.preview && !state.playing) playCurrent();
  }, 500);
});
playBtn.addEventListener('pointerup', clearPlayHold);
playBtn.addEventListener('pointercancel', clearPlayHold);
playBtn.addEventListener('contextmenu', e => e.preventDefault());
playBtn.addEventListener('click', () => {
  if (playHeld) { playHeld = false; return; }
  if (state.playing) stop(); else playCurrent();
});
document.getElementById('done-card').addEventListener('click', e => {
  if (e.target.closest('button')) return;
  hideDonePopup();
});
document.getElementById('done-close').addEventListener('click', e => {
  e.stopPropagation();
  hideDonePopup();
});
document.getElementById('done-practice').addEventListener('click', e => {
  e.stopPropagation();
  openPractice();
});
// Esc закрывает верхний открытый слой: практику, попап, настройки, закладки, уроки
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  if (practice.open) { closePractice(); return; }
  const pop = document.getElementById('done-pop');
  if (pop && !pop.hidden) { hideDonePopup(); return; }
  if (lookupSheet.classList.contains('shown')) { closeLookup(); return; }
  if (explainSheet.classList.contains('shown')) { closeExplain(); return; }
  if (previewSheet.classList.contains('shown')) { closePreview(); return; }
  const ms = document.getElementById('marks-sheet');
  if (ms && ms.classList.contains('shown')) { closeMarks(); return; }
  if (settingsSheet.classList.contains('shown')) { closeSettings(); return; }
  if (sheet.classList.contains('shown')) { closeSheet(); }
});
document.getElementById('prev').addEventListener('click', () => go(-1));
document.getElementById('next').addEventListener('click', () => go(1));
document.getElementById('slower').addEventListener('click', () => {
  const k = SPEEDS.indexOf(state.speed);
  if (k > 0) { state.speed = SPEEDS[k - 1]; render(); }
});
document.getElementById('faster').addEventListener('click', () => {
  const k = SPEEDS.indexOf(state.speed);
  if (k >= 0 && k < SPEEDS.length - 1) { state.speed = SPEEDS[k + 1]; render(); }
});
document.getElementById('smaller').addEventListener('click', () => {
  if (state.size > 0) { state.size -= 1; render(); }
});
document.getElementById('bigger').addEventListener('click', () => {
  if (state.size < SIZES.length - 1) { state.size += 1; render(); }
});
// Повторы: 1 — режим прослушивания (фразы подряд, без повторов)
document.getElementById('rep-less').addEventListener('click', () => {
  if (state.repeats > 1) { state.repeats -= 1; render(); }
});
document.getElementById('rep-more').addEventListener('click', () => {
  if (state.repeats < 10) { state.repeats += 1; render(); }
});
// Пауза после фразы, % от её длины; 0 — без паузы
document.getElementById('pause-less').addEventListener('click', () => {
  if (state.pause > 0) { state.pause = Math.max(0, state.pause - 10); render(); }
});
document.getElementById('pause-more').addEventListener('click', () => {
  if (state.pause < 300) { state.pause = Math.min(300, state.pause + 10); render(); }
});
document.querySelectorAll('.track').forEach(b => {
  b.addEventListener('click', () => {
    const k = b.dataset.track;
    if (!k) return;  // петля и звёздочка избранного обрабатываются отдельно
    state.tracks[k] = !state.tracks[k];
    render();
  });
});
// Глазик: скрыть или показать текст фразы
eyeBtn.addEventListener('click', () => {
  state.hidden = !state.hidden;
  render();
});
// Петля: зациклить текущую фразу
loopBtn.addEventListener('click', () => {
  state.loop = !state.loop;
  render();
});
// Шестерёнка открывает шторку настроек
document.getElementById('gear').addEventListener('click', () => openSettings());

// Двойной тап по английскому тексту — закладка фразы.
// Одиночный тап ничего не делает: случайное касание не ставит закладку.
// Выделение слова — долгим нажатием (см. pointerdown), оно тапом не считается.
let markTapTimer = null;
phraseEl.addEventListener('click', () => {
  if (suppressPhraseClick) { suppressPhraseClick = false; return; }
  if (!DATA.key) return;
  if (phraseHeld) { phraseHeld = false; return; }
  if (phraseHasSelection()) return;
  // В концентрации закладку ставит двойной тап из focusTap* (с откликом)
  if (document.body.classList.contains('focus')) return;
  if (markTapTimer) {
    clearTimeout(markTapTimer);
    markTapTimer = null;
    toggleMark(state.i);
    return;
  }
  markTapTimer = setTimeout(() => { markTapTimer = null; }, 280);
});
phraseEl.addEventListener('keydown', e => {
  if (e.key === 'Enter') {
    e.preventDefault();
    if (DATA.key) toggleMark(state.i);
  }
});
document.getElementById('marks-lesson').addEventListener('click', () => openMarks('lesson'));
document.getElementById('marks-all').addEventListener('click', () => openMarks('all'));
document.getElementById('marks-download').addEventListener('click', downloadMarks);
marksSheet.addEventListener('click', e => { if (e.target === marksSheet) closeMarks(); });

// Меню действий и ввод имени папки: закрываются фоном, ручкой и свайпом вниз
menuSheet.addEventListener('click', e => { if (e.target === menuSheet) closeMenuSheet(); });
sheetDrag(menuSheet, menuSheet.querySelector('.sheet-body'),
  document.getElementById('menu-grab'), closeMenuSheet);
previewSheet.addEventListener('click', e => { if (e.target === previewSheet) closePreview(); });
sheetDrag(previewSheet, previewSheet.querySelector('.sheet-body'),
  document.getElementById('preview-grab'), closePreview);
promptSheet.addEventListener('click', e => { if (e.target === promptSheet) closePrompt(); });
sheetDrag(promptSheet, promptSheet.querySelector('.sheet-body'),
  document.getElementById('prompt-grab'), closePrompt);
document.getElementById('prompt-ok').addEventListener('click', submitPrompt);
document.getElementById('prompt-cancel').addEventListener('click', closePrompt);
document.getElementById('prompt-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); submitPrompt(); }
});

// Название: одинарный тап — список уроков (повторный — закрыть),
// двойной — в начало урока
let tapTimer = null;
// Слушаем всю строку шапки: тап по счётчику тоже открывает список уроков
titleLine.addEventListener('click', () => {
  if (tapTimer) {
    clearTimeout(tapTimer);
    tapTimer = null;
    toStart();
    return;
  }
  tapTimer = setTimeout(() => {
    tapTimer = null;
    if (sheet.classList.contains('shown')) closeSheet(); else openSheet();
  }, 260);
});

sheet.addEventListener('click', e => { if (e.target === sheet) closeSheet(); });
document.getElementById('add').addEventListener('click', () => fileInput.click());
document.getElementById('sync').addEventListener('click', () => syncFromManifest(true));
document.getElementById('trash-kill-all').addEventListener('click', killAllTrashed);

// Сортировка: по времени добавления → по прослушиваниям → по времени добавления
document.getElementById('sort-btn').addEventListener('click', () => {
  sortMode = sortMode === 'added' ? 'plays' : 'added';
  refreshLessons();
});

// Только избранные
document.getElementById('fav-filter').addEventListener('click', () => {
  if (!lessons.some(x => !isTrashed(x) && isFav(x))) return;
  favOnly = !favOnly;
  refreshLessons();
});

// Корзина: открыть/закрыть список удалённых уроков
document.getElementById('trash-open').addEventListener('click', () => {
  if (trashMode) { switchToLessons(); return; }
  if (!lessons.some(isTrashed)) {
    note('Bin is empty');
    return;
  }
  switchToBin();
});

// Practice: запись ответа, проверка и ключи
document.getElementById('practice-back').addEventListener('click', closePractice);
document.getElementById('practice-done').addEventListener('click', closePractice);
document.getElementById('practice-restart').addEventListener('click', restartPractice);
document.getElementById('practice-weak').addEventListener('click', retryWeakPractice);
document.getElementById('practice-record').addEventListener('click', () => {
  if (practice.recording) stopPracticeRecording(false);
  else startPracticeRecording();
});
document.getElementById('practice-pause').addEventListener('click', togglePracticePause);
document.getElementById('practice-check').addEventListener('click', checkPracticeAnswer);
// Повтор аудио вопроса — тапом по самому тексту вопроса
const practiceQText = document.getElementById('practice-qtext');
practiceQText.addEventListener('click', () => {
  if (Date.now() - practice.swipedAt < 400) return;
  playQuestion();
});
practiceQText.addEventListener('keydown', e => {
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); playQuestion(); }
});
// Ответ текстом: переключатель и проверка без распознавания речи
document.getElementById('practice-mode-toggle').addEventListener('click', () => {
  setPracticeTextMode(!practice.textMode);
});
let practiceDraftTimer = null;
document.getElementById('practice-text').addEventListener('input', e => {
  practice.drafts[practice.order[practice.index]] = e.target.value;
  clearTimeout(practiceDraftTimer);
  practiceDraftTimer = setTimeout(savePracticeSession, 500);
});
document.getElementById('practice-text-check').addEventListener('click', checkPracticeText);

// Свайпы влево/вправо по экрану практики листают вопросы в любом состоянии:
// с итога назад — последний вопрос, с итога вперёд — первый.
(function attachPracticeSwipe() {
  const zone = document.getElementById('practice-body');
  let sx = 0, sy = 0, active = false, axis = null;
  zone.addEventListener('pointerdown', e => {
    if (!practice.open) return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    if (e.target.closest('textarea, input, a, audio, .practice-player, .practice-track')) return;
    const p = uiPt(e.clientX, e.clientY);
    sx = p.x; sy = p.y; active = true; axis = null;
  });
  zone.addEventListener('pointermove', e => {
    if (!active) return;
    const p = uiPt(e.clientX, e.clientY);
    const dx = p.x - sx, dy = p.y - sy;
    if (!axis) {
      if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
      axis = Math.abs(dx) > Math.abs(dy) * 1.2 ? 'x' : 'y';
      if (axis === 'x') { try { zone.setPointerCapture(e.pointerId); } catch (err) {} }
    }
  });
  zone.addEventListener('pointerup', e => {
    if (!active) return;
    const p = uiPt(e.clientX, e.clientY);
    const dx = p.x - sx, dy = p.y - sy;
    const wasX = axis === 'x';
    active = false;
    axis = null;
    if (!wasX) return;
    if (Math.abs(dx) < 56 || Math.abs(dx) < Math.abs(dy)) return;
    practice.swipedAt = Date.now();
    const onSummary = !document.getElementById('practice-summary').hidden;
    if (onSummary) {
      leavePracticeSummary(dx < 0 ? 0 : practice.order[practice.order.length - 1]);
      return;
    }
    if (dx < 0) nextPracticeQuestion();
    else prevPracticeQuestion();
  });
  zone.addEventListener('pointercancel', () => { active = false; axis = null; });
  // Свайп по кнопке не должен превращаться в её нажатие
  zone.addEventListener('click', e => {
    if (Date.now() - practice.swipedAt < 400) {
      e.stopPropagation();
      e.preventDefault();
    }
  }, true);
})();

// Экран погас или приложение ушло в фон — останавливаем запись,
// но не выбрасываем уже сказанное: оно попадёт в плеер и на проверку.
document.addEventListener('visibilitychange', () => {
  if (document.hidden && practice.open && practice.recording) {
    stopPracticeRecording(false);
  }
});

// Клавиатура на телефоне: поле ответа и Check answer не должны оказаться под ней
const practiceTextEl = document.getElementById('practice-text');
function keepPracticeInputVisible() {
  setTimeout(() => {
    try { practiceTextEl.scrollIntoView({ block: 'center' }); } catch (e) {}
  }, 250);
}
practiceTextEl.addEventListener('focus', keepPracticeInputVisible);
if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', () => {
    if (document.activeElement === practiceTextEl) keepPracticeInputVisible();
  });
}

document.getElementById('practice-soft').addEventListener('click', () => {
  try { localStorage.setItem(PRACTICE_MODE_STORE, 'soft'); } catch (e) {}
  paintPracticeMode();
});
document.getElementById('practice-strict').addEventListener('click', () => {
  try { localStorage.setItem(PRACTICE_MODE_STORE, 'strict'); } catch (e) {}
  paintPracticeMode();
});
refreshAiKeysUI();

// --- vault.json: все токены из десктопа под одним мастер-паролем -----------
// Десктоп шифрует ключи (PBKDF2-SHA256 + AES-256-GCM) и кладёт vault.json
// рядом с плеером. На новом устройстве мастер-пароль вводится один раз;
// дальше ключи подставляются сами и обновляются, когда vault.json изменился.
const VAULT = 'vault.json';
const VAULT_PASS_KEY = 'ss-player:vault-pass';
const VAULT_SEEN_KEY = 'ss-player:vault-seen';
const VAULT_ITER = 250000;
let vaultInfo = null;
let vaultPrompted = false;

function vaultB64(s) {
  const bin = atob(String(s || ''));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function vaultFingerprint(v) {
  return String(v.iter || VAULT_ITER) + ':' + String(v.salt || '') + ':' + String(v.iv || '');
}

function loadVaultPass() {
  try { return localStorage.getItem(VAULT_PASS_KEY) || ''; } catch (e) { return ''; }
}

function saveVaultPass(p) {
  try {
    if (p) localStorage.setItem(VAULT_PASS_KEY, p);
    else localStorage.removeItem(VAULT_PASS_KEY);
  } catch (e) {}
}

function vaultSeen() {
  try { return localStorage.getItem(VAULT_SEEN_KEY) || ''; } catch (e) { return ''; }
}

function setVaultSeen(s) {
  try {
    if (s) localStorage.setItem(VAULT_SEEN_KEY, s);
    else localStorage.removeItem(VAULT_SEEN_KEY);
  } catch (e) {}
}

async function decryptVault(vault, pass) {
  if (!window.crypto || !crypto.subtle) throw new Error('WebCrypto is not available');
  const salt = vaultB64(vault.salt);
  const iv = vaultB64(vault.iv);
  const data = vaultB64(vault.data);
  const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(pass),
    'PBKDF2', false, ['deriveKey']);
  const key = await crypto.subtle.deriveKey(
    { name: 'PBKDF2', salt: salt, iterations: Number(vault.iter) || VAULT_ITER, hash: 'SHA-256' },
    base, { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
  const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: iv }, key, data);
  return JSON.parse(new TextDecoder().decode(plain));
}

function refreshVaultUI(state, msg) {
  const status = document.getElementById('vault-status');
  if (!status) return;
  const labels = {
    none: 'vault.json not found — create it on your computer (Tokens → Save)',
    unlocked: 'Tokens (GitHub, DeepSeek, Groq) are taken from vault.json',
    locked: 'Enter the master password once — all tokens fill in automatically',
  };
  if (msg) { status.textContent = msg; return; }
  if (state && labels[state]) { status.textContent = labels[state]; return; }
  if (vaultInfo) status.textContent = labels.locked;
}

function applyVaultKeys(keys) {
  const k = keys || {};
  if (typeof k.github === 'string' && k.github) {
    gh.token = k.github;
    if (!gh.repo && k.github_repo) gh.repo = String(k.github_repo);
    if (k.github_branch) gh.branch = String(k.github_branch);
    if (k.github_dir) gh.dir = String(k.github_dir);
    saveGh();
  }
  try {
    if (typeof k.deepseek === 'string' && k.deepseek) localStorage.setItem(DEEPSEEK_KEY_STORE, k.deepseek);
    if (typeof k.groq === 'string' && k.groq) localStorage.setItem(GROQ_KEY_STORE, k.groq);
  } catch (e) {}
  refreshAiKeysUI();
  refreshVaultUI('unlocked');
}

async function vaultApply(vault, pass, silent) {
  try {
    const keys = await decryptVault(vault, pass);
    saveVaultPass(pass);
    applyVaultKeys(keys);
    setVaultSeen(vaultFingerprint(vault));
    return true;
  } catch (e) {
    // Сохранённый пароль перестал подходить (сменили на компьютере)
    if (loadVaultPass() === pass) saveVaultPass('');
    if (!silent) note('Wrong master password');
    return false;
  }
}

function promptVaultPass() {
  if (!vaultInfo) return;
  openFolderPrompt('Master password (vault.json)', '', pass => {
    const vault = vaultInfo;
    if (!vault || !pass) return;
    vaultApply(vault, pass, false).then(ok => {
      if (ok) {
        note('Tokens unlocked from vault');
      } else {
        refreshVaultUI('locked', 'Wrong master password — check it in the desktop app (Tokens)');
      }
    });
  });
  const input = document.getElementById('prompt-input');
  input.type = 'password';
  input.maxLength = 128;
}

// Забирает vault.json. Если он тот же и ключи на месте — ничего не делает;
// если пришёл новый и пароль уже вводили — расшифровывает сама; если пароля
// ещё нет — один раз спрашивает (или по кнопке Unlock).
async function refreshVault(opts) {
  const o = opts || {};
  let vault = null;
  let notFound = false;
  try {
    const r = await fetchLesson(VAULT, '?t=' + Date.now());
    vault = await r.json();
  } catch (e) {
    vault = null;
    notFound = String((e && e.message) || '').indexOf('404') >= 0;
  }
  if (!vault || typeof vault !== 'object' || !vault.salt || !vault.iv || !vault.data) {
    if (!vaultInfo && notFound) refreshVaultUI('none');
    return false;
  }
  vaultInfo = vault;
  const fp = vaultFingerprint(vault);
  const saved = loadVaultPass();
  const keys = aiKeys();
  const needKeys = !gh.token || !keys.groq || !keys.deepseek;
  const changed = fp !== vaultSeen();
  if (!changed && !needKeys) { refreshVaultUI('unlocked'); return true; }
  if (saved) {
    if (await vaultApply(vault, saved, true)) return true;
  }
  refreshVaultUI('locked');
  if (o.prompt || (changed && needKeys && !vaultPrompted)) {
    vaultPrompted = true;
    promptVaultPass();
  }
  return false;
}

document.getElementById('vault-unlock').addEventListener('click', () => {
  refreshVault({ prompt: true }).catch(() => {});
});
document.getElementById('vault-forget').addEventListener('click', () => {
  saveVaultPass('');
  setVaultSeen('');
  refreshVaultUI('locked', 'Master password forgotten on this device');
  note('Master password forgotten on this device');
});

// Версия плеера: отпечаток сборки из <meta name="ss-build">.
// Сравниваем со свежим player.html с сервера — так видно, что вышла новая сборка.
const BUILD = (document.querySelector('meta[name="ss-build"]') || {}).content || '';
const APP_VER = document.getElementById('app-ver');
const APP_STATUS = document.getElementById('app-status');
const APP_BTN = document.getElementById('app-update');
const APP_REMOTE = document.getElementById('app-remote');
const APP_REMOTE_VER = document.getElementById('app-remote-ver');
if (APP_VER) APP_VER.textContent = BUILD || 'dev';

function appStatus(text) {
  if (APP_STATUS) APP_STATUS.textContent = text;
}

async function appCheck() {
  if (!BUILD) { appStatus('This copy is not from GitHub Pages — nothing to compare'); return; }
  appStatus('Checking…');
  APP_BTN.disabled = true;
  try {
    const res = await fetch('player.html?check=' + Date.now(), { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const text = await res.text();
    const m = text.match(/<meta name="ss-build" content="([^"]+)"/);
    const remote = m ? m[1] : '';
    if (!remote) { appStatus('Could not read the version on the server'); return; }
    // Показываем обе версии, чтобы было видно, обновилось ли
    if (APP_REMOTE_VER) APP_REMOTE_VER.textContent = remote;
    if (APP_REMOTE) APP_REMOTE.hidden = false;
    if (remote === BUILD) { appStatus('Up to date: ' + BUILD); return; }
    appStatus('New version ' + remote + ' — updating…');
    // Сносим кэш Service Worker и перезагружаем страницу с обходом кэша
    if ('caches' in window) {
      const keys = await caches.keys();
      await Promise.all(keys.map(k => caches.delete(k)));
    }
    if ('serviceWorker' in navigator) {
      const regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map(r => r.update().catch(() => {})));
    }
    const url = new URL(location.href);
    url.searchParams.set('v', remote);
    location.replace(url.toString());
  } catch (e) {
    appStatus('Update failed: ' + (e.message || e));
  } finally {
    APP_BTN.disabled = false;
  }
}

APP_BTN.addEventListener('click', appCheck);

// Тихое автообновление при открытии: если на сервере новая сборка — снимаем
// кэш и перезагружаемся сами, без кнопки в десктопе. Защита от цикла:
// одну и ту же версию в рамках сессии пробуем поставить только один раз.
async function autoUpdateCheck() {
  if (!BUILD) return;   // локальный файл или копия без отпечатка сборки
  let remote = '';
  try {
    const res = await fetch('player.html?check=' + Date.now(), { cache: 'no-store' });
    if (!res.ok) return;
    const text = await res.text();
    const m = text.match(/<meta name="ss-build" content="([^"]+)"/);
    remote = m ? m[1] : '';
  } catch (e) { return; }
  if (!remote || remote === BUILD) return;
  // Мы уже перезагружались на эту версию, но сервер всё ещё отдаёт старую
  // сборку (кэш GitHub Pages). Второй раз не перезагружаемся — иначе цикл.
  // Следующее открытие плеера попробует снова.
  try {
    if (new URL(location.href).searchParams.get('v') === remote) return;
  } catch (e) {}
  try {
    if ('caches' in window) {
      const keys = await caches.keys();
      await Promise.all(keys.map(k => caches.delete(k)));
    }
    if ('serviceWorker' in navigator) {
      const regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map(r => r.update().catch(() => {})));
    }
  } catch (e) {}
  const url = new URL(location.href);
  url.searchParams.set('v', remote);
  location.replace(url.toString());
}

fileInput.addEventListener('change', () => {
  const files = Array.from(fileInput.files || []);
  fileInput.value = '';
  if (files.length) importFiles(files);
});

// Экран не гаснет, пока идёт занятие
let wakeLock = null;
async function keepAwake() {
  try {
    if ('wakeLock' in navigator && !wakeLock) {
      wakeLock = await navigator.wakeLock.request('screen');
      wakeLock.addEventListener('release', () => { wakeLock = null; });
    }
  } catch (e) {}
}

// Пауза/конец урока — отпускаем блокировку, чтобы не жечь батарею
function releaseAwake() {
  try {
    if (wakeLock) { wakeLock.release(); wakeLock = null; }
  } catch (e) {
    wakeLock = null;
  }
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && state.playing) keepAwake();
});

// Кнопки на заблокированном экране: перемотка — по фразам, а не по секундам
if ('mediaSession' in navigator) {
  navigator.mediaSession.setActionHandler('play', () => {
    if (backgroundMode) {
      const el = bgAudioEl();
      el.playbackRate = state.speed || 1;
      el.play().then(() => { state.playing = true; }).catch(() => {});
      return;
    }
    if (continuousMode) { state.playing = true; audio.play().catch(() => {}); return; }
    playCurrent();
  });
  navigator.mediaSession.setActionHandler('pause', () => {
    if (backgroundMode) {
      bgAudioEl().pause();
      state.playing = false;
      setPlaying(false);
      return;
    }
    stop();
  });
  navigator.mediaSession.setActionHandler('previoustrack', () => {
    if (backgroundMode) bgJump(-1); else go(-1);
  });
  navigator.mediaSession.setActionHandler('nexttrack', () => {
    if (backgroundMode) bgJump(1); else go(1);
  });
  try {
    navigator.mediaSession.setActionHandler('seekbackward', () => {
      if (backgroundMode) bgJump(-1); else go(-1);
    });
    navigator.mediaSession.setActionHandler('seekforward', () => {
      if (backgroundMode) bgJump(1); else go(1);
    });
    // Перемотка «по времени» с экрана блокировки — к ближайшей фразе
    navigator.mediaSession.setActionHandler('seekto', d => {
      if (d.seekTime == null || !DATA.phrases.length) return;
      if (backgroundMode) {
        const e = bgEntryAt(d.seekTime);
        if (e) {
          try { bgAudioEl().currentTime = e.t0; } catch (err) {}
          state.i = e.i;
          state.rep = Math.max(0, e.rep - 1);
          savePos();
        }
        return;
      }
      let best = 0;
      let dist = Infinity;
      DATA.phrases.forEach((p, k) => {
        const dt = Math.abs((p.t0 || 0) - d.seekTime);
        if (dt < dist) { dist = dt; best = k; }
      });
      go(best - state.i);
    });
  } catch (e) {}
}

// Обложка на экране блокировки: логотип SS, нарисованный на месте
const ARTWORK = (() => {
  try {
    const c = document.createElement('canvas');
    c.width = c.height = 512;
    const g = c.getContext('2d');
    g.fillStyle = '#171512'; g.fillRect(0, 0, 512, 512);
    g.fillStyle = '#f08a3c';
    g.beginPath();
    if (g.roundRect) g.roundRect(96, 96, 320, 320, 72); else g.rect(96, 96, 320, 320);
    g.fill();
    g.fillStyle = '#1a120a';
    g.font = 'bold 150px "Segoe UI", system-ui, sans-serif';
    g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillText('SS', 256, 262);
    return [{ src: c.toDataURL('image/png'), sizes: '512x512', type: 'image/png' }];
  } catch (e) { return []; }
})();

// Позиция урока на экране блокировки: фраза и доля пройденного
function updateMediaPosition() {
  if (!('mediaSession' in navigator) || !navigator.mediaSession.setPositionState) return;
  if (backgroundMode) {
    const meta = bgMeta();
    const el = bgAudioEl();
    const dur = Number(meta && meta.duration) || el.duration || 0;
    if (!(dur > 0)) return;
    const pos = Math.max(0, Math.min(dur, el.currentTime || 0));
    try {
      navigator.mediaSession.setPositionState({ duration: dur, position: pos, playbackRate: state.speed || 1 });
    } catch (e) {}
    return;
  }
  const all = lessonPlan().total;
  if (!(all > 0)) return;
  const pos = Math.min(all, elapsedBefore(state.i));
  try {
    navigator.mediaSession.setPositionState({
      duration: all, position: Math.max(0, pos), playbackRate: 1,
    });
  } catch (e) {}
}

// Старт: настройки, список уроков, последний открытый урок
load();
loadGh();
loadPlays();
loadFolders();
loadOutbox();
if (!gh.repo) ghFromLocation();
render();
// Авто-концентрация включена, а телефон уже лежит горизонтально
if (state.autoFocus && landscape.matches) setFocus(true);
// Офлайн-режим: страница и список уроков кэшируются, уроки лежат в IndexedDB
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('sw.js').catch(() => {});
}
(async () => {
  await loadLessons();
  // Общий пакет ключей с компьютера: спросит мастер-пароль один раз
  await refreshVault({ prompt: true }).catch(() => {});
  await syncFromManifest(false);
  let last = null;
  try { last = localStorage.getItem(LAST_KEY); } catch (e) {}
  const pick = lessons.find(x => x.key === last && !isTrashed(x))
    || lessons.find(x => !isTrashed(x));
  if (pick) {
    await openLesson(pick.key);
  } else {
    setTitle('Lessons');
    openSheet();
  }
})();

// Проверяем обновление тихо и с задержкой, чтобы не мешать старту урока
setTimeout(() => { autoUpdateCheck().catch(() => {}); }, 1500);

// Телефон может держать вкладку открытой днями: проверяем обновление и при
// возвращении к плееру, но не чаще раза в 5 минут.
let lastUpdateCheck = Date.now();
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  if (Date.now() - lastUpdateCheck < 5 * 60 * 1000) return;
  lastUpdateCheck = Date.now();
  autoUpdateCheck().catch(() => {});
});

// Прослушивания записываем в GitHub при уходе со страницы (закрыли вкладку,
// свернули браузер) — так история репозитория не засоряется.
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') {
    savePos();
    if (outboxLessonCount()) flushOutbox().catch(() => {});
    if (outboxSummaryCount()) flushPendingSummaries().catch(() => {});
    if (pendingTotal() > 0) pushStats().catch(() => {});
  }
});
window.addEventListener('pagehide', () => {
  savePos();
  if (outboxLessonCount()) flushOutbox().catch(() => {});
  if (outboxSummaryCount()) flushPendingSummaries().catch(() => {});
  if (pendingTotal() > 0) pushStats().catch(() => {});
});
</script>
</body>
</html>
"""


def lesson_summary_text(value):
    """Краткое описание урока из .ss/манифеста в одну строку ('' — если пусто)."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def lesson_data(title, timeline):
    """Данные урока для плеера: название, длительность и фразы с таймингами.

    В уроке (формат 2) звук «чистый»: каждая фраза записана один раз, без
    повторов и пауз. Повторы и паузу между ними плеер добавляет сам — из своих
    настроек. Поэтому границы фраз берутся из первого повтора каждой фразы.
    """
    texts = timeline.get("texts") or []
    ru = timeline.get("translation") or {}
    notes = timeline.get("notes") or {}
    ipa = timeline.get("ipa") or {}
    wipa = timeline.get("wiktionary_ipa") or {}
    spans = {}
    for e in timeline.get("entries", []):
        try:
            i = int(e["i"])
            t0, t1 = float(e["t0"]), float(e["t1"])
            t2 = float(e.get("t2", t1))
        except (KeyError, TypeError, ValueError):
            continue
        if i not in spans:
            spans[i] = [t0, t1, t2]
        else:
            spans[i][1] = max(spans[i][1], t1)
            spans[i][2] = max(spans[i][2], t2)
    phrases = []
    for i, text in enumerate(texts):
        t0, t1, t2 = spans.get(i, (0.0, 0.0, 0.0))
        key = str(i + 1).zfill(2)
        # Транскрипция: Wiktionary, если есть; иначе обычная IPA
        trans = str(wipa.get(key, "") or "").strip() or str(ipa.get(key, "") or "").strip()
        phrases.append({
            "en": re.sub(r"\s+", " ", str(text or "")).strip(),
            "ru": re.sub(r"\s+", " ", str(ru.get(key, "") or "")).strip(),
            "notes": re.sub(r"\s+", " ", str(notes.get(key, "") or "")).strip(),
            "ipa": re.sub(r"\s+", " ", trans).strip(),
            "t0": round(t0, 3),
            "t1": round(t1, 3),
            # t2 — конец паузы после последнего повтора. Нужен старым урокам
            # (формат 1), где повторы и паузы уже вклеены в звук.
            "t2": round(t2, 3),
        })
    data = {"title": title, "key": title, "duration": round(float(timeline.get("duration") or 0), 3),
            "phrases": phrases}
    # Лейбл длины: плеер показывает его вместо времени и числа фраз
    label = str(timeline.get("length_label") or "").strip().lower()
    if label in ("short", "medium", "long"):
        data["length_label"] = label
    try:
        words = int(timeline.get("word_count") or 0)
    except (TypeError, ValueError):
        words = 0
    if words > 0:
        data["word_count"] = words
    # Краткое описание урока для шторки действий в плеере
    summary = lesson_summary_text(timeline.get("summary"))
    if summary:
        data["summary"] = summary
    # Уровень (CEFR) и теги — для подписи в списке и карточки урока
    level = tp.normalize_level(timeline.get("level"))
    if level:
        data["level"] = level
    tags = tp.normalize_tags(timeline.get("tags"))
    if tags:
        data["tags"] = tags
    return data


def lesson_audio(timeline):
    """Границы первого повтора каждой фразы в исходном mp3.

    Для урока (формат 2) из готового mp3 вырезается первый повтор каждой
    фразы. Возвращает список по индексам фраз: (t0, t1) или None, если
    у фразы нет звука. Пустая фраза не сдвигает границы остальных.
    """
    texts = timeline.get("texts") or []
    first = {}
    for e in timeline.get("entries", []):
        try:
            i = int(e["i"])
            t0, t1 = float(e["t0"]), float(e["t1"])
        except (KeyError, TypeError, ValueError):
            continue
        if i not in first:
            first[i] = (t0, t1)
    spans = []
    for i in range(len(texts)):
        t0, t1 = first.get(i, (0.0, 0.0))
        spans.append((t0, t1) if t1 > t0 else None)
    return spans


def _silence_edges(wav, noise_db=-50, min_d=0.03):
    """Ищет границы «звучащей» части файла.

    Возвращает (начало, конец, тишина_в_начале, тишина_в_конце, полная_длина).
    Порог -50 дБ: тихие согласные (h, th, f, s) не принимаются за тишину.
    """
    total = core.duration(wav)
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(wav), "-af",
         f"silencedetect=noise={noise_db}dB:d={min_d}", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    log = r.stderr or ""
    start, end = 0.0, total
    has_start = has_end = False
    # Тишина в начале: silence_start: 0 … silence_end: X
    m = re.search(r"silence_start:\s*(-?[\d.]+).*?silence_end:\s*(-?[\d.]+)", log, re.S)
    if m and float(m.group(1)) <= 0.01:
        start, has_start = max(0.0, float(m.group(2))), True
    # Тишина в конце: последний silence_start без silence_end
    starts = re.findall(r"silence_start:\s*(-?[\d.]+)", log)
    ends = re.findall(r"silence_end:\s*(-?[\d.]+)", log)
    if len(starts) > len(ends):
        end, has_end = float(starts[-1]), True
    return max(0.0, start), min(total, end), has_start, has_end, total


# Поля вокруг фраз в «чистом» звуке (30 мс + 20 мс запаса подрезки = до 50 мс):
# перемотка и задержка mp3 попадают в тишину, а не в соседнюю фразу.
# Зазор между фразами — страховка от неточного таймера на телефоне:
# даже если пауза начнётся на 100 мс позже, следующая фраза ещё не звучит.
# Хвост в конце — «тихий участок» для паузы в плеере.
CLEAN_PAD = 0.03
CLEAN_GAP = 0.12
CLEAN_TAIL = 0.8
CLEAN_CACHE_VERSION = 2


def _trim_phrase(raw, local_t0, local_t1, tmp, name):
    """Оставляет от куска только звучащую часть фразы.

    local_t0/local_t1 — номинальные границы фразы внутри raw (запас уже включён).
    Если тишины на краю нет, режем по номинальной границе, чтобы не захватить
    соседнюю фразу. К найденной речи оставляем 20 мс — тихие атаки целы.
    """
    a, b, has_a, has_b, total = _silence_edges(raw)
    if has_a:
        a = max(0.0, a - 0.02)
    else:
        a = max(0.0, min(local_t0, total))
    if has_b:
        b = min(total, b + 0.02)
    else:
        b = min(total, max(local_t1, 0.0))
    # Границы не должны схлопнуться или перевернуться
    if b - a < 0.05:
        a = max(0.0, min(local_t0, total))
        b = min(total, max(local_t1, 0.0))
    if b - a < 0.05:
        a, b = 0.0, total
    part = tmp / name
    # Микрофейды 8 мс на краях: убирают щелчки, если граница попала в звук
    core.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}",
              "-i", str(raw), "-ac", "1", "-ar", "44100",
              "-af", "afade=t=in:st=0:d=0.008,areverse,afade=t=in:st=0:d=0.008,areverse",
              str(part)])
    return part, core.duration(part)


def _assemble_clean(parts, tmp, target):
    """Склеивает фразы в чистый звук: поля тишины, зазор и хвост в конце.

    Возвращает границы фраз [(t0, t1), ...] — по внешним границам полей:
    t0 попадает в тишину перед фразой, t1 — в тишину после неё.
    """
    pad = tmp / "pad.wav"
    gap = tmp / "gap.wav"
    tail = tmp / "tail.wav"
    core.silence_wav(pad, CLEAN_PAD)
    core.silence_wav(gap, CLEAN_GAP)
    core.silence_wav(tail, CLEAN_TAIL)
    pad_d = core.duration(pad)  # фактическая длина поля (а не округлённая константа)
    gap_d = core.duration(gap)
    lines, bounds, at = [], [], 0.0
    for part in parts:
        d = core.duration(part)
        lines += [f"file '{pad.as_posix()}'\n", f"file '{part.as_posix()}'\n",
                  f"file '{pad.as_posix()}'\n", f"file '{gap.as_posix()}'\n"]
        bounds.append((round(at, 3), round(at + pad_d * 2 + d, 3)))
        at += pad_d * 2 + d + gap_d
    lines.append(f"file '{tail.as_posix()}'\n")
    lst = tmp / "clean.txt"
    lst.write_text("".join(lines), encoding="utf-8")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    core.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
              "-c:a", "libmp3lame", "-b:a", "96k", "-ar", "44100", str(target)])
    return bounds


def build_clean_audio(mp3, timeline, target):
    """Собирает «чистый» mp3 из готового урока (запасной путь для старых mp3).

    Возвращает список границ по фразам: (t0, t1) или None для пустой фразы.
    Список выровнен по индексам фраз — позиционного сдвига быть не может.
    """
    mp3 = Path(mp3)
    target = Path(target)
    spans = lesson_audio(timeline)
    if not spans:
        raise ValueError("в таймингах нет фраз")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        parts, slots = [], []
        for n, span in enumerate(spans, 1):
            if not span:
                slots.append(None)
                continue
            t0, t1 = span
            raw = tmp / f"r{n:03d}.wav"
            # Запас по 0.15 с с каждой стороны, чтобы тишина на краях была видна
            pad = 0.15
            start = max(0.0, t0 - pad)
            dur = (t1 - t0) + pad * 2
            core.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                      "-i", str(mp3), "-ac", "1", "-ar", "44100", str(raw)])
            part, _d = _trim_phrase(raw, t0 - start, t1 - start, tmp, f"p{n:03d}.wav")
            slots.append(len(parts))
            parts.append(part)
        if not parts:
            raise ValueError("в таймингах нет звука фраз")
        bounds = _assemble_clean(parts, tmp, target)
        return [bounds[k] if k is not None else None for k in slots]


def build_clean_from_wavs(wavs, target):
    """Собирает чистый звук напрямую из WAV-чанков — без промежуточного mp3."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        parts = []
        for n, w in enumerate(wavs, 1):
            part, _d = _trim_phrase(Path(w), 0.0, core.duration(w), tmp, f"p{n:03d}.wav")
            parts.append(part)
        if not parts:
            raise ValueError("нет звука фраз")
        return _assemble_clean(parts, tmp, target)


def clean_cache_paths(mp3):
    """Пути кэша «чистого» звука рядом с mp3: <папка>/.clean/<имя>.mp3 и .json."""
    mp3 = Path(mp3)
    folder = mp3.parent / ".clean"
    return folder / (mp3.stem + ".mp3"), folder / (mp3.stem + ".json")


def prepare_clean_audio(mp3, timeline):
    """Возвращает (чистый звук, границы по фразам).

    Если рядом лежит свежая копия, собранная при генерации, — берём её;
    иначе нарезаем из mp3 (старые уроки) и кладём в кэш.
    """
    mp3 = Path(mp3)
    clean, meta = clean_cache_paths(mp3)
    src = mp3.stat()
    try:
        if clean.exists() and meta.exists():
            info = json.loads(meta.read_text(encoding="utf-8"))
            if (info.get("v") == CLEAN_CACHE_VERSION
                    and abs(float(info.get("mtime", 0)) - src.st_mtime) < 2.0
                    and int(info.get("size", -1)) == src.st_size):
                bounds = [tuple(b) if b else None for b in info.get("bounds", [])]
                if len(bounds) == len(timeline.get("texts") or []):
                    return clean, bounds
    except Exception:
        pass
    bounds = build_clean_audio(mp3, timeline, clean)
    try:
        atomic_write_text(meta, json.dumps(
            {"v": CLEAN_CACHE_VERSION, "mtime": src.st_mtime, "size": src.st_size,
             "bounds": [list(b) if b else None for b in bounds]}, ensure_ascii=False))
    except Exception as e:
        log_event(f"Не удалось сохранить кэш чистого звука для {mp3}: {e}")
    return clean, bounds


def build_player_html(title):
    """Собирает плеер-оболочку player.html: уроки импортируются в него отдельными .lesson."""
    html = (PLAYER_TEMPLATE
            .replace("__TITLE__", html_escape(title)))
    # Отпечаток версии: по нему плеер на телефоне понимает, что вышла новая сборка
    return html.replace("__BUILD__", hashlib.sha1(html.encode("utf-8")).hexdigest()[:10])


# Service Worker: кэширует плеер и список уроков, чтобы страница открывалась
# без интернета. Уроки (.lesson) лежат в IndexedDB и в кэш не попадают.
PLAYER_SW = """const CACHE = 'ss-player-v1';
const SHELL = ['./', './player.html', './lessons.json', './manifest.webmanifest'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE)
    .then(c => Promise.all(SHELL.map(u => c.add(u).catch(() => {}))))
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// Сначала сеть (свежие уроки), при сбое — копия из кэша.
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  // Проверка версии и перезагрузка с ?check — всегда из сети, мимо кэша
  if (url.searchParams.has('check')) {
    e.respondWith(
      fetch(req, { cache: 'no-store' }).catch(() =>
        caches.match('./player.html').then(hit => hit || Response.error()))
    );
    return;
  }
  // Версионированные quiz/audio (?v=stamp): свежие из сети,
  // офлайн — из кэша без учёта ?v, чтобы не отдавать вместо mp3 страницу плеера
  if (url.searchParams.has('v')) {
    e.respondWith(
      fetch(req, { cache: 'no-store' }).catch(() =>
        caches.match(req, { ignoreSearch: true }).then(hit => hit || Response.error()))
    );
    return;
  }
  e.respondWith(
    fetch(req).then(r => {
      const copy = r.clone();
      caches.open(CACHE).then(c => c.put(req, copy)).catch(() => {});
      return r;
    }).catch(() => caches.match(req).then(hit => hit || caches.match('./player.html')))
  );
});
"""

PLAYER_MANIFEST = {
    "name": "Shadowing Studio",
    "short_name": "Shadowing",
    "start_url": "./player.html",
    "scope": "./",
    "display": "standalone",
    "background_color": "#171512",
    "theme_color": "#171512",
    "icons": [{
        "src": "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxOTIgMTkyIj48cmVjdCB3aWR0aD0iMTkyIiBoZWlnaHQ9IjE5MiIgcng9IjM2IiBmaWxsPSIjZjA4YTNjIi8+PHRleHQgeD0iOTYiIHk9IjEyNiIgZm9udC1mYW1pbHk9IlNlZ29lIFVJLEFyaWFsIiBmb250LXNpemU9Ijc2IiBmb250LXdlaWdodD0iODAwIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmaWxsPSIjMWExMjBhIj5TUzwvdGV4dD48L3N2Zz4=",
        "sizes": "192x192",
        "type": "image/svg+xml",
        "purpose": "any",
    }],
}


def write_player_files(base):
    """Кладёт рядом с плеером sw.js и manifest.webmanifest (офлайн-запуск)."""
    base = Path(base)
    atomic_write_text(base / "sw.js", PLAYER_SW)
    atomic_write_text(base / "manifest.webmanifest",
                      json.dumps(PLAYER_MANIFEST, ensure_ascii=False, indent=1))


# Предпросмотр на компьютере открывается через локальный HTTP-сервер:
# браузеры блокируют fetch() для file://, и плеер не смог бы прочитать
# lessons.json. Серверы и папки живут до закрытия программы.
_PREVIEW_SERVERS = []
_PREVIEW_DIRS = []


def start_preview_server(folder):
    """Поднимает локальный сервер для папки предпросмотра, возвращает порт."""
    from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
    from functools import partial

    handler = partial(SimpleHTTPRequestHandler, directory=str(folder))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _PREVIEW_SERVERS.append(srv)
    return srv.server_address[1]


def cleanup_previews_runtime():
    """Останавливает серверы предпросмотра и удаляет их временные папки."""
    while _PREVIEW_SERVERS:
        srv = _PREVIEW_SERVERS.pop()
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    while _PREVIEW_DIRS:
        folder = _PREVIEW_DIRS.pop()
        try:
            shutil.rmtree(folder, ignore_errors=True)
        except Exception:
            pass


BACKGROUND_OPUS_BITRATE = "32k"
# Пауза в треке ознакомления — та же, что в живом плеере (startPause(50))
PREVIEW_PAUSE_PERCENT = 50.0


def build_clean_track(clean, bounds, repeats, pause_percent, target, trailing_pause=True):
    """Трек из «чистого» звука: каждая фраза repeats раз, пауза pause_percent%.

    Паузы вклеены в звук, чтобы на заблокированном экране ничего не отсчитывать
    в JS. Границы фраз берутся из тех же bounds, что и у живого плеера, поэтому
    позиция в треке совпадает с позицией в чистом звуке один в один: возврат
    с заблокированного экрана не залезает в начало следующей фразы. Пустые
    фразы пропускаются. Opus VBR mono: длинная тишина почти не занимает битов;
    если libopus в ffmpeg нет — падаем на MP3 48 кбит/с mono.
    Возвращает (путь, MIME, entries, duration) или (None, "", [], 0.0).
    """
    clean = Path(clean)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    idxs = [k for k, b in enumerate(bounds) if b and b[1] > b[0]]
    if not idxs:
        return None, "", [], 0.0
    repeats = max(1, int(repeats or 1))
    pause_percent = max(0.0, float(pause_percent or 0))
    entries = []
    try:
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            lines, at = [], 0.0
            for n, k in enumerate(idxs, 1):
                t0, t1 = bounds[k]
                part = tmp / f"p{n:03d}.wav"
                core.run(["ffmpeg", "-y", "-v", "error",
                          "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}",
                          "-i", str(clean), "-ac", "1", "-ar", "44100", str(part)])
                d = core.duration(part)
                pause_d = 0.0
                sil = None
                if pause_percent > 0:
                    sil = tmp / f"s{n:03d}.wav"
                    core.silence_wav(sil, max(0.0, d * pause_percent / 100.0))
                    pause_d = core.duration(sil)
                for rep in range(1, repeats + 1):
                    last_item = (n == len(idxs) and rep == repeats)
                    gap_d = pause_d if (sil and (trailing_pause or not last_item)) else 0.0
                    lines.append(f"file '{part.as_posix()}'\n")
                    if gap_d > 0:
                        lines.append(f"file '{sil.as_posix()}'\n")
                    entries.append({"i": k, "rep": rep,
                                    "t0": round(at, 3), "t1": round(at + d, 3),
                                    "t2": round(at + d + gap_d, 3)})
                    at += d + gap_d
            lst = tmp / "track.txt"
            lst.write_text("".join(lines), encoding="utf-8")
            try:
                core.run(["ffmpeg", "-y", "-v", "error",
                          "-f", "concat", "-safe", "0", "-i", str(lst),
                          "-c:a", "libopus", "-b:a", BACKGROUND_OPUS_BITRATE,
                          "-ac", "1", "-ar", "48000", "-vbr", "on",
                          "-application", "audio", str(target)])
                return target, "audio/ogg; codecs=opus", entries, round(at, 3)
            except Exception as e:
                log_event(f"Трек Opus для {target.name} не собрался: {e}")
            fallback = target.with_suffix(".mp3")
            core.run(["ffmpeg", "-y", "-v", "error",
                      "-f", "concat", "-safe", "0", "-i", str(lst),
                      "-c:a", "libmp3lame", "-b:a", "48k", "-ac", "1", str(fallback)])
            return fallback, "audio/mpeg", entries, round(at, 3)
    except Exception as e:
        log_event(f"Фоновый трек для {clean.name} не собрался: {e}")
        return None, "", [], 0.0


def build_background_audio(clean, bounds, timeline, target_dir):
    """Фоновый трек для экрана блокировки: повторы и паузы уже вклеены.

    Собирается из «чистого» звука по его границам — тогда фоновые фразы
    совпадают с живыми по длине и началу, а пауза (pause% длины фразы)
    равна живой паузе плеера (startPause).
    """
    return build_clean_track(
        clean, bounds,
        repeats=timeline.get("repeats") or 1,
        pause_percent=timeline.get("pause") or 0,
        target=Path(target_dir) / "background.ogg")


def background_meta(entries, name, mime, repeats, pause, duration):
    """Карта фонового трека: какая фраза, какой повтор, где начинается.

    Плеер по ней переходит с чистого звука на фоновый трек и обратно.
    Границы entries — в тех же координатах, что и у чистого звука.
    """
    if not entries:
        return None
    return {"audio": name, "mime": mime, "entries": entries,
            "repeats": int(repeats or 1),
            "pause": float(pause or 0),
            "duration": round(float(duration or entries[-1]["t2"]), 3)}


def preview_meta(entries, name, mime):
    """Карта трека ознакомления: по одной записи на фразу, без повторов."""
    if not entries:
        return None
    return {"audio": name, "mime": mime, "entries": entries,
            "repeats": 1, "pause": PREVIEW_PAUSE_PERCENT,
            "duration": round(entries[-1]["t2"], 3)}


def preview_cache_paths(mp3):
    """Кэш трека ознакомления рядом с чистым звуком."""
    mp3 = Path(mp3)
    folder = mp3.parent / ".clean"
    return folder / (mp3.stem + ".preview.ogg"), folder / (mp3.stem + ".preview.json")


def build_preview_audio(clean, bounds, target):
    """Трек ознакомления: каждая фраза один раз, пауза 50% её длины.

    Возвращает (путь, MIME, entries).
    """
    path, mime, entries, _duration = build_clean_track(
        clean, bounds, repeats=1, pause_percent=PREVIEW_PAUSE_PERCENT,
        target=target, trailing_pause=False)
    return path, mime, entries


def prepare_preview_audio(clean, bounds, mp3):
    """Трек ознакомления с кэшем: повторная сборка урока не тратит время."""
    clean = Path(clean)
    cached, meta = preview_cache_paths(mp3)
    try:
        src = clean.stat()
        if meta.exists():
            info = json.loads(meta.read_text(encoding="utf-8"))
            audio = cached.parent / str(info.get("audio") or cached.name)
            if (audio.exists()
                    and info.get("v") == CLEAN_CACHE_VERSION
                    and abs(float(info.get("mtime", 0)) - src.st_mtime) < 2.0
                    and int(info.get("size", -1)) == src.st_size):
                entries = info.get("entries") or []
                if entries:
                    return audio, info.get("mime") or "audio/ogg; codecs=opus", entries
    except Exception:
        pass
    path, mime, entries = build_preview_audio(clean, bounds, cached)
    if not path:
        return None, "", []
    try:
        atomic_write_text(meta, json.dumps(
            {"v": CLEAN_CACHE_VERSION, "mtime": clean.stat().st_mtime,
             "size": clean.stat().st_size, "audio": Path(path).name,
             "mime": mime, "entries": entries}, ensure_ascii=False))
    except Exception as e:
        log_event(f"Не удалось сохранить кэш трека ознакомления для {mp3}: {e}")
    return path, mime, entries


def _lesson_meta(mp3, timeline, bounds, background=None, preview=None):
    """lesson.json формата 2: фразы с границами в готовом «чистом» звуке.

    bounds выровнены по фразам: (t0, t1) или None для пустой фразы.
    t0 попадает в тишину перед фразой, t1 — в тишину после неё, поэтому
    перемотка и задержка mp3 не захватывают соседнюю фразу.
    """
    data = lesson_data(mp3.stem, timeline)
    for p, b in zip(data["phrases"], bounds):
        if b:
            p["t0"], p["t1"] = b
        else:
            # Пустая фраза: точка без звука, плеер её пропустит
            p["t0"] = p["t1"] = 0.0
        # t2 старого урока в «чистом» звуке недействителен
        p.pop("t2", None)
    ends = [b[1] for b in bounds if b]
    data["format"] = "shadowing-lesson"
    data["version"] = 2
    data["audio"] = "audio.mp3"
    data["duration"] = ends[-1] if ends else 0.0
    if background:
        data["background"] = background
    if preview:
        data["preview"] = preview
    return data


def build_lesson_file(mp3, timeline, target):
    """Собирает <название>.lesson — zip с lesson.json (фразы) и audio.mp3 (звук).

    Один файл вместо пары html+mp3: в плеере достаточно выбрать его в «Добавить».
    Звук «чистый»: каждая фраза один раз, без повторов и пауз — их добавляет плеер.
    Рядом лежит фоновый трек с уже вклеенными повторами и паузами: он нужен,
    когда экран телефона заблокирован и браузер душит фоновый JS.
    """
    mp3 = Path(mp3)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    clean, bounds = prepare_clean_audio(mp3, timeline)
    with tempfile.TemporaryDirectory() as t:
        tmpdir = Path(t)
        bg_path, bg_mime, bg_entries, bg_dur = build_background_audio(clean, bounds, timeline, tmpdir)
        bg_name = bg_path.name if bg_path else ""
        background = (background_meta(bg_entries, bg_name, bg_mime,
                                      timeline.get("repeats") or 1,
                                      timeline.get("pause") or 0, bg_dur)
                      if bg_path else None)
        if bg_path and not background:
            bg_path = None
        pv_path, pv_mime, pv_entries = prepare_preview_audio(clean, bounds, mp3)
        pv_name = ("preview" + pv_path.suffix) if pv_path else ""
        preview = preview_meta(pv_entries, pv_name, pv_mime) if pv_path else None
        if pv_path and not preview:
            pv_path = None
        data = _lesson_meta(mp3, timeline, bounds, background, preview)
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("lesson.json", json.dumps(data, ensure_ascii=False))
            z.write(clean, "audio.mp3")
            if bg_path:
                z.write(bg_path, bg_name, compress_type=zipfile.ZIP_STORED)
            if pv_path:
                z.write(pv_path, pv_name, compress_type=zipfile.ZIP_STORED)
    os.replace(tmp, target)
    return target


def build_lesson_bytes(mp3, timeline, favorite=None, marks=None):
    """То же, что build_lesson_file, но урок собирается в памяти (для выгрузки).

    favorite=True/False — пометка «избранное» в lesson.json (её ставит плеер
    на телефоне); None — пометку не трогаем.
    marks — список true/false по фразам (закладки, поставленные в плеере);
    None — закладки не трогаем.
    """
    mp3 = Path(mp3)
    buf = io.BytesIO()
    clean, bounds = prepare_clean_audio(mp3, timeline)
    with tempfile.TemporaryDirectory() as t:
        tmpdir = Path(t)
        bg_path, bg_mime, bg_entries, bg_dur = build_background_audio(clean, bounds, timeline, tmpdir)
        bg_name = bg_path.name if bg_path else ""
        background = (background_meta(bg_entries, bg_name, bg_mime,
                                      timeline.get("repeats") or 1,
                                      timeline.get("pause") or 0, bg_dur)
                      if bg_path else None)
        if bg_path and not background:
            bg_path = None
        pv_path, pv_mime, pv_entries = prepare_preview_audio(clean, bounds, mp3)
        pv_name = ("preview" + pv_path.suffix) if pv_path else ""
        preview = preview_meta(pv_entries, pv_name, pv_mime) if pv_path else None
        if pv_path and not preview:
            pv_path = None
        data = _lesson_meta(mp3, timeline, bounds, background, preview)
        if favorite is not None:
            data["favorite"] = bool(favorite)
        if marks is not None:
            data["marks"] = [bool(x) for x in marks]
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("lesson.json", json.dumps(data, ensure_ascii=False))
            z.write(clean, "audio.mp3")
            if bg_path:
                z.write(bg_path, bg_name, compress_type=zipfile.ZIP_STORED)
            if pv_path:
                z.write(pv_path, pv_name, compress_type=zipfile.ZIP_STORED)
    return buf.getvalue()


# --- Practice: вопросы по уроку -------------------------------------------
# Промты оценки редактируются в десктопе и выгружаются в docs/prompts.json.
# Плеер добавляет к ним жёсткую схему ответа, чтобы JSON не ломался.
DEFAULT_EVAL_PROMPTS = {
    "soft": (
        "You are a friendly English tutor. The student has just listened to a short text "
        "and answered a comprehension question out loud. Judge the answer by meaning, not "
        "by exact wording. Ignore spelling, capitalization and speech-recognition errors. "
        "Be encouraging: start with what the student got right, then mention at most one or "
        "two important gaps. For grammar, point out at most two clear errors that change or "
        "obscure meaning; skip small slips. Finish with one short, practical tip."
    ),
    "strict": (
        "You are a strict but fair English teacher. The student has just listened to a short "
        "text and answered a comprehension question out loud. Judge the answer by meaning, not "
        "by exact wording. Speech-recognition errors are not the student's mistakes; ignore "
        "them. List every important gap in content. For grammar, list up to four clear errors "
        "with a correction. Do not praise unless the answer is genuinely strong. Finish with "
        "one precise recommendation."
    ),
}

QUIZ_SYSTEM_PROMPT = (
    "You write comprehension questions for English listening lessons. "
    "Return only a JSON object, with no explanations and no markdown."
)

QUIZ_USER_PROMPT = (
    'The lesson is called "{{TITLE}}".\n\n'
    "Here is the lesson text, phrase by phrase:\n\n{{PHRASES}}\n\n"
    "Write 4 questions that check whether the listener understood the text.\n"
    "Rules:\n"
    "- Mix one main-idea question, two detail questions and one inference question.\n"
    "- Ask only about information that is stated or clearly implied in the text.\n"
    "- Do not ask yes/no questions and do not reveal the answer in the question.\n"
    "- Use natural B1-B2 English.\n"
    "- For each question give 2-3 short expected answer points and the numbers of the "
    "phrases that support the answer.\n"
    "- Also write one short model answer: 2-3 natural sentences, 150-220 characters, "
    "using only facts from the text. It must sound like a good spoken answer, not a list.\n"
    'Return only JSON in this shape: '
    '{"questions":[{"type":"gist|detail|inference","text":"...",'
    '"points":["...","..."],"phrases":[1,3],"model":"..."}]}'
)


def _json_from_text(text):
    """Достаёт JSON из ответа нейросети, даже если тот обёрнут в ```."""
    s = str(text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def deepseek_chat(api_key, messages, temperature=0.6, max_tokens=1600, timeout=90):
    """Запрос к DeepSeek (при обрыве связи и временных сбоях — до 3 попыток)."""
    if not api_key:
        raise RuntimeError("не задан ключ DeepSeek")
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        DEEPSEEK_URL, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"})
    delay = 1.5
    data = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "ignore")[:300]
            except Exception:
                pass
            if e.code == 401:
                raise RuntimeError("DeepSeek: ключ не принят (401)") from None
            if e.code == 402:
                raise RuntimeError("DeepSeek: на счёте API закончились средства (402)") from None
            if e.code == 429:
                if attempt >= 2:
                    raise RuntimeError("DeepSeek: слишком много запросов (429)") from None
            elif e.code not in (500, 502, 503, 504) or attempt >= 2:
                raise RuntimeError(f"DeepSeek: ошибка {e.code} {detail}".strip()) from None
            time.sleep(delay)
            delay *= 2
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt >= 2:
                reason = getattr(e, "reason", e)
                raise RuntimeError(f"DeepSeek: нет связи ({reason})") from None
            time.sleep(delay)
            delay *= 2
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("DeepSeek вернул неожиданный ответ") from None


def normalize_quiz_questions(raw, phrase_count):
    """Проверяет вопросы от нейросети и приводит их к одному виду."""
    items = raw.get("questions") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("в ответе нет списка questions")
    out = []
    for q in items:
        if not isinstance(q, dict):
            continue
        kind = str(q.get("type") or "").strip().lower()
        if kind not in ("gist", "detail", "inference"):
            kind = "detail"
        text = re.sub(r"\s+", " ", str(q.get("text") or "")).strip()
        if not text:
            continue
        if not text.endswith("?"):
            text += "?"
        points = []
        for p in q.get("points") or []:
            p = re.sub(r"\s+", " ", str(p)).strip()
            if p and p not in points:
                points.append(p)
        if not points:
            continue
        phrases = []
        for p in q.get("phrases") or []:
            try:
                n = int(p)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= phrase_count and n not in phrases:
                phrases.append(n)
        model = re.sub(r"\s+", " ", str(q.get("model") or "")).strip()
        if len(model) > 320:
            model = model[:317].rsplit(" ", 1)[0] + "…"
        out.append({"type": kind, "text": text,
                    "points": points[:3], "phrases": phrases[:4],
                    "model": model})
    if not 3 <= len(out) <= 5:
        raise ValueError(f"нужно 3-5 вопросов, получено {len(out)}")
    return out


def generate_quiz_questions(api_key, title, texts):
    """Просит DeepSeek составить вопросы по тексту урока."""
    lines = []
    for i, t in enumerate(texts or [], 1):
        t = re.sub(r"\s+", " ", str(t)).strip()
        if t:
            lines.append(f"{i}. {t}")
    if len(lines) < 2:
        raise RuntimeError("в уроке слишком мало текста для вопросов")
    user = QUIZ_USER_PROMPT.replace("{{TITLE}}", title).replace("{{PHRASES}}", "\n".join(lines))
    base = [{"role": "system", "content": QUIZ_SYSTEM_PROMPT},
            {"role": "user", "content": user}]
    last = None
    for attempt in range(2):
        messages = list(base)
        if attempt:
            messages[-1] = {"role": "user", "content": user + (
                "\n\nIMPORTANT: your previous reply was not valid JSON for the required "
                f"shape ({last}). Return only the JSON object with 3-5 questions.")}
        raw = deepseek_chat(api_key, messages, temperature=0.6 + 0.2 * attempt)
        try:
            questions = normalize_quiz_questions(_json_from_text(raw), len(texts or []))
            # Эталонный ответ обязателен: без него нечего озвучивать
            if any(not q.get("model") for q in questions):
                raise ValueError("у вопроса нет поля model (эталонного ответа)")
            return questions
        except Exception as e:
            last = e
    raise RuntimeError(f"DeepSeek не дал корректные вопросы: {last}")


# --- Краткое описание урока (summary) --------------------------------------
# summary задаётся в .ss (metadata.summary) при генерации урока; если его нет,
# его можно получить у DeepSeek кнопкой в десктопе или в плеере.
SUMMARY_SYSTEM_PROMPT = (
    "You are an editor for an English listening and speaking course. "
    "You write a short summary of a lesson so the learner can recall what it is about."
)
SUMMARY_USER_PROMPT = (
    "Lesson title: {{TITLE}}\n\nLesson phrases:\n{{PHRASES}}\n\n"
    "Write a 1-2 sentence summary of this lesson in plain English (B1 level): "
    "what the text is about and its main point. Do not quote phrases verbatim. "
    'Return only a JSON object: {"summary": "..."}'
)


def generate_lesson_summary(api_key, title, texts):
    """Просит DeepSeek кратко описать урок (1–2 предложения на английском)."""
    lines = []
    for i, t in enumerate(texts or [], 1):
        t = re.sub(r"\s+", " ", str(t)).strip()
        if t:
            lines.append(f"{i}. {t}")
    if not lines:
        raise RuntimeError("в уроке нет текста для описания")
    user = (SUMMARY_USER_PROMPT.replace("{{TITLE}}", str(title or ""))
            .replace("{{PHRASES}}", "\n".join(lines)))
    base = [{"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": user}]
    last = None
    for attempt in range(2):
        messages = list(base)
        if attempt:
            messages[-1] = {"role": "user", "content": user + (
                "\n\nIMPORTANT: previous reply was not valid JSON for the required "
                f"shape ({last}). Return only the JSON object with a summary field.")}
        raw = deepseek_chat(api_key, messages, temperature=0.4 + 0.2 * attempt,
                            max_tokens=500)
        try:
            obj = _json_from_text(raw)
            summary = lesson_summary_text(obj.get("summary") if isinstance(obj, dict) else "")
            if not summary:
                raise ValueError("пустое поле summary")
            return summary
        except Exception as e:
            last = e
    raise RuntimeError(f"DeepSeek не дал краткое описание: {last}")


# --- Перевод и полезные выражения к фразам (для урока из аудио и текста) ----
TRANSLATE_SYSTEM_PROMPT = (
    "You are a professional translator for an English listening and shadowing course. "
    "You translate short English phrases into natural, accurate Russian."
)
TRANSLATE_USER_PROMPT = (
    "Lesson: {{TITLE}}\n\nPhrases (numbered):\n{{LINES}}\n\n"
    "Translate every phrase into natural Russian. Keep the meaning, tone and details; "
    "do not explain or add anything. "
    'Return only a JSON object with the same keys: {"01": "…", "02": "…"}'
)
NOTES_SYSTEM_PROMPT = (
    "You are an English tutor who writes short study notes for an English listening and "
    "shadowing course. Notes are written in Russian and point out useful expressions, "
    "collocations, phrasal verbs or grammar in the phrase."
)
NOTES_USER_PROMPT = (
    "Lesson: {{TITLE}}\n\nPhrases (numbered):\n{{LINES}}\n\n"
    "For each phrase write 1-3 short notes about useful expressions or constructions from it. "
    "Format each note like: «Nearly ended before it began — чуть не закончилось, прежде чем "
    "началось. Отличная конструкция для описания почти случившегося события.» — first an exact "
    "English expression from the phrase, then « — », then a short Russian explanation; a second "
    "sentence is optional and only if it really helps. Mention grammar only when it is worth it. "
    "Keep every note plain text, at most 2-3 sentences. "
    'Return only a JSON object with the same keys: {"01": "…", "02": "…"}'
)


def _ss_prompt_batches(segments, max_lines=12, max_chars=1600):
    """Порции фраз для запроса к DeepSeek: [[(ключ, "01: текст"), …], …]."""
    batches, cur, chars = [], [], 0
    for seg in segments:
        text = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
        if not text:
            continue
        key = str(seg.get("id") or "").zfill(2)
        if cur and (len(cur) >= max_lines or chars + len(text) > max_chars):
            batches.append(cur)
            cur, chars = [], 0
        cur.append((key, f"{key}: {text}"))
        chars += len(text)
    if cur:
        batches.append(cur)
    return batches


def _deepseek_key_map(api_key, system, user_prompt, keys, temperature=0.4,
                      max_tokens=1600, max_len=None, timeout=90):
    """Запрос к DeepSeek: JSON-объект {"01": "текст", …} для всех ключей keys."""
    base = [{"role": "system", "content": system},
            {"role": "user", "content": user_prompt}]
    last = None
    for attempt in range(2):
        messages = list(base)
        if attempt:
            messages[-1] = {"role": "user", "content": user_prompt + (
                "\n\nIMPORTANT: previous reply was not a valid JSON object with all keys "
                f"({last}). Return only the JSON object.")}
        raw = deepseek_chat(api_key, messages, temperature=temperature + 0.15 * attempt,
                            max_tokens=max_tokens, timeout=timeout)
        try:
            obj = _json_from_text(raw)
            if not isinstance(obj, dict):
                raise ValueError("ответ не JSON-объект")
            for wrap in ("translations", "notes", "items", "result", "data"):
                if isinstance(obj.get(wrap), dict):
                    obj = obj[wrap]
                    break
            out = {}
            for k in keys:
                v = obj.get(k)
                if v is None:
                    v = obj.get(str(k))
                if isinstance(v, list):
                    v = " ".join(str(x) for x in v)
                elif isinstance(v, dict):
                    v = str(v.get("text") or v.get("note") or v.get("value") or "")
                v = re.sub(r"\s+", " ", str(v or "")).strip()
                if not v:
                    raise ValueError(f"нет текста для ключа {k}")
                if max_len and len(v) > max_len:
                    v = v[: max_len - 1].rsplit(" ", 1)[0] + "…"
                out[k] = v
            return out
        except Exception as e:
            last = e
    raise RuntimeError(f"DeepSeek вернул неполный ответ: {last}")


def generate_lesson_translations(api_key, segments, title="", progress=None, cancel=None):
    """Перевод фраз урока на русский через DeepSeek → {id: перевод}."""
    out = {}
    for batch in _ss_prompt_batches(segments):
        if cancel is not None and cancel.is_set():
            raise ss_import.CancelledError()
        keys = [k for k, _ in batch]
        if progress:
            progress(f"Перевод фраз {keys[0]}–{keys[-1]}…")
        user = (TRANSLATE_USER_PROMPT.replace("{{TITLE}}", str(title or ""))
                .replace("{{LINES}}", "\n".join(ln for _, ln in batch)))
        out.update(_deepseek_key_map(api_key, TRANSLATE_SYSTEM_PROMPT, user, keys,
                                     temperature=0.3, max_tokens=1200, max_len=800))
    return out


def generate_lesson_notes(api_key, segments, title="", progress=None, cancel=None):
    """Полезные выражения к фразам урока через DeepSeek → {id: заметка}."""
    out = {}
    for batch in _ss_prompt_batches(segments, max_lines=8, max_chars=1100):
        if cancel is not None and cancel.is_set():
            raise ss_import.CancelledError()
        keys = [k for k, _ in batch]
        if progress:
            progress(f"Полезные выражения {keys[0]}–{keys[-1]}…")
        user = (NOTES_USER_PROMPT.replace("{{TITLE}}", str(title or ""))
                .replace("{{LINES}}", "\n".join(ln for _, ln in batch)))
        out.update(_deepseek_key_map(api_key, NOTES_SYSTEM_PROMPT, user, keys,
                                     temperature=0.5, max_tokens=1600, max_len=700))
    return out


# --- Описание, уровень (CEFR) и теги урока (DeepSeek) ------------------------
META_SYSTEM_PROMPT = (
    "You are an editor for an English listening and speaking course. "
    "You describe lessons for learners and classify their difficulty and topics."
)
META_USER_PROMPT = (
    "Lesson title: {{TITLE}}\n\nLesson phrases:\n{{PHRASES}}\n\n"
    "Do three things for this lesson:\n"
    "1. Write a 1-2 sentence summary in plain English (B1 level): what the text is "
    "about and its main point. Do not quote phrases verbatim.\n"
    "2. Estimate the CEFR level of the English text: one of A2, B1, B1+, B2, C1.\n"
    "3. Give 3-5 short topic tags in English, lowercase, 1-2 words each "
    "(for example: \"small talk\", \"travel\", \"business\").\n"
    'Return only a JSON object: {"summary": "...", "level": "B1+", "tags": ["...", "..."]}'
)


def generate_lesson_meta(api_key, title, texts):
    """Просит DeepSeek описание, уровень и теги урока.

    Возвращает {"summary": str, "level": str, "tags": [str, …]}; level и tags
    могут быть пустыми, если модель ответила не по формату.
    """
    lines = []
    for i, t in enumerate(texts or [], 1):
        t = re.sub(r"\s+", " ", str(t)).strip()
        if t:
            lines.append(f"{i}. {t}")
    if not lines:
        raise RuntimeError("в уроке нет текста для описания")
    user = (META_USER_PROMPT.replace("{{TITLE}}", str(title or ""))
            .replace("{{PHRASES}}", "\n".join(lines)))
    base = [{"role": "system", "content": META_SYSTEM_PROMPT},
            {"role": "user", "content": user}]
    last = None
    for attempt in range(2):
        messages = list(base)
        if attempt:
            messages[-1] = {"role": "user", "content": user + (
                "\n\nIMPORTANT: previous reply was not valid JSON for the required "
                f"shape ({last}). Return only the JSON object with summary, level and tags.")}
        raw = deepseek_chat(api_key, messages, temperature=0.3 + 0.2 * attempt,
                            max_tokens=600)
        try:
            obj = _json_from_text(raw)
            if not isinstance(obj, dict):
                raise ValueError("ответ не JSON-объект")
            summary = lesson_summary_text(obj.get("summary"))
            if not summary:
                raise ValueError("пустое поле summary")
            return {"summary": summary,
                    "level": tp.normalize_level(obj.get("level")),
                    "tags": tp.normalize_tags(obj.get("tags"))}
        except Exception as e:
            last = e
    raise RuntimeError(f"DeepSeek не дал описание урока: {last}")


# --- Разбивка распознанного текста на фразы для шадовинга (DeepSeek) ---
CHUNK_WINDOW = 1200
CHUNK_LEVEL = "B1+ → B2"
CHUNK_SYSTEM_PROMPT = (
    "You are an experienced English teacher who turns transcripts into shadowing "
    "lessons for B1+ → B2 learners. You split a transcript into short chunks that "
    "a learner can repeat aloud after the speaker, one chunk at a time."
)
CHUNK_USER_PROMPT = (
    "Split the transcript into shadowing chunks for a {{LEVEL}} learner.\n\n"
    "Rules:\n"
    "1) Size: 8–16 words per chunk. Never more than 20 words and never fewer than 4, "
    "except a short complete utterance (2–4 words ending with . ! ?) that may stay alone.\n"
    "2) Each chunk must be repeatable on its own: a complete clause or a complete idea. "
    "Do not cut inside grammatical units:\n"
    "   - between a subject and its verb, or a verb and its complement "
    "(object, adverb phrase, \"almost an hour\");\n"
    "   - inside a phrasal verb (give up, look after) or a fixed expression "
    "(take care of, as soon as);\n"
    "   - between an article/adjective and its noun, or a number/date and its unit;\n"
    "   - inside a name or a quoted phrase;\n"
    "   - between a preposition and its object.\n"
    "3) Prefer breaks at natural boundaries: sentence ends, commas, before conjunctions "
    "(and, but, so, because, when, if, which, that…). A break may fall right BEFORE a "
    "conjunction, never right after it: never end a chunk with a conjunction, preposition, "
    "article or particle (and, but, or, so, because, that, which, to, of, the, a/an, with, "
    "for, in…), and never start a chunk with a weak fragment like \"of the\", \"and then\", "
    "\"to be\".\n"
    "4) Long B2-style sentences: split into clauses at commas/conjunctions so that every "
    "chunk is a complete clause of a comfortable length. Example (bad): "
    "\"…that I was spending | almost an hour every day\" — a verb must not be torn from "
    "its complement. Good: \"…that I was spending almost an hour every day | scrolling "
    "through my phone…\".\n"
    "5) Keep chunks roughly balanced: do not leave a 4-word chunk next to a 20-word chunk "
    "when they can be joined or re-split.\n"
    "6) Do not add, remove, reorder or change any words, punctuation or capitalization. "
    "Only choose where to cut.\n\n"
    "Lesson title: {{TITLE}}\n\n"
    "Words are numbered. Transcript (word_number word):\n{{WORDS}}\n\n"
    "Return ONLY a JSON object:\n"
    '{"chunks":[{"start":1,"end":9},{"start":10,"end":21}]}\n'
    "- start and end are 1-based word numbers, inclusive.\n"
    "- Chunks go in order, do not overlap and cover every word exactly once "
    "(first start = 1, last end = total number of words, next start = previous end + 1).\n"
    "- No other fields."
)


def _numbered_words(words):
    """Слова STT с номерами 1..N для промпта (строки по ~150 символов)."""
    lines = []
    cur = ""
    for i, w in enumerate(words, 1):
        t = re.sub(r"\s+", " ", str(w.get("text") or "")).strip()
        part = f"{i} {t}"
        if cur and len(cur) + len(part) + 1 > 150:
            lines.append(cur)
            cur = part
        else:
            cur = (cur + " " + part).strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines)


def deepseek_word_chunks(api_key, words, level=CHUNK_LEVEL, title="", progress=None):
    """DeepSeek разбивает нумерованные слова STT на фразы для шадовинга.

    Возвращает (chunks, how): chunks — [(start, end)] с 0-based индексами на все
    слова; how — "deepseek" | "mixed" | "local" (сколько окон удалось нейросети).
    Большой текст (>CHUNK_WINDOW слов) режется на окна по концам предложений;
    для окна, где модель не справилась с двух попыток, — локальный разбиватель.
    """
    words = [w for w in (words or []) if str(w.get("text") or "").strip()]
    n = len(words)
    if n == 0:
        return [], "local"
    windows = []
    a = 0
    while a < n:
        b = min(n - 1, a + CHUNK_WINDOW - 1)
        if b < n - 1:
            lo = a + max(1, (b - a + 1) * 3 // 4)
            for k in range(b, lo - 1, -1):
                if ss_import.is_sentence_end(words[k]):
                    b = k
                    break
        windows.append((a, b))
        a = b + 1
    out = []
    ai_ok = 0
    local_ok = 0
    for wi, (a, b) in enumerate(windows, 1):
        if progress:
            if len(windows) > 1:
                progress(f"DeepSeek делит текст на фразы ({wi}/{len(windows)})…")
            else:
                progress("DeepSeek делит текст на фразы…")
        seg = words[a:b + 1]
        m = len(seg)
        base_user = (CHUNK_USER_PROMPT.replace("{{LEVEL}}", str(level))
                     .replace("{{TITLE}}", str(title or ""))
                     .replace("{{WORDS}}", _numbered_words(seg)))
        chunks = None
        err = None
        for attempt in range(2):
            try:
                user = base_user
                if attempt:
                    user = base_user + (
                        "\n\nIMPORTANT: previous reply was rejected: "
                        f"{err}. Return only the JSON object with valid consecutive "
                        f"ranges covering words 1..{m}.")
                raw = deepseek_chat(
                    api_key,
                    [{"role": "system", "content": CHUNK_SYSTEM_PROMPT},
                     {"role": "user", "content": user}],
                    temperature=0.2 + 0.15 * attempt,
                    max_tokens=min(4000, 200 + m * 4), timeout=120)
                got, err = ss_import.validate_chunks(_json_from_text(raw), m)
                if got is not None:
                    chunks = ss_import.polish_chunks(seg, got)
                    break
            except Exception as e:
                err = e
        if chunks is None:
            chunks = ss_import.local_chunks(seg)
            local_ok += 1
        else:
            ai_ok += 1
        for s, e in chunks:
            out.append((a + s, a + e))
    how = "deepseek" if local_ok == 0 else ("local" if ai_ok == 0 else "mixed")
    return out, how


def enrich_ss_doc(doc, deepseek_key="", do_translate=False, do_notes=False, do_ipa=False,
                  do_meta=False, progress=None, cancel=None):
    """Дописывает в .ss перевод, полезные выражения (DeepSeek) и Wiktionary IPA.

    do_meta — ещё описание, уровень (level) и теги (tags) урока в metadata.
    Заполняет только пустые поля: то, что уже есть в .ss, не трогается.
    Возвращает список предупреждений (что не удалось сделать).
    """
    warnings = []
    segs = [s for s in (doc.get("segments") or []) if isinstance(s, dict)]
    title = str((doc.get("metadata") or {}).get("title") or "")

    def say(msg):
        if progress:
            progress(msg)

    def stopped():
        return cancel is not None and cancel.is_set()

    if do_ipa:
        for i, seg in enumerate(segs, 1):
            if stopped():
                raise ss_import.CancelledError()
            text = str(seg.get("text") or "").strip()
            if not text or str(seg.get("wiktionary_ipa") or "").strip():
                continue
            say(f"Wiktionary IPA: {i}/{len(segs)}…")
            try:
                seg["wiktionary_ipa"] = generate_wiktionary_ipa(text)
            except Exception as e:
                warnings.append(f"IPA для фразы {i:02d}: {e}")

    def pending(field):
        return [s for s in segs
                if str(s.get("text") or "").strip() and not str(s.get(field) or "").strip()]

    if deepseek_key and do_meta:
        meta = doc.get("metadata")
        if not isinstance(meta, dict):
            meta = {}
            doc["metadata"] = meta
        need_sum = not lesson_summary_text(meta.get("summary"))
        need_lvl = not tp.normalize_level(meta.get("level"))
        need_tags = not tp.normalize_tags(meta.get("tags"))
        if need_sum or need_lvl or need_tags:
            texts = [str(s.get("text") or "") for s in segs if str(s.get("text") or "").strip()]
            try:
                say("Описание, уровень и теги урока…")
                got = generate_lesson_meta(deepseek_key, title, texts)
                if need_sum and got.get("summary"):
                    meta["summary"] = got["summary"]
                if need_lvl and got.get("level"):
                    meta["level"] = got["level"]
                if need_tags and got.get("tags"):
                    meta["tags"] = got["tags"]
            except Exception as e:
                warnings.append(f"описание, уровень и теги не сгенерированы: {e}")

    if deepseek_key and do_translate:
        todo = pending("translation")
        if todo:
            try:
                mapping = generate_lesson_translations(deepseek_key, todo, title,
                                                       progress=say, cancel=cancel)
                for seg in todo:
                    key = str(seg.get("id") or "").zfill(2)
                    if mapping.get(key):
                        seg["translation"] = mapping[key]
            except ss_import.CancelledError:
                raise
            except Exception as e:
                warnings.append(f"перевод не сгенерирован: {e}")

    if deepseek_key and do_notes:
        todo = pending("note")
        if todo:
            try:
                mapping = generate_lesson_notes(deepseek_key, todo, title,
                                                progress=say, cancel=cancel)
                for seg in todo:
                    key = str(seg.get("id") or "").zfill(2)
                    if mapping.get(key):
                        seg["note"] = mapping[key]
            except ss_import.CancelledError:
                raise
            except Exception as e:
                warnings.append(f"полезные выражения не сгенерированы: {e}")

    return warnings


def ss_summary_info(path):
    """Возвращает (заголовок, summary, тексты фраз) из файла .ss."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return p.stem, "", []
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    title = str(meta.get("title") or p.stem).strip() or p.stem
    summary = lesson_summary_text(meta.get("summary"))
    texts = [str(seg.get("text") or "") for seg in (data.get("segments") or [])
             if isinstance(seg, dict)]
    return title, summary, texts


def set_ss_summary(path, summary):
    """Записывает metadata.summary в .ss (с резервной копией файла)."""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    meta = data.get("metadata")
    if not isinstance(meta, dict):
        meta = {}
        data["metadata"] = meta
    meta["summary"] = lesson_summary_text(summary)
    atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2), backup=True)


def set_timeline_summary(mp3, summary):
    """Прописывает summary в готовые тайминги рядом с mp3 (если они есть)."""
    try:
        tpath = Path(sp.timeline_path(str(mp3)))
        if not tpath.exists():
            return False
        tl = json.loads(tpath.read_text(encoding="utf-8"))
        if not isinstance(tl, dict):
            return False
        tl["summary"] = lesson_summary_text(summary)
        atomic_write_text(tpath, json.dumps(tl, ensure_ascii=False))
        return True
    except Exception:
        return False


def merge_manifest_fresh(token, repo, branch, path, manifest, keep_summary=()):
    """Перед записью lessons.json подхватывает свежие поля из репозитория.

    Пока идёт выгрузка, телефон может дописать в манифест summary или
    другие устройства — флаги Practice. Наши собственные описания (из .ss,
    keep_summary) остаются; остальные поля, которых у нас нет, берём из
    свежего манифеста, чтобы не стереть чужие правки.
    """
    try:
        fresh = github_get_json(token, repo, branch, path)
    except Exception:
        return manifest
    if not isinstance(fresh, dict) or not isinstance(fresh.get("lessons"), list):
        return manifest
    by_key = {}
    for entry in manifest.get("lessons") or []:
        if isinstance(entry, dict) and entry.get("key"):
            by_key[entry["key"]] = entry
    for entry in fresh["lessons"]:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        mine = by_key.get(key)
        if not mine:
            continue
        sm = lesson_summary_text(entry.get("summary"))
        if sm and key not in keep_summary:
            mine["summary"] = sm
        for field in ("quiz", "quiz_stamp"):
            if field in entry and field not in mine:
                mine[field] = entry[field]
    return manifest


def set_manifest_summaries(token, repo, branch, folder, summaries):
    """Прописывает summary в lessons.json для уже выгруженных уроков.

    Возвращает число обновлённых записей (0 — если менять нечего или не вышло).
    При конфликте (файл изменили с другого устройства или параллельная
    выгрузка) манифест перечитывается и запись повторяется.
    """
    if not summaries:
        return 0
    path = (folder.strip("/") + "/lessons.json") if folder.strip("/") else "lessons.json"
    for attempt in range(3):
        try:
            manifest = github_get_json(token, repo, branch, path)
            if not isinstance(manifest, dict) or not isinstance(manifest.get("lessons"), list):
                return 0
            changed = 0
            for entry in manifest["lessons"]:
                if not isinstance(entry, dict):
                    continue
                key = entry.get("key")
                if key not in summaries:
                    continue
                sm = lesson_summary_text(summaries[key])
                if sm and lesson_summary_text(entry.get("summary")) != sm:
                    entry["summary"] = sm
                    changed += 1
            if not changed:
                return 0
            github_put_file(token, repo, branch, path,
                            json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"),
                            "Уроки: краткие описания")
            return changed
        except Exception:
            if attempt == 2:
                return 0
            time.sleep(1 + attempt * 2)
    return 0


def synth_quiz_audio(text, engine, voice, out_path, eleven_key=None):
    """Озвучивает вопрос тем же движком и голосом, что и урок."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if engine == "kokoro":
            with tempfile.TemporaryDirectory(prefix="ss_kkq_") as t:
                kokoro_tts.synthesize([("q", text)], voice or kokoro_tts.VOICES[0][0],
                                      1.0, t)
                core.run(["ffmpeg", "-y", "-v", "error", "-i", str(Path(t) / "q.wav"),
                          "-codec:a", "libmp3lame", "-b:a", "96k", str(out_path)])
        elif engine == "eleven":
            if not eleven_key:
                raise RuntimeError("нет ключа ElevenLabs")
            core.synth_elevenlabs(text, voice, eleven_key, str(out_path))
        else:
            import edge_tts
            # У урока из готового аудио «голос» в таймингах — имя файла, а не
            # голос Edge: такому уроку озвучиваем вопросы голосом по умолчанию
            edge_voice = voice if voice in VOICES else VOICES[0]
            asyncio.run(edge_tts.Communicate(text, edge_voice).save(str(out_path)))
    except Exception as e:
        raise RuntimeError(f"озвучка вопроса не удалась: {e}") from None
    if not out_path.exists() or out_path.stat().st_size < 800:
        raise RuntimeError("озвучка вопроса получилась пустой")
    return out_path


def build_quiz_payload(key, timeline, questions):
    """quiz.json: вопросы, опорные пункты и ссылки на фразы урока."""
    return {
        "version": QUIZ_VERSION,
        "lesson": key,
        "title": key,
        "stamp": int(time.time()),
        "n": len(timeline.get("texts") or []),
        "engine": timeline.get("engine") or "edge",
        "voice": timeline.get("voice") or "",
        "questions": [
            dict({"id": f"q{i + 1}", "type": q["type"], "text": q["text"],
                  "audio": f"q{i + 1}.mp3", "points": q["points"],
                  "phrases": q["phrases"]},
                 **({"model": q["model"], "model_audio": f"a{i + 1}.mp3"}
                    if q.get("model") else {}))
            for i, q in enumerate(questions)
        ],
    }


def quiz_slug(key):
    """Имя файла вопросов — то же правило, что у .lesson."""
    slug = re.sub(r"[^\w\-. ]+", "_", str(key)).strip()
    return slug or "lesson"


def quiz_file_names(quiz):
    """Файлы Practice, которые лежат на GitHub рядом с quiz.json.

    Вопросы и эталонные ответы озвучиваются отдельно: qN.mp3 и aN.mp3.
    """
    names = []
    for q in (quiz or {}).get("questions") or []:
        if not isinstance(q, dict):
            continue
        if q.get("audio"):
            names.append(str(q["audio"]))
        if q.get("model_audio"):
            names.append(str(q["model_audio"]))
    return names


def upload_quiz(token, repo, branch, folder, slug, quiz, audio_paths, answer_paths=None):
    """Заливает вопросы, эталоны и их озвучку. Сначала аудио, потом JSON."""
    base = (folder.strip("/") + "/quiz") if folder.strip("/") else "quiz"
    for i, path in enumerate(audio_paths, 1):
        github_put_file(token, repo, branch, f"{base}/{slug}/q{i}.mp3",
                        Path(path).read_bytes(), f"Practice audio: {slug} q{i}")
    for i, path in enumerate(answer_paths or [], 1):
        github_put_file(token, repo, branch, f"{base}/{slug}/a{i}.mp3",
                        Path(path).read_bytes(), f"Practice model answer: {slug} a{i}")
    github_put_file(token, repo, branch, f"{base}/{slug}.json",
                    json.dumps(quiz, ensure_ascii=False, indent=1).encode("utf-8"),
                    f"Practice questions: {slug}")


def set_manifest_quiz(token, repo, branch, folder, key, stamp, has_quiz=True):
    """Отмечает в lessons.json, что у урока есть вопросы Practice.

    По этому флагу плеер показывает значок практики в списке и её цвет.
    """
    path = (folder.strip("/") + "/lessons.json") if folder.strip("/") else "lessons.json"
    try:
        manifest = github_get_json(token, repo, branch, path)
    except Exception:
        return False
    if not isinstance(manifest, dict) or not isinstance(manifest.get("lessons"), list):
        return False
    changed = False
    target = bool(has_quiz)
    target_stamp = str(stamp or "")
    for entry in manifest["lessons"]:
        if not isinstance(entry, dict) or entry.get("key") != key:
            continue
        if entry.get("quiz") == target and str(entry.get("quiz_stamp") or "") == target_stamp:
            continue
        entry["quiz"] = target
        entry["quiz_stamp"] = target_stamp
        changed = True
    if not changed:
        return False
    return bool(github_put_file(token, repo, branch, path,
                                json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"),
                                f"Practice: {key} в списке уроков"))


def upload_practice_prompts(token, repo, branch, folder, prompts):
    """Выгружает редактируемые промты оценки в docs/prompts.json."""
    data = {"version": 1, "modes": {
        "soft": prompts.get("soft") or DEFAULT_EVAL_PROMPTS["soft"],
        "strict": prompts.get("strict") or DEFAULT_EVAL_PROMPTS["strict"],
    }}
    path = (folder.strip("/") + "/prompts.json") if folder.strip("/") else "prompts.json"
    github_put_file(token, repo, branch, path,
                    json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"),
                    "Practice: evaluation prompts")


def export_vlc(mp3, timeline, outdir):
    """Готовит урок для телефона в отдельной папке:
    <имя>.mp4 — видео с тремя переключаемыми дорожками субтитров
                (English — по умолчанию, Русский и Заметки — по желанию),
    srt/<имя>.*.srt — те же субтитры отдельными файлами (в подпапке,
                чтобы VLC не подхватывал их автоматически и не дублировал дорожки).
    Аудио копируется без перекодирования.
    """
    mp3 = Path(mp3)
    outdir = Path(outdir)
    srt_en_text = build_srt(timeline, "en")
    if not srt_en_text:
        raise ValueError("в timeline нет реплик")
    outdir.mkdir(parents=True, exist_ok=True)
    srt_dir = outdir / "srt"
    srt_dir.mkdir(parents=True, exist_ok=True)

    # Старые srt из корня папки (версии до подпапки srt/) убираем, иначе VLC
    # подхватит их автоматически и в меню снова будет 4 дорожки вместо 3.
    for legacy in list(outdir.glob(f"{mp3.stem}.*.srt")):
        if legacy.parent != outdir:
            continue
        dest = srt_dir / legacy.name
        try:
            if dest.exists():
                legacy.unlink()
            else:
                legacy.replace(dest)
        except OSError:
            pass

    streams = []  # (файл srt, заголовок дорожки, язык, включена по умолчанию)
    specs = (("en", "English", "eng", True, srt_en_text),
             ("ru", "Русский", "rus", False, build_srt(timeline, "ru")),
             ("notes", "Заметки", "rus", False, build_srt(timeline, "notes")))
    for suffix, title, lang, default, text in specs:
        if not text:
            continue
        p = srt_dir / f"{mp3.stem}.{suffix}.srt"
        atomic_write_text(p, text)
        streams.append((p, title, lang, default))

    # Убираем из srt/ файлы дорожек, которых больше нет (например, заметки удалили).
    current = {p for p, _t, _l, _d in streams}
    for stale in srt_dir.glob(f"{mp3.stem}.*.srt"):
        if stale not in current:
            try:
                stale.unlink()
            except OSError:
                pass

    mp4_path = outdir / (mp3.stem + ".mp4")
    ff = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [ff, "-y", "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=5",
           "-i", str(mp3)]
    for p, _t, _l, _d in streams:
        cmd += ["-i", str(p.relative_to(outdir))]
    maps = ["-map", "0:v", "-map", "1:a"]
    for k in range(len(streams)):
        maps += ["-map", f"{2 + k}:s"]
    cmd += maps
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
            "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "copy", "-c:s", "mov_text"]
    for k, (_p, title, lang, default) in enumerate(streams):
        cmd += [f"-metadata:s:s:{k}", f"language={lang}",
                f"-metadata:s:s:{k}", f"title={title}",
                f"-disposition:s:{k}", "default" if default else "0"]
    cmd += ["-shortest", str(mp4_path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, cwd=str(outdir))
    if r.returncode != 0 or not mp4_path.exists():
        tail = (r.stderr or "").strip().splitlines()
        raise RuntimeError(tail[-1] if tail else "ffmpeg не смог собрать mp4")
    return [p for p, _t, _l, _d in streams], mp4_path


def _retryable(e):
    """Временная ли это ошибка? Ошибки ключа/лимита повторять бессмысленно."""
    low = str(e).lower()
    return not any(k in low for k in ("401", "402", "403", "unauthorized", "invalid api key",
                                      "quota", "payment_required", "forbidden"))


async def _synth_with_retries(action, index, cancel, tries=3):
    """Повторяет запрос озвучки при временных сетевых сбоях (2 с, затем 4 с)."""
    delay = 2.0
    for attempt in range(1, tries + 1):
        try:
            return await action()
        except Exception as e:
            if attempt >= tries or cancel.is_set() or not _retryable(e):
                raise
            log_event(f"Озвучка {index:02d}: повтор {attempt}/{tries - 1} после ошибки: {e}")
            await asyncio.sleep(delay)
            delay *= 2


def build_file(chunks, extras, tts_hints, out, cfg, step, cancel):
    if not chunks:
        raise ValueError("нет отрывков для озвучки")
    empty = [str(i).zfill(2) for i, c in enumerate(chunks, 1) if not str(c).strip()]
    if empty:
        raise ValueError("пустой текст в сегментах: " + ", ".join(empty))
    n = len(chunks)
    # Урок из готового аудио: фразы режутся из исходного файла по таймингам
    # audio_time из .ss (синтез не нужен, движок и голос не важны)
    src_audio = str((extras or {}).get("source_audio") or "").strip()
    a_times = (extras or {}).get("audio_times") or {}
    from_audio = bool(src_audio)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)

        async def synth():
            if from_audio:
                if not Path(src_audio).exists():
                    raise RuntimeError("Не найден исходный аудиофайл: " + src_audio +
                                       " — верните его на место или пересоздайте урок из аудио.")
                wavs = []
                for i, text in enumerate(chunks, 1):
                    if cancel.is_set():
                        raise Cancelled()
                    seg_id = str(i).zfill(2)
                    if seg_id not in a_times:
                        raise ValueError(
                            f"В .ss нет таймингов для фразы {seg_id} — пересоздайте урок из аудио.")
                    t0, t1 = a_times[seg_id]
                    wav = tmp / f"c{i:02d}.wav"
                    ss_import.cut_phrase(src_audio, t0, t1, wav)
                    core.normalize_wav(wav)
                    wavs.append(wav)
                    step(f"Нарезка {i}/{n}: {text[:45]}")
                return wavs
            if not cfg.dry and cfg.engine == "kokoro":
                # Kokoro — локально: все фразы одним процессом (модель грузится один раз)
                kk_dir = tmp / "kk"
                texts = []
                for i, text in enumerate(chunks, 1):
                    seg_id = str(i).zfill(2)
                    texts.append((f"c{i:02d}",
                                  tts_hints.get(seg_id, text) if tts_hints else text))

                def kk_report(i, n, text):
                    step(f"Озвучка {i}/{n}: {text[:45]}")

                try:
                    kokoro_tts.synthesize(texts, cfg.kokoro_voice, 1.0 + cfg.rate / 100.0,
                                          kk_dir, report=kk_report, cancel=cancel,
                                          mix=getattr(cfg, "kokoro_mix", None))
                except kokoro_tts.Cancelled:
                    raise Cancelled() from None
                wavs = []
                for i in range(1, n + 1):
                    wav = tmp / f"c{i:02d}.wav"
                    # Kokoro отдаёт 24 кГц, а паузы и склейка в уроке — 44.1 кГц:
                    # без приведения частоты ffmpeg играет тишину медленнее
                    core.to_wav(kk_dir / f"c{i:02d}.wav", wav)
                    core.normalize_wav(wav)
                    wavs.append(wav)
                return wavs
            if not cfg.dry and cfg.engine == "edge":
                import edge_tts
            wavs = []
            # Эмоции ElevenLabs: тег "[softly]" ставится перед текстом и
            # наследуется следующими фрагментами, пока не встретится новый.
            tags = (extras or {}).get("audio_tags") or {}
            use_tags = bool(getattr(cfg, "emotions", False)) and cfg.engine == "eleven"
            current_tag = ""
            for i, text in enumerate(chunks, 1):
                if cancel.is_set():
                    raise Cancelled()
                seg_id = str(i).zfill(2)
                tts_text = tts_hints.get(seg_id, text) if tts_hints else text
                if use_tags:
                    if tags.get(seg_id):
                        current_tag = tags[seg_id]
                    if current_tag:
                        tts_text = f"{current_tag} {tts_text}"
                wav = tmp / f"c{i:02d}.wav"
                if cfg.dry:
                    core.tone_wav(wav, tts_text)
                elif cfg.engine == "edge":
                    mp3 = tmp / f"c{i:02d}.mp3"
                    await _synth_with_retries(
                        lambda: edge_tts.Communicate(tts_text, cfg.voice,
                                                     rate=f"{cfg.rate:+d}%").save(str(mp3)),
                        i, cancel)
                    core.to_wav(mp3, wav)
                elif cfg.engine == "eleven":
                    mp3 = tmp / f"c{i:02d}.mp3"
                    await _synth_with_retries(
                        lambda: asyncio.to_thread(
                            core.synth_elevenlabs, tts_text, cfg.eleven_voice_id,
                            cfg.eleven_key, mp3, 1.0 + cfg.rate / 100.0,
                            getattr(cfg, "eleven_model", "eleven_multilingual_v2"),
                            getattr(cfg, "eleven_speed_ok", True)),
                        i, cancel)
                    core.to_wav(mp3, wav)
                else:
                    raise ValueError(f"неизвестный движок: {cfg.engine}")
                if not cfg.dry:
                    # Мягкое выравнивание громкости между фрагментами
                    core.normalize_wav(wav)
                wavs.append(wav)
                step(f"Озвучка {i}/{n}: {text[:45]}")
            return wavs

        wavs = asyncio.run(synth())
        if cancel.is_set():
            raise Cancelled()
        entries, expected = [], 0.0
        timeline = []
        for i, w in enumerate(wavs, 1):
            d = core.duration(w)
            sil = tmp / f"s{i:02d}.wav"
            # Пауза не короче 150 мс: иначе нарезка «чистого» звука для
            # формата 2 не находит границу фразы и захватывает соседнюю
            pause_d = max(0.15, d * cfg.pause / 100)
            core.silence_wav(sil, pause_d)
            for rep in range(cfg.repeats):
                entries += [w, sil]
                timeline.append({"i": i - 1, "rep": rep + 1, "t0": round(expected, 3),
                                 "t1": round(expected + d, 3), "t2": round(expected + d + pause_d, 3)})
                expected += d + pause_d
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in entries), encoding="utf-8")
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Пишем во временный файл и подменяем только после проверки длины:
        # при сбое/закрытии программы готовый mp3 не останется обрезанным.
        tmp_mp3 = out_path.with_name(out_path.name + ".part.mp3")
        try:
            core.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                      "-c:a", "libmp3lame", "-b:a", "96k", str(tmp_mp3)])
            real = core.duration(tmp_mp3)
            if expected > 0 and abs(real - expected) > max(2.0, expected * 0.05):
                raise RuntimeError(f"ffmpeg собрал {real:.1f} с вместо {expected:.1f} с")
            os.replace(tmp_mp3, out_path)
        finally:
            try:
                tmp_mp3.unlink(missing_ok=True)
            except OSError:
                pass
        # «Чистая» копия для формата 2 — сразу из WAV-чанков, без повторного
        # транскода mp3 → WAV → mp3. Ошибка здесь не должна ломать генерацию.
        try:
            clean, meta = clean_cache_paths(out)
            clean.parent.mkdir(parents=True, exist_ok=True)
            cbounds = build_clean_from_wavs(wavs, clean)
            src = out_path.stat()
            atomic_write_text(meta, json.dumps(
                {"v": CLEAN_CACHE_VERSION, "mtime": src.st_mtime, "size": src.st_size,
                 "bounds": [list(b) for b in cbounds]}, ensure_ascii=False))
        except Exception as e:
            log_event(f"Чистая копия для {out} не собрана: {e}")
    kk_spec = ""
    if not from_audio and cfg.engine == "kokoro":
        try:
            kk_spec = kokoro_tts.mix_spec(getattr(cfg, "kokoro_voice", ""),
                                          getattr(cfg, "kokoro_mix", None))
        except Exception:
            kk_spec = str(getattr(cfg, "kokoro_voice", "") or "")
    try:
        tl = {"version": 1,
              "engine": "audio" if from_audio else cfg.engine,
              "voice": (Path(src_audio).stem if from_audio else
                        (cfg.voice if cfg.engine == "edge" else
                         kk_spec if cfg.engine == "kokoro" else cfg.eleven_voice_id)),
              "repeats": cfg.repeats, "pause": cfg.pause,
              "duration": real, "texts": list(chunks), 
              "ipa": extras.get("ipa", {}),
              "wiktionary_ipa": extras.get("wiktionary_ipa", {}),
              "translation": extras.get("translation", {}),
              "notes": extras.get("notes", {}),
              "length_label": str(extras.get("length_label") or ""),
              "word_count": int(extras.get("word_count") or 0),
              "summary": str(extras.get("summary") or ""),
              "level": tp.normalize_level(extras.get("level")),
              "tags": tp.normalize_tags(extras.get("tags")),
              "entries": timeline}
        atomic_write_text(sp.timeline_path(out), json.dumps(tl, ensure_ascii=False))
    except Exception as e:
        log_event(f"Не удалось записать тайминги для {out}: {e}")
    step("Склейка завершена")
    return real, expected


def friendly_error(e):
    s = str(e)
    low = s.lower()
    if isinstance(e, FileNotFoundError) or ("ffmpeg" in low and "no such file" in low):
        return "Не найден ffmpeg. Перезапустите программу — она попробует скачать его заново."
    if isinstance(e, ModuleNotFoundError) and "edge_tts" in s:
        return "Не установлена библиотека edge-tts. Перезапустите программу при включённом интернете."
    if isinstance(e, ModuleNotFoundError) and "elevenlabs" in s:
        return "Не установлена библиотека elevenlabs. Перезапустите программу при включённом интернете."
    if "kokoro" in low and ("не установлен" in low or "не готов" in low):
        return ("Kokoro не установлен: выберите движок «Kokoro (локально)» в настройках "
                "и нажмите «Установить…» (нужен интернет один раз).")
    if "elevenlabs" in low and ("401" in low or "unauthorized" in low or "invalid api key" in low):
        return "ElevenLabs отклонил API-ключ. Проверьте ключ в настройках (кнопка «Ключ…»)."
    if "elevenlabs" in low and ("quota" in low or "limit" in low or "429" in low):
        return "Закончился лимит ElevenLabs (бесплатный тариф — 10 000 кредитов в месяц)."
    if any(k in low for k in ("connect", "getaddrinfo", "ssl", "timeout", "websocket", "403", "network")):
        return "Нет связи с сервером озвучки. Проверьте интернет, VPN и антивирус."
    return s


def reveal(path):
    p = Path(path)
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{p}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p.parent)])


# --------------------------------------------------------------------------
# Превью
# --------------------------------------------------------------------------
class PreviewPlayer:
    def __init__(self):
        self._lock = threading.Lock()
        self._current_key = None
        self._stream = None
        self._pcm = b""
        self._pos = 0
        self._playing = False
        self._sr = 44100
        self._channels = 1

    def _cache_path(self, url):
        h = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        return PREVIEW_DIR / f"{h}.mp3"

    def _download(self, url):
        path = self._cache_path(url)
        if path.exists() and path.stat().st_size > 0:
            return path
        # Скачиваем во временный файл: оборванная загрузка не должна
        # оставить «валидный» с виду, но битый кэш превью.
        tmp = path.with_name(path.name + ".tmp")
        req = urllib.request.Request(url, headers={"User-Agent": "ShadowingStudio"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f)
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError("превью пустое")
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return path

    def _decode(self, path, sr):
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path),
             "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
            capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        if r.returncode != 0 or not r.stdout:
            raise RuntimeError("ffmpeg не смог прочитать превью: " +
                               r.stderr.decode("utf-8", "replace")[-200:])
        return r.stdout[: len(r.stdout) // 2 * 2]

    def _pick_device_sr(self):
        import sounddevice as sd
        try:
            dev = sd.query_devices(sd.default.device[1], "output")
            sr = int(dev.get("default_samplerate") or 44100)
            if sr <= 0:
                sr = 44100
            return sr
        except Exception:
            return 44100

    def stop(self):
        with self._lock:
            self._playing = False
            self._current_key = None
            self._pcm = b""
            self._pos = 0
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None

    def is_playing(self, key):
        with self._lock:
            return self._playing and self._current_key == key

    def position(self, key):
        """Сколько секунд уже проиграно для key (None — если не играет)."""
        with self._lock:
            if not self._playing or self._current_key != key or self._sr <= 0:
                return None
            return self._pos / float(self._sr)

    def _start_stream(self, pcm, key, sr):
        import sounddevice as sd
        with self._lock:
            self._pcm = pcm
            self._pos = 0
            self._current_key = key
            self._playing = True
            self._sr = sr
        stream = sd.RawOutputStream(samplerate=sr, channels=1, dtype="int16",
                                    blocksize=0, latency="high", callback=self._cb)
        self._stream = stream
        stream.start()

    def play_file(self, key, path):
        if self.is_playing(key):
            self.stop()
            return
        self.stop()
        sr = self._pick_device_sr()
        pcm = self._decode(path, sr)
        self._start_stream(pcm, key, sr)

    def play_url(self, key, url):
        if self.is_playing(key):
            self.stop()
            return
        self.stop()
        sr = self._pick_device_sr()
        try:
            path = self._download(url)
            pcm = self._decode(path, sr)
        except Exception:
            try:
                self._cache_path(url).unlink(missing_ok=True)
            except Exception:
                pass
            raise
        self._start_stream(pcm, key, sr)

    def _cb(self, outdata, frames, _time, _status):
        with self._lock:
            if not self._playing:
                outdata[:] = bytes(frames * 2)
                return
            a = self._pos * 2
            chunk = self._pcm[a:a + frames * 2]
            self._pos += len(chunk) // 2
            if self._pos * 2 >= len(self._pcm):
                self._playing = False
        if len(chunk) < frames * 2:
            chunk += bytes(frames * 2 - len(chunk))
        outdata[:] = chunk


# --------------------------------------------------------------------------
# Проигрывание отрезка готового mp3 (предпрослушивание в редакторе)
# --------------------------------------------------------------------------
class SegmentPlayer:
    """Декодирует только нужный отрезок mp3 (по таймингам) и играет его.

    Так редактор не держит в памяти весь файл (20 минут ≈ 100 МБ), а грузит
    небольшой кусок вокруг выбранной фразы.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pcm = b""
        self._sr = 44100
        self._pos = 0
        self._end = 0
        self._playing = False
        self._stream = None
        self._stream_sr = None
        self._src = None
        self._range = None  # (начало, конец) загруженного куска в секундах

    @staticmethod
    def _pick_sr():
        try:
            import sounddevice as sd
            dev = sd.query_devices(sd.default.device[1], "output")
            sr = int(dev.get("default_samplerate") or 44100)
            return sr if sr > 0 else 44100
        except Exception:
            return 44100

    @staticmethod
    def _decode(path, sr, start=0.0, dur=None):
        cmd = ["ffmpeg", "-v", "error"]
        if start > 0:
            cmd += ["-ss", f"{start:.3f}"]
        cmd += ["-i", str(path)]
        if dur is not None:
            cmd += ["-t", f"{dur:.3f}"]
        cmd += ["-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
        r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL,
                           creationflags=NO_WINDOW)
        if r.returncode != 0 or not r.stdout:
            raise RuntimeError("ffmpeg не смог прочитать звук")
        return r.stdout[: len(r.stdout) // 2 * 2]

    @staticmethod
    def _key(path):
        p = Path(path)
        return (str(p), p.stat().st_mtime)

    def loaded(self, path, t0, t1):
        try:
            key = self._key(path)
        except OSError:
            return False
        with self._lock:
            if not (self._src == key and self._pcm and self._range):
                return False
            return self._range[0] <= float(t0) and float(t1) <= self._range[1]

    def ensure_loaded(self, path, t0, t1):
        """Декодирует кусок вокруг [t0, t1] (можно вызывать из фонового потока)."""
        key = self._key(path)
        with self._lock:
            if (self._src == key and self._pcm and self._range
                    and self._range[0] <= float(t0) and float(t1) <= self._range[1]):
                return True
        pad = 0.25
        start = max(0.0, float(t0) - pad)
        dur = max(0.4, float(t1) + pad - start)
        sr = self._pick_sr()
        pcm = self._decode(path, sr, start, dur)
        with self._lock:
            self._pcm, self._sr, self._src = pcm, sr, key
            self._range = (start, start + len(pcm) / 2 / sr)
            self._pos = self._end = 0
            self._playing = False
        return True

    def play(self, t0, t1):
        with self._lock:
            if not self._pcm:
                return False
            base = self._range[0] if self._range else 0.0
            total = len(self._pcm) // 2
            start = max(0, int((float(t0) - base) * self._sr))
            end = min(total, int((float(t1) - base) * self._sr))
            if end <= start:
                return False
            self._pos, self._end, self._playing = start, end, True
            sr = self._sr
        if self._stream is not None and self._stream_sr != sr:
            self._close_stream()
        if self._stream is None:
            import sounddevice as sd
            self._stream = sd.RawOutputStream(samplerate=sr, channels=1, dtype="int16",
                                              blocksize=1024, callback=self._cb)
            self._stream_sr = sr
            self._stream.start()
        return True

    def _cb(self, outdata, frames, _time, _status):
        try:
            with self._lock:
                if not self._playing:
                    outdata[:] = bytes(frames * 2)
                    return
                n = min(frames, self._end - self._pos)
                if n <= 0:
                    self._playing = False
                    outdata[:] = bytes(frames * 2)
                    return
                a = self._pos * 2
                chunk = self._pcm[a:a + n * 2]
                self._pos += len(chunk) // 2
                if self._pos >= self._end:
                    self._playing = False
            if len(chunk) < frames * 2:
                chunk += bytes(frames * 2 - len(chunk))
            outdata[:] = chunk
        except Exception:
            outdata[:] = bytes(frames * 2)

    @property
    def playing(self):
        with self._lock:
            return self._playing

    def stop(self):
        with self._lock:
            self._playing = False

    def _close_stream(self):
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        self._stream_sr = None

    def close(self):
        self.stop()
        self._close_stream()


# --------------------------------------------------------------------------
# Цветовые темы
# --------------------------------------------------------------------------
THEMES = {
    "dark": dict(
        app="#1b1b1b", panel="#262626", input="#1e1e1e", border="#3d3d3d", border2="#5a5a5a",
        text="#e8e8e8", muted="#9d9d9d", accent="#1473e6", accent_h="#2b86f0", accent_d="#0f5fc2",
        accent_dis="#2a3a52", sel="#34445e", btn="#3a3a3a", btn_h="#4a4a4a", btn_d="#2f2f2f",
        trough="#3a3a3a", logbg="#1e1e1e", white="#ffffff"),
    "light": dict(
        app="#e9e9e9", panel="#f7f7f7", input="#ffffff", border="#cfcfcf", border2="#a0a0a0",
        text="#2b2b2b", muted="#6e6e6e", accent="#1473e6", accent_h="#2b86f0", accent_d="#0f5fc2",
        accent_dis="#a8c9f3", sel="#cfe3fb", btn="#e1e1e1", btn_h="#d3d3d3", btn_d="#c6c6c6",
        trough="#d4d4d4", logbg="#ffffff", white="#ffffff"),
}


# --------------------------------------------------------------------------
# Кастомные элементы интерфейса
# --------------------------------------------------------------------------
class CheckButton(tk.Frame):
    _all = []

    def __init__(self, master, text, variable, pal_getter, bg_key="panel"):
        pal = pal_getter()
        super().__init__(master, bg=pal[bg_key], bd=0, takefocus=1,
                         highlightthickness=1, highlightbackground=pal[bg_key],
                         highlightcolor=pal["accent"])
        self.var = variable
        self._pal_getter = pal_getter
        self._bg_key = bg_key
        self._sz = 18
        self.cv = tk.Canvas(self, width=self._sz, height=self._sz, highlightthickness=0, bd=0,
                            bg=pal[bg_key], cursor="hand2")
        self.cv.pack(side="left")
        self.lbl = tk.Label(self, text=text, bg=pal[bg_key], fg=pal["text"],
                            font=("Segoe UI", 10), cursor="hand2")
        self.lbl.pack(side="left", padx=(8, 0))
        for w in (self, self.cv, self.lbl):
            w.bind("<Button-1>", self._toggle)
        self.bind("<Return>", self._toggle)
        self.bind("<space>", self._toggle)
        self.var.trace_add("write", self._on_var_change)
        self._draw()
        CheckButton._all.append(self)

    def _on_var_change(self, *_):
        try:
            if self.winfo_exists():
                self._draw()
        except tk.TclError:
            pass

    def _toggle(self, _e=None):
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self.var.set(not self.var.get())

    def _draw(self):
        try:
            p = self._pal_getter()
            s = self._sz
            self.cv.delete("all")
            checked = bool(self.var.get())
            if checked:
                self.cv.create_rectangle(1, 1, s - 1, s - 1, fill=p["accent"], outline=p["accent"], width=1)
                self.cv.create_line(4, s // 2, s // 2 - 1, s - 5, s - 4, 4,
                                    fill="white", width=2, capstyle="round", joinstyle="round")
            else:
                self.cv.create_rectangle(1, 1, s - 1, s - 1, fill=p["input"], outline=p["border2"], width=1)
        except tk.TclError:
            pass

    def apply_palette(self):
        p = self._pal_getter()
        bg = p[self._bg_key]
        self.configure(bg=bg, highlightbackground=bg, highlightcolor=p["accent"])
        self.cv.configure(bg=bg)
        self.lbl.configure(bg=bg, fg=p["text"])
        self._draw()

    def destroy(self):
        if self in CheckButton._all:
            CheckButton._all.remove(self)
        super().destroy()


class ThemeButton(tk.Canvas):
    def __init__(self, master, get_theme, on_click, get_pal, size=38):
        pal = get_pal()
        super().__init__(master, width=size, height=size, bd=0, cursor="hand2", takefocus=1,
                         highlightthickness=1, highlightbackground=pal["app"],
                         highlightcolor=pal["accent"])
        self._get_theme = get_theme
        self._on_click = on_click
        self._get_pal = get_pal
        self._sz = size
        self._hover = False
        self.bind("<Button-1>", self._click)
        self.bind("<Return>", self._click)
        self.bind("<space>", self._click)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self._draw()

    def _click(self, _e=None):
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self._on_click()
        return "break"

    def _enter(self, _e):
        self._hover = True
        self._draw()

    def _leave(self, _e):
        self._hover = False
        self._draw()

    def _draw(self):
        import math
        try:
            p = self._get_pal()
            theme = self._get_theme()
            self.configure(bg=p["app"], highlightbackground=p["app"], highlightcolor=p["accent"])
            self.delete("all")
            cx, cy = self._sz / 2, self._sz / 2
            color = p["accent_h"] if self._hover else p["text"]
            if theme == "dark":
                r = 5
                self.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")
                for a in range(0, 360, 45):
                    rad = math.radians(a)
                    x1 = cx + math.cos(rad) * 8
                    y1 = cy + math.sin(rad) * 8
                    x2 = cx + math.cos(rad) * 12
                    y2 = cy + math.sin(rad) * 12
                    self.create_line(x1, y1, x2, y2, fill=color, width=2, capstyle="round")
            else:
                self.create_oval(cx - 8, cy - 9, cx + 8, cy + 7, fill=color, outline="")
                self.create_oval(cx + 0, cy - 11, cx + 16, cy + 5, fill=p["app"], outline=p["app"])
        except tk.TclError:
            pass


# --------------------------------------------------------------------------
# Выпадающий список голосов: ▶ + имя + ★
# --------------------------------------------------------------------------
class VoicePicker(tk.Frame):
    def __init__(self, master, voices, var, get_favs, set_fav, get_pal,
                 on_change=None, on_preview=None, get_preview=None, bg_key="panel"):
        pal = get_pal()
        super().__init__(master, bg=pal[bg_key], bd=0)
        self.voices = list(voices)
        self.var = var
        self.get_favs = get_favs
        self.set_fav = set_fav
        self.get_pal = get_pal
        self.on_change = on_change
        self.on_preview = on_preview
        self.get_preview = get_preview
        self.bg_key = bg_key
        self._popup = None
        self._popup_cv = None
        self._row_h = 30
        self._outside_binding = None

        self._field = tk.Canvas(self, height=30, highlightthickness=1, bd=0, cursor="hand2")
        self._field.pack(fill="x", expand=True)
        self._field.bind("<Button-1>", lambda e: self._toggle())
        self._field.bind("<Configure>", lambda e: self._draw_field())

        self._trace = self.var.trace_add("write", lambda *_: self._draw_field())
        self.apply_palette()

    def set_voices(self, voices):
        self.voices = list(voices)
        if self.var.get() not in self.voices and self.voices:
            self.var.set(self.voices[0])
        self._draw_field()
        if self._popup is not None and self._popup.winfo_exists():
            self._rebuild_popup()

    def apply_palette(self):
        p = self.get_pal()
        self.configure(bg=p[self.bg_key])
        self._field.configure(bg=p["input"], highlightbackground=p["border"], highlightcolor=p["border"])
        self._draw_field()
        if self._popup is not None and self._popup.winfo_exists():
            self._rebuild_popup()

    def redraw_rows(self):
        self._draw_rows()

    def _draw_field(self):
        try:
            p = self.get_pal()
            self._field.delete("all")
            w = self._field.winfo_width()
            h = max(self._field.winfo_height(), 30)
            self._field.create_text(10, h / 2, text=self.var.get() or "—",
                                    anchor="w", fill=p["text"], font=("Segoe UI", 10))
            ax = w - 16
            ay = h / 2
            self._field.create_polygon(ax - 5, ay - 2, ax + 5, ay - 2, ax, ay + 4,
                                       fill=p["muted"], outline="")
        except tk.TclError:
            pass

    def _toggle(self):
        if self._popup is not None and self._popup.winfo_exists():
            self._close()
        else:
            self._open()

    def _open(self):
        p = self.get_pal()
        self._popup = tk.Toplevel(self)
        self._popup.withdraw()
        self._popup.overrideredirect(True)
        self._popup.transient(self.winfo_toplevel())
        self._popup.configure(bg=p["border"])
        self._build_popup_content()

        self.update_idletasks()
        x = self._field.winfo_rootx()
        y = self._field.winfo_rooty() + self._field.winfo_height()
        w = max(self._field.winfo_width(), 300)
        h = self._row_h * len(self.voices) + 2
        self._popup.geometry(f"{w}x{h}+{x}+{y}")
        self._popup.deiconify()
        self._popup.lift()

        self._popup.bind("<Escape>", lambda e: self._close())
        self._popup.focus_force()
        self._bind_outside()

    def _bind_outside(self):
        top = self.winfo_toplevel()
        def outside(event):
            if self._popup is None or not self._popup.winfo_exists():
                return
            w = event.widget
            try:
                if w.winfo_toplevel() == self._popup:
                    return
            except tk.TclError:
                pass
            if w is self._field:
                return
            self._close()
        self._outside_binding = top.bind("<Button-1>", outside, add="+")

    def _close(self):
        try:
            top = self.winfo_toplevel()
            if self._outside_binding:
                top.unbind("<Button-1>", self._outside_binding)
                self._outside_binding = None
        except tk.TclError:
            pass
        if self._popup is not None:
            try:
                self._popup.destroy()
            except tk.TclError:
                pass
            self._popup = None
            self._popup_cv = None

    def _rebuild_popup(self):
        if self._popup is None or not self._popup.winfo_exists():
            return
        for w in self._popup.winfo_children():
            w.destroy()
        self._build_popup_content()

    def _build_popup_content(self):
        p = self.get_pal()
        cv = tk.Canvas(self._popup, bg=p["input"], highlightthickness=0, bd=0, cursor="hand2")
        cv.pack(fill="both", expand=True, padx=1, pady=1)
        cv.bind("<Configure>", lambda e: self._draw_rows())
        self._popup_cv = cv

    def _draw_rows(self):
        cv = self._popup_cv
        if cv is None:
            return
        try:
            p = self.get_pal()
            favs = self.get_favs()
            cv.delete("all")
            w = cv.winfo_width()
            for i, name in enumerate(self.voices):
                y0 = i * self._row_h
                y1 = y0 + self._row_h
                cy = (y0 + y1) / 2
                current = (name == self.var.get())
                bg = p["sel"] if current else p["input"]
                cv.create_rectangle(0, y0, w, y1, fill=bg, outline="")

                preview = self.get_preview(name) if self.get_preview else None
                px = 14
                play_color = p["accent_h"] if preview else p["muted"]
                cv.create_polygon(px - 4, cy - 6, px - 4, cy + 6, px + 6, cy,
                                  fill=play_color, outline=play_color, tags=(f"play{i}",))
                cv.create_oval(px - 10, cy - 10, px + 12, cy + 10,
                               outline=p["border"], width=1, tags=(f"playbg{i}",))
                if preview and self.on_preview:
                    cv.tag_bind(f"play{i}", "<Button-1>",
                                lambda e, n=name, u=preview: self._do_preview(n, u))
                    cv.tag_bind(f"playbg{i}", "<Button-1>",
                                lambda e, n=name, u=preview: self._do_preview(n, u))

                cv.create_text(38, cy, text=name, anchor="w",
                               fill=p["text"], font=("Segoe UI", 10),
                               tags=("row", f"r{i}"))

                cx = w - 18
                starred = name in favs
                color = p["accent"] if starred else p["muted"]
                pts = self._star_pts(cx, cy, 8, 3.5)
                if starred:
                    cv.create_polygon(pts, fill=color, outline=color, width=1,
                                      joinstyle="round", tags=(f"star{i}",))
                else:
                    cv.create_polygon(pts, fill="", outline=color, width=1.4,
                                      joinstyle="round", tags=(f"star{i}",))

                cv.tag_bind(f"r{i}", "<Button-1>", lambda e, n=name: self._pick(n))
                cv.tag_bind(f"star{i}", "<Button-1>", lambda e, n=name: self._toggle_fav(n))

            cv.bind("<Button-1>", self._on_canvas_click)
        except tk.TclError:
            pass

    def _do_preview(self, name, url_or_path):
        if self.on_preview:
            try:
                self.on_preview(name, url_or_path)
            except Exception:
                pass
        self._draw_rows()

    def _on_canvas_click(self, e):
        if self._popup_cv is None:
            return
        idx = e.y // self._row_h
        if 0 <= idx < len(self.voices):
            w = self._popup_cv.winfo_width()
            if e.x >= w - 36:
                return
            if e.x <= 26:
                return
            self._pick(self.voices[idx])

    def _pick(self, name):
        self.var.set(name)
        if self.on_change:
            try:
                self.on_change(name)
            except Exception:
                pass
        self._close()

    def _toggle_fav(self, name):
        favs = set(self.get_favs())
        if name in favs:
            favs.discard(name)
        else:
            favs.add(name)
        self.set_fav(favs)
        self._draw_rows()

    @staticmethod
    def _star_pts(cx, cy, r_out, r_in):
        import math
        pts = []
        for i in range(10):
            r = r_out if i % 2 == 0 else r_in
            a = math.radians(-90 + i * 36)
            pts.extend([cx + math.cos(a) * r, cy + math.sin(a) * r])
        return pts


# --------------------------------------------------------------------------
# Свои окна в стиле программы (вместо системных messagebox / askdirectory)
# --------------------------------------------------------------------------
class MsgDialog(tk.Toplevel):
    """Сообщение, подтверждение или выбор из нескольких кнопок — в цветах программы."""

    def __init__(self, master, pal, title, text, kind="info", confirm=False,
                 choices=None, cancel_value=False):
        super().__init__(master)
        self.result = False
        self._cancel_value = cancel_value
        self._pal = pal
        self.title(title)
        self.configure(bg=pal["app"])
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        self._build(title, text, kind, confirm, choices)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda e: self._cancel())
        self.bind("<Return>", lambda e: self._finish(getattr(self, "_default", True)))
        self.update_idletasks()
        self._center(master)
        self.grab_set()
        self.focus_force()

    def _build(self, title, text, kind, confirm, choices=None):
        p = self._pal
        head = tk.Frame(self, bg=p["app"])
        head.pack(fill="x", padx=22, pady=(20, 0))
        icon = {"info": "ℹ", "warning": "⚠", "error": "✖"}.get(kind, "ℹ")
        color = {"info": p["accent_h"], "warning": "#e8a04c", "error": "#e05c5c"}.get(kind, p["accent_h"])
        tk.Label(head, text=icon, bg=p["app"], fg=color,
                 font=("Segoe UI Semibold", 18)).pack(side="left", padx=(0, 12))
        tk.Label(head, text=title, bg=p["app"], fg=p["text"], anchor="w",
                 font=("Segoe UI Semibold", 12)).pack(side="left")

        tk.Label(self, text=text, bg=p["app"], fg=p["text"], anchor="w", justify="left",
                 wraplength=420, font=("Segoe UI", 10)).pack(fill="x", padx=22, pady=(12, 0))

        row = tk.Frame(self, bg=p["app"])
        row.pack(fill="x", padx=22, pady=(20, 18))
        self._default = True
        if choices:
            # Кнопки передаются слева направо; крайняя правая размещается первой.
            for label, value, accent, is_default in reversed(choices):
                b = ttk.Button(row, text=label, style="Accent.TButton" if accent else "TButton",
                               command=lambda v=value: self._finish(v))
                b.pack(side="right", padx=(8, 0))
                if is_default:
                    self._default = value
                    b.focus_set()
        elif confirm:
            ttk.Button(row, text="Отмена", command=self._cancel).pack(side="right")
            ok = ttk.Button(row, text="Да", style="Accent.TButton", command=self._ok)
            ok.pack(side="right", padx=(0, 8))
            ok.focus_set()
        else:
            ok = ttk.Button(row, text="ОК", style="Accent.TButton", command=self._ok)
            ok.pack(side="right")
            ok.focus_set()

    def _center(self, master):
        try:
            w, h = self.winfo_reqwidth(), self.winfo_reqheight()
            top = master.winfo_toplevel()
            x = top.winfo_rootx() + (top.winfo_width() - w) // 2
            y = top.winfo_rooty() + (top.winfo_height() - h) // 3
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

    def _finish(self, value):
        self.result = value
        self.destroy()

    def _ok(self):
        self._finish(True)

    def _cancel(self):
        self._finish(self._cancel_value)


def show_msg(master, pal, text, title="Shadowing Studio", kind="info"):
    MsgDialog(master, pal, title, text, kind).wait_window()


def ask_confirm(master, pal, text, title="Shadowing Studio"):
    dlg = MsgDialog(master, pal, title, text, "warning", confirm=True)
    dlg.wait_window()
    return dlg.result


def ask_save_changes(master, pal, text="Сохранить изменения перед закрытием?"):
    """Три варианта: «Сохранить», «Не сохранять», «Отмена»."""
    dlg = MsgDialog(
        master, pal, "Несохранённые изменения", text, "warning", cancel_value="cancel",
        choices=[("Отмена", "cancel", False, False),
                 ("Не сохранять", "discard", False, False),
                 ("Сохранить", "save", True, True)])
    dlg.wait_window()
    return dlg.result or "cancel"


def short_path(path, limit=60):
    """Сокращает длинный путь до «начало…конец», чтобы кнопки не растягивались."""
    s = str(path)
    if len(s) <= limit:
        return s
    keep = (limit - 1) // 2
    return s[:keep] + "…" + s[-keep:]


class FolderDialog(tk.Toplevel):
    """Выбор папки в стиле программы: недавние папки + «Обзор…» (системный диалог)."""

    def __init__(self, master, pal, title, initial, recent):
        super().__init__(master)
        self.result = None
        self._pal = pal
        self._recent = [str(r) for r in recent if r]
        self.title(title)
        self.configure(bg=pal["app"])
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        self._build(title, initial)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda e: self._cancel())
        self.bind("<Return>", lambda e: self._ok())
        self.update_idletasks()
        self._center(master)
        self.grab_set()
        self.focus_force()

    def _build(self, title, initial):
        p = self._pal
        tk.Label(self, text=title, bg=p["app"], fg=p["text"], anchor="w",
                 font=("Segoe UI Semibold", 12)).pack(fill="x", padx=22, pady=(20, 10))

        tk.Label(self, text="Папка:", bg=p["app"], fg=p["muted"], anchor="w",
                 font=("Segoe UI", 9)).pack(fill="x", padx=22)
        self.path_var = tk.StringVar(value=str(initial or ""))
        ent = ttk.Entry(self, textvariable=self.path_var, width=58)
        ent.pack(fill="x", padx=22, pady=(4, 10))
        ent.focus_set()

        if self._recent:
            tk.Label(self, text="Недавние:", bg=p["app"], fg=p["muted"], anchor="w",
                     font=("Segoe UI", 9)).pack(fill="x", padx=22)
            box = tk.Frame(self, bg=p["app"])
            box.pack(fill="x", padx=22, pady=(4, 0))
            seen = set()
            for path in self._recent[:5]:
                if path in seen:
                    continue
                seen.add(path)
                b = ttk.Button(box, text=short_path(path),
                               command=lambda v=path: self.path_var.set(v))
                b.pack(fill="x", pady=1)

        row = tk.Frame(self, bg=p["app"])
        row.pack(fill="x", padx=22, pady=(18, 18))
        ttk.Button(row, text="Отмена", command=self._cancel).pack(side="right")
        ok = ttk.Button(row, text="Выбрать", style="Accent.TButton", command=self._ok)
        ok.pack(side="right", padx=(0, 8))
        ttk.Button(row, text="Обзор…", command=self._browse).pack(side="left")

    def _browse(self):
        picked = filedialog.askdirectory(parent=self, title=self.title(),
                                         initialdir=self.path_var.get() or None)
        if picked:
            self.path_var.set(picked)

    def _center(self, master):
        try:
            w, h = self.winfo_reqwidth(), self.winfo_reqheight()
            top = master.winfo_toplevel()
            x = top.winfo_rootx() + (top.winfo_width() - w) // 2
            y = top.winfo_rooty() + (top.winfo_height() - h) // 3
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

    def _ok(self):
        path = self.path_var.get().strip()
        if not path:
            return
        self.result = path
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


# --------------------------------------------------------------------------
# Интерфейс
# --------------------------------------------------------------------------
def run_gui(problems, dnd):
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    settings = load_settings()
    if settings.get("theme") not in THEMES:
        settings["theme"] = "dark"
    if settings.get("engine") not in ENGINES:
        settings["engine"] = "Edge TTS"

    hidden_input = set(settings.get("hidden_input_files") or [])

    eleven_key = load_eleven_key()
    eleven_cache = dict(settings.get("eleven_voices_cache") or {})
    eleven_previews = dict(settings.get("eleven_previews") or {})
    eleven_map = dict(eleven_cache) if eleven_cache else dict(ELEVEN_FALLBACK)
    # Модели ElevenLabs: id → название. Кэш из настроек, иначе — известные.
    eleven_models = dict(settings.get("eleven_models_cache") or {}) or dict(ELEVEN_MODELS)

    edge_previews = {}
    for v in VOICES:
        p = edge_preview_path(v)
        if p.exists() and p.stat().st_size > 0:
            edge_previews[v] = p

    preview_player = PreviewPlayer()

    TkinterDnD, DND_FILES = dnd if dnd else (None, None)
    root = TkinterDnD.Tk() if TkinterDnD else tk.Tk()
    root.title("Shadowing Studio")
    root.minsize(920, 620)

    def ctrl_keys(e):
        if e.keysym.lower() in ("v", "c", "x", "a"):
            return None
        action = {86: "<<Paste>>", 67: "<<Copy>>", 88: "<<Cut>>", 65: "<<SelectAll>>"}.get(e.keycode)
        if action:
            try:
                e.widget.event_generate(action)
            except tk.TclError:
                pass
            return "break"
        return None

    root.bind_all("<Control-KeyPress>", ctrl_keys)

    state = {"theme": settings["theme"]}
    themed = []

    def P():
        return THEMES[state["theme"]]

    def msg(text, title="Shadowing Studio", kind="info", parent=None):
        show_msg(parent or root, P(), text, title, kind)

    def warn(text, title="Shadowing Studio", parent=None):
        show_msg(parent or root, P(), text, title, "warning")

    def err(text, title="Shadowing Studio", parent=None, to_log=True):
        log_event(text)
        # Ошибка дублируется в журнал красным: окно можно закрыть, запись останется
        if to_log:
            try:
                log_line(str(text).splitlines()[0], "err")
            except Exception:
                pass
        show_msg(parent or root, P(), text, title, "error")

    def pick_folder(title, initial, recent=()):
        dlg = FolderDialog(root, P(), title, initial, recent)
        dlg.wait_window()
        return dlg.result

    def reg(w, **m):
        themed.append((w, m))
        return w

    F_UI = ("Segoe UI", 10)
    F_SMALL = ("Segoe UI", 9)

    def label(parent, text="", bg="panel", fg="text", font=F_UI, **kw):
        return reg(tk.Label(parent, text=text, font=font, anchor="w", bd=0, **kw), bg=bg, fg=fg)

    def frame(parent, bg="panel", **kw):
        return reg(tk.Frame(parent, bd=0, **kw), bg=bg)

    def panel(parent, title):
        outer = reg(tk.Frame(parent, bd=0, highlightthickness=1), bg="panel",
                    highlightbackground="border", highlightcolor="border")
        label(outer, title.upper(), fg="muted", font=("Segoe UI Semibold", 8)).pack(
            anchor="w", padx=16, pady=(12, 8))
        body = frame(outer)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        return outer, body

    st = ttk.Style(root)
    st.theme_use("clam")

    def style_ttk():
        p = P()
        st.configure(".", font=F_UI)
        st.configure("TButton", background=p["btn"], foreground=p["text"], bordercolor=p["btn"],
                     lightcolor=p["btn"], darkcolor=p["btn"], focuscolor=p["btn"],
                     padding=(14, 7), relief="flat", borderwidth=0)
        st.map("TButton", background=[("disabled", p["panel"]), ("pressed", p["btn_d"]), ("active", p["btn_h"])],
               foreground=[("disabled", p["muted"])])
        st.configure("Accent.TButton", background=p["accent"], foreground=p["white"], bordercolor=p["accent"],
                     lightcolor=p["accent"], darkcolor=p["accent"], focuscolor=p["accent"],
                     padding=(22, 10), font=("Segoe UI Semibold", 11), relief="flat", borderwidth=0)
        st.map("Accent.TButton",
               background=[("disabled", p["accent_dis"]), ("pressed", p["accent_d"]), ("active", p["accent_h"])],
               foreground=[("disabled", p["muted"])])
        st.configure("Seg.Toolbutton", background=p["btn"], foreground=p["muted"], bordercolor=p["btn"],
                     lightcolor=p["btn"], darkcolor=p["btn"], focuscolor=p["btn"],
                     padding=(14, 5), relief="flat", borderwidth=0)
        st.map("Seg.Toolbutton",
               background=[("selected", p["accent"]), ("active", p["btn_h"])],
               foreground=[("selected", p["white"]), ("active", p["text"])])
        for name in ("TEntry", "TSpinbox", "TCombobox"):
            st.configure(name, fieldbackground=p["input"], background=p["btn"], foreground=p["text"],
                         bordercolor=p["border"], lightcolor=p["input"], darkcolor=p["input"],
                         arrowcolor=p["text"], insertcolor=p["text"], padding=5,
                         selectbackground=p["sel"], selectforeground=p["text"])
        st.map("TCombobox", fieldbackground=[("readonly", p["input"])],
               bordercolor=[("focus", p["accent"])])
        st.map("TEntry", bordercolor=[("focus", p["accent"])])
        st.map("TSpinbox", bordercolor=[("focus", p["accent"])])
        st.configure("Horizontal.TScale", background=p["accent"], troughcolor=p["trough"],
                     bordercolor=p["panel"], lightcolor=p["accent"], darkcolor=p["accent"])
        st.configure("Horizontal.TProgressbar", troughcolor=p["trough"], background=p["accent"],
                     bordercolor=p["trough"], lightcolor=p["accent"], darkcolor=p["accent"], thickness=6)
        
        st.configure("Treeview", background=p["input"], fieldbackground=p["input"], foreground=p["text"], rowheight=28, borderwidth=0)
        st.configure("Treeview.Heading", background=p["panel"], foreground=p["muted"], borderwidth=0, font=F_SMALL)
        st.map("Treeview", background=[("selected", p["sel"])], foreground=[("selected", p["text"])])

        # Маленькая кнопка-«глаз» для показа скрытых файлов
        st.configure("Eye.TButton", background=p["panel"], foreground=p["muted"],
                     bordercolor=p["panel"], lightcolor=p["panel"], darkcolor=p["panel"],
                     focuscolor=p["panel"], padding=(5, 1), font=("Segoe UI", 10),
                     relief="flat", borderwidth=0)
        st.map("Eye.TButton",
               background=[("active", p["btn_h"]), ("pressed", p["btn_d"])],
               foreground=[("active", p["text"])])
        st.configure("EyeOn.TButton", background=p["accent"], foreground=p["white"],
                     bordercolor=p["accent"], lightcolor=p["accent"], darkcolor=p["accent"],
                     focuscolor=p["accent"], padding=(5, 1), font=("Segoe UI", 10),
                     relief="flat", borderwidth=0)
        st.map("EyeOn.TButton",
               background=[("active", p["accent_h"]), ("pressed", p["accent_d"])],
               foreground=[("active", p["white"])])

        root.option_add("*TCombobox*Listbox.background", p["input"])
        root.option_add("*TCombobox*Listbox.foreground", p["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
        root.option_add("*TCombobox*Listbox.selectForeground", p["white"])

    reg(root, bg="app")

    top = frame(root, bg="app")
    top.grid(row=0, column=0, sticky="ew", padx=24, pady=(18, 10))
    logo = reg(tk.Label(top, text="Ss", font=("Segoe UI Black", 13), width=3, bd=0), bg="accent", fg="white")
    logo.pack(side="left", ipady=4)
    tt = frame(top, bg="app")
    tt.pack(side="left", padx=12)
    label(tt, "Shadowing Studio", bg="app", font=("Segoe UI Semibold", 16)).pack(anchor="w")

    def toggle_theme():
        state["theme"] = "light" if state["theme"] == "dark" else "dark"
        apply_theme()
        settings["theme"] = state["theme"]
        save_settings(settings)

    theme_btn = ThemeButton(top, lambda: state["theme"], toggle_theme, P)
    theme_btn.pack(side="right")
    # Статус GitHub всегда на виду: настройки не спрятаны за неудачной выгрузкой
    gh_btn = ttk.Button(top, text=("GitHub: настроен" if load_github_key() else "GitHub: не настроен"),
                        command=lambda: github_settings_dialog())
    gh_btn.pack(side="right", padx=(0, 10))
    # Все токены (GitHub, DeepSeek, Groq, ElevenLabs) и мастер-пароль — в одном окне
    ttk.Button(top, text="Токены",
               command=lambda: tokens_dialog()).pack(side="right", padx=(0, 10))

    main = frame(root, bg="app")
    main.grid(row=1, column=0, sticky="nsew", padx=24)
    # Без uniform: правая панель настроек шире, чем половина окна
    main.columnconfigure(0, weight=3)
    main.columnconfigure(1, weight=2)
    main.rowconfigure(0, weight=1)

    files = []
    primary_btn = None
    files_panel, fb = panel(main, "Файлы")
    files_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 7))

    dz = reg(tk.Canvas(fb, height=116, bd=0, highlightthickness=0, cursor="hand2"), bg="input")
    dz.pack(fill="x")

    def redraw_dz(hover=False):
        p = P()
        dz.delete("all")
        w = max(dz.winfo_width(), 60)
        h = max(dz.winfo_height(), 60)
        dz.create_rectangle(3, 3, w - 3, h - 3, outline=p["accent"] if hover else p["border2"],
                            dash=(5, 4), width=2 if hover else 1)
        if dnd:
            title, sub = "Перетащите сюда файлы .ss", "только формат Shadowing Studio (.ss)"
        else:
            title, sub = "Нажмите, чтобы выбрать файлы .ss", "перетаскивание недоступно"
        dz.create_text(w / 2, h / 2 - 11, text=title, fill=p["accent"] if hover else p["text"],
                       font=("Segoe UI Semibold", 12))
        dz.create_text(w / 2, h / 2 + 14, text=sub, fill=p["muted"], font=F_SMALL)

    dz.bind("<Configure>", lambda e: redraw_dz())

    # Поиск и фильтр по состоянию: список растёт, глазами искать всё труднее
    # Поиск и фильтр переживают перезапуск: список не нужно настраивать заново
    filter_modes = ("Все", "Нужно аудио", "Не выгружены", "В GitHub")
    saved_filter = str(settings.get("filter_mode") or "Все")
    search_var = tk.StringVar(value=str(settings.get("search_query") or ""))
    filter_var = tk.StringVar(value=saved_filter if saved_filter in filter_modes else "Все")
    tools = frame(fb)
    tools.pack(fill="x", pady=(10, 0))
    label(tools, "Поиск", fg="muted", font=F_SMALL).pack(side="left")
    search_entry = ttk.Entry(tools, textvariable=search_var)
    search_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))
    filter_cb = ttk.Combobox(tools, textvariable=filter_var, state="readonly", width=17,
                             values=filter_modes)
    filter_cb.pack(side="right")

    lw = frame(fb)
    lw.pack(fill="both", expand=True, pady=(8, 0))
    
    tree = ttk.Treeview(lw, columns=("status", "name", "ipa", "stage", "len", "phr"),
                        show="headings", selectmode="extended")
    tree.heading("status", text="", anchor="center")
    tree.heading("name", text="Файл", anchor="w")
    tree.heading("ipa", text="IPA", anchor="center")
    tree.heading("stage", text="Этап", anchor="w")
    tree.heading("len", text="Длит.", anchor="e")
    tree.heading("phr", text="Фраз", anchor="center")
    tree.column("status", width=30, anchor="center", stretch=False)
    tree.column("name", width=200, anchor="w", stretch=True)
    tree.column("ipa", width=44, anchor="center", stretch=False)
    tree.column("stage", width=130, anchor="w", stretch=False)
    tree.column("len", width=56, anchor="e", stretch=False)
    tree.column("phr", width=46, anchor="center", stretch=False)
    tree.pack(fill="both", expand=True)

    info_var = tk.StringVar()
    sel_var = tk.StringVar()
    fr = frame(fb)
    fr.pack(fill="x", pady=(10, 0))
    label(fr, textvariable=info_var, fg="muted", font=F_SMALL).pack(side="left")
    label(fb, textvariable=sel_var, fg="muted", font=F_SMALL).pack(anchor="w", pady=(4, 0))

    show_hidden = {"on": False}
    eye_btn = ttk.Button(fr, text="👁", width=5, style="Eye.TButton",
                         command=lambda: toggle_hidden())
    eye_btn.pack(side="right")
    # Урок из готового аудио и текста: распознать речь и разметить фразы
    import_btn = ttk.Button(fr, text="＋ Из аудио/видео…",
                            command=lambda: import_audio_dialog())
    import_btn.pack(side="right", padx=(0, 6))

    statuses = []

    # Когда урок выгружен в GitHub: {ключ урока: время}. Заполняется после
    # выгрузки и при чтении lessons.json — для колонки «Выгружен».
    uploaded = {}

    def mp3_for(path):
        out = out_var.get().strip()
        base = Path(out) if out else (BASE / "__no_output__")
        return base / (Path(path).stem + ".mp3")

    def ensure_out_dir():
        """Проверяет папку сохранения mp3. При проблеме объясняет и возвращает None."""
        raw = out_var.get().strip()
        if not raw:
            warn("Укажите папку для готовых файлов (раздел «Сохранение»).")
            return None
        p = Path(raw)
        try:
            p.mkdir(parents=True, exist_ok=True)
            if not os.access(p, os.W_OK):
                raise PermissionError("нет прав на запись")
            probe = p / ".write_test"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
        except Exception as e:
            err(f"Не удалось использовать папку для готовых файлов:\n{p}\n\n{e}")
            return None
        return p

    def file_status(path):
        mp3 = mp3_for(path)
        try:
            if not mp3.exists():
                return 'none'
            if mp3.stat().st_mtime < Path(path).stat().st_mtime:
                return 'outdated'
            return 'ready'
        except OSError:
            return 'none'

    wipa_cache = {}

    # Сведения об уроке для таблицы: формат, длительность, число фраз, дата
    # выгрузки. Кэш по времени mp3 — список перерисовывается часто.
    lesson_info_cache = {}

    def lesson_info(path):
        mp3 = mp3_for(path)
        try:
            mt = mp3.stat().st_mtime
        except OSError:
            return {"fmt": "", "len": "", "phr": "", "up": ""}
        hit = lesson_info_cache.get(str(mp3))
        if hit and hit[0] == mt:
            return hit[1]
        info = {"fmt": "", "len": "", "phr": "", "up": ""}
        tl = sp.load_timeline(str(mp3))
        if tl:
            info["fmt"] = "v2" if int(tl.get("version") or 1) >= 2 else "v1"
            texts = tl.get("texts") or []
            info["phr"] = str(len(texts)) if texts else ""
            d = float(tl.get("duration") or 0)
            if d > 0:
                m, s = divmod(int(round(d)), 60)
                info["len"] = f"{m}:{s:02d}"
        up = uploaded.get(Path(mp3).stem)
        if up:
            info["up"] = time.strftime("%d.%m %H:%M", time.localtime(up))
        lesson_info_cache[str(mp3)] = (mt, info)
        return info

    def has_wipa(f):
        """Есть ли в .ss транскрипция Wiktionary (результат кэшируется по времени файла)."""
        try:
            mt = os.path.getmtime(f)
        except OSError:
            return False
        hit = wipa_cache.get(f)
        if hit and hit[0] == mt:
            return hit[1]
        try:
            data = Path(f).read_text(encoding="utf-8", errors="ignore")
            flag = '"wiktionary_ipa"' in data
        except OSError:
            flag = False
        wipa_cache[f] = (mt, flag)
        return flag

    def selected_indices():
        out = []
        for s in tree.selection():
            try:
                i = int(s)
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(files):
                out.append(i)
        return sorted(set(out))

    # Понятный этап файла вместо технических колонок «формат» и «выгружен»
    def file_stage(i):
        st = statuses[i] if i < len(statuses) else file_status(files[i])
        if st == 'none':
            return 'none'
        if st == 'outdated':
            return 'outdated'
        return 'published' if uploaded.get(Path(files[i]).stem) else 'audio'

    def stage_label(i):
        stage = file_stage(i)
        if stage == 'none':
            return 'Нужно аудио'
        if stage == 'outdated':
            return 'Аудио устарело'
        if stage == 'published':
            up = uploaded.get(Path(files[i]).stem)
            return 'В GitHub · ' + time.strftime('%d.%m', time.localtime(up))
        return 'Аудио готово'

    def update_primary_button():
        if primary_btn is None:
            return
        sel = selected_indices()
        if len(sel) == 1:
            i = sel[0]
            info = lesson_info(files[i])
            parts = [Path(files[i]).stem, stage_label(i)]
            if info.get("len"):
                parts.append(info["len"])
            if info.get("phr"):
                parts.append(f"{info['phr']} фраз")
            sel_var.set("  ·  ".join(parts))
        elif sel:
            sel_var.set(f"Выбрано файлов: {len(sel)}")
        else:
            sel_var.set("")
        if not files:
            text = 'Нет файлов'
        elif sel:
            text = f'Сделать всё ({len(sel)})'
        else:
            text = 'Сделать всё'
        try:
            primary_btn.configure(text=text)
        except tk.TclError:
            pass

    def primary_action():
        # Мастер-кнопка: полный конвейер для выбранных файлов (или для всех).
        # Раньше здесь был выбор этапа; теперь решение одно — всё в плеер.
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        run_all_pipeline()

    def refresh_list():
        p = P()
        statuses[:] = [file_status(f) for f in files]
        for item in tree.get_children():
            tree.delete(item)
        tree.tag_configure("ready", foreground=p["accent_h"] if state["theme"] == "dark" else p["accent"])
        tree.tag_configure("outdated", foreground="#e8a04c" if state["theme"] == "dark" else "#c47a10")
        tree.tag_configure("published", foreground="#20c997")
        tree.tag_configure("wipa", foreground="#20c997")  # Teal color for those with wiktionary

        query = search_var.get().strip().lower()
        mode = filter_var.get()
        shown = 0
        for i, f in enumerate(files):
            st = statuses[i]
            stage = file_stage(i)
            if query and query not in Path(f).stem.lower():
                continue
            if mode == "Нужно аудио" and stage not in ("none", "outdated"):
                continue
            if mode == "Не выгружены" and stage == "published":
                continue
            if mode == "В GitHub" and stage != "published":
                continue

            prefix = "▶" if st == 'ready' else ("↻" if st == 'outdated' else "")
            if stage == 'published':
                tags = ["published"]
            elif st in ("ready", "outdated"):
                tags = [st]
            else:
                tags = []
            ipa_icon = "✅" if has_wipa(f) else "🔤"
            if ipa_icon == "✅" and stage != 'published':
                tags.append("wipa")

            info = lesson_info(f)
            tree.insert("", "end", iid=str(i),
                        values=(prefix, Path(f).name, ipa_icon,
                                stage_label(i), info["len"], info["phr"]),
                        tags=tuple(tags))
            shown += 1

        n_out = sum(1 for s in statuses if s == 'outdated')
        n_missing = sum(1 for s in statuses if s == 'none')
        n_wait = sum(1 for i in range(len(files)) if file_stage(i) == 'audio')
        n_pub = sum(1 for i in range(len(files)) if file_stage(i) == 'published')
        if files:
            info = (f"Файлов: {len(files)}  ·  без аудио: {n_missing}"
                    f"  ·  к выгрузке: {n_wait}  ·  в GitHub: {n_pub}")
            if n_out:
                info += f"  ·  устарело: {n_out}"
            if shown != len(files):
                info += f"  ·  показано: {shown}"
        else:
            info = "Список пуст"
        info_var.set(info)
        try:
            eye_btn.configure(text=(f"👁 {len(hidden_input)}" if hidden_input else "👁"))
        except tk.TclError:
            pass
        update_gen_buttons()
        update_primary_button()

    search_var.trace_add("write", lambda *_: refresh_list())
    filter_cb.bind("<<ComboboxSelected>>", lambda e: refresh_list())

    def input_ss_files():
        inp = BASE / "input"
        if not inp.is_dir():
            return []
        return sorted(p for p in inp.iterdir()
                      if p.is_file() and p.suffix.lower() in SUPPORTED_EXT)

    def toggle_hidden():
        """Показать/скрыть файлы, убранные из списка (они запомнены в настройках)."""
        show_hidden["on"] = not show_hidden["on"]
        inp = BASE / "input"
        if show_hidden["on"]:
            for p in input_ss_files():
                if p.name in hidden_input and str(p) not in files:
                    files.append(str(p))
            eye_btn.configure(style="EyeOn.TButton")
        else:
            files[:] = [f for f in files
                        if not (Path(f).parent == inp and Path(f).name in hidden_input)]
            eye_btn.configure(style="Eye.TButton")
        refresh_list()

    def on_tree_motion(event):
        region = tree.identify("region", event.x, event.y)
        if region == "cell":
            col = tree.identify_column(event.x)
            if col == "#1":
                tree.configure(cursor="hand2")
                return
        tree.configure(cursor="")

    def on_tree_press(event):
        region = tree.identify("region", event.x, event.y)
        if region == "cell":
            col = tree.identify_column(event.x)
            item_id = tree.identify_row(event.y)
            if not item_id: return
            i = int(item_id)
            if col == "#1":  # Status button (Play)
                st = statuses[i] if i < len(statuses) else file_status(files[i])
                if st == 'ready':
                    open_player(i)
                elif st == 'outdated':
                    msg("Текст изменился — аудио устарело. Нажмите «Собрать аудио».")
                else:
                    msg("Аудио для этого файла ещё не создано. Нажмите «Собрать аудио».")
                return

        # Двойной клик в любом месте (кроме кнопки play) открывает редактор
        # В Treeview двойной клик обрабатывается через отдельный bind
        pass

    def on_tree_double(event):
        region = tree.identify("region", event.x, event.y)
        if region == "cell":
            col = tree.identify_column(event.x)
            if col == "#1": return  # Игнорируем кнопку play
        item_id = tree.identify_row(event.y)
        if item_id:
            open_editor(files[int(item_id)])

    def start_ipa_generation(i):
        if i >= len(files): return
        path = files[i]
        if not path.lower().endswith(".ss"):
            msg("Генерация Wiktonary IPA доступна только для .ss файлов.", "IPA")
            return
            
        tree.set(str(i), "ipa", "⏳")
        
        def worker():
            try:
                data = json.loads(Path(path).read_text("utf-8"))
                for seg in data.get("segments", []):
                    seg["wiktionary_ipa"] = generate_wiktionary_ipa(seg.get("text", ""))
                atomic_write_text(Path(path), json.dumps(data, ensure_ascii=False, indent=2), backup=True)
                q_ipa.put(("ok", i))
            except Exception as e:
                q_ipa.put(("err", i, str(e)))
                
        threading.Thread(target=worker, daemon=True).start()

    q_ipa = queue.Queue()
    def poll_ipa():
        try:
            while True:
                m = q_ipa.get_nowait()
                if m[0] == "ok":
                    refresh_list()
                elif m[0] == "err":
                    tree.set(str(m[1]), "ipa", "🔤")
                    log_err(f"✖ Ошибка IPA для файла {Path(files[m[1]]).name}: {m[2]}")
        except queue.Empty:
            pass
        root.after(500, poll_ipa)

    players = {}
    def open_player(i):
        if not 0 <= i < len(files): return
        f = files[i]
        mp3 = mp3_for(f)
        st_file = statuses[i] if i < len(statuses) else file_status(f)
        if st_file == 'none':
            msg("Аудио для этого файла ещё не создано.")
            return
        if st_file == 'outdated':
            msg("Аудио устарело...")
            return
        old = players.get(str(mp3))
        if old is not None:
            try:
                if old.winfo_exists():
                    old.deiconify()
                    old.lift()
                    old.focus_force()
                    return
            except tk.TclError:
                pass
        def chunks_cb():
            chunks, _, _ = tp.load_ss(f)
            return chunks

        players[str(mp3)] = sp.PlayerWindow(root, str(mp3), Path(f).name, dict(P()), settings,
                                            lambda: save_settings(settings), chunks_cb)

    def add_paths(paths, unhide=True):
        added = 0
        for raw in paths:
            pp = Path(raw)
            if pp.is_dir():
                cands = sorted(c for c in pp.iterdir() if c.is_file() and c.suffix.lower() in SUPPORTED_EXT)
            else:
                cands = [pp]
            for c in cands:
                if c.suffix.lower() not in SUPPORTED_EXT:
                    log_line(f"Пропущен (формат {c.suffix} не поддерживается): {c.name}")
                    continue
                if unhide and c.name in hidden_input:
                    hidden_input.discard(c.name)
                if str(c) not in files:
                    files.append(str(c))
                    added += 1
        refresh_list()
        return added

    def add_files():
        paths = filedialog.askopenfilenames(
            title="Выберите файлы .ss",
            filetypes=[("Файлы Shadowing Studio", "*.ss"), ("Все файлы", "*.*")])
        add_paths(paths)

    def open_editor(path):
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Редактировать текст")
        dlg.configure(bg=p["app"])
        dlg.geometry(f"700x{max(560, min(780, root.winfo_screenheight() - 100))}")
        dlg.minsize(560, 520)
        dlg.transient(root)

        tk.Label(dlg, text="Измените текст и нажмите «Сохранить».",
                 bg=p["app"], fg=p["text"], font=F_UI, anchor="w").pack(fill="x", padx=18, pady=(16, 8))

        name_row = tk.Frame(dlg, bg=p["app"])
        name_row.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(name_row, text="Название:", bg=p["app"], fg=p["text"], font=F_UI).pack(side="left")
        stem = Path(path).stem
        name_var = tk.StringVar(value=stem)
        name_entry = ttk.Entry(name_row, textvariable=name_var, width=36)
        name_entry.pack(side="left", padx=(8, 10))
        file_preview = tk.Label(name_row, text="", bg=p["app"], fg=p["muted"], font=F_SMALL)
        file_preview.pack(side="left")

        def _clean_name(default):
            return re.sub(r"[^\w\- ]+", "_", name_var.get()).strip(" ._") or default

        def _update_name_preview(*_):
            if name_var.get().strip() == stem:
                file_preview.configure(text=f"({path})")
            else:
                file_preview.configure(text=f"→ {_clean_name(stem)}{Path(path).suffix}")

        name_var.trace_add("write", _update_name_preview)
        _update_name_preview()

        # --- загрузка .ss в in-memory модель ---
        try:
            raw = tp.read_text_any(path)
            model = json.loads(raw)
            model["metadata"] = model.get("metadata", {})
            model["segments"] = model.get("segments", [])
            if not model["segments"]:
                raise ValueError("в файле нет сегментов")
            for i, seg in enumerate(model["segments"], 1):
                if not seg.get("id"):
                    seg["id"] = f"{i:02d}"
        except Exception as e:
            err(f"Не удалось прочитать: {e}", "Ошибка", parent=dlg)
            dlg.destroy()
            return

        # --- готовое аудио для прослушивания фрагментов ---
        mp3_path = mp3_for(path)
        tl = sp.load_timeline(str(mp3_path))
        audio_state = "none"
        first_take = {}
        if tl:
            for e in tl["entries"]:
                first_take.setdefault(int(e["i"]), e)
            st = file_status(path)
            if st == "none":
                audio_state = "none"
            elif len(tl.get("texts", [])) != len(model["segments"]):
                audio_state = "mismatch"
            elif st == "outdated":
                audio_state = "outdated"
            else:
                audio_state = "ready"
        seg_player = SegmentPlayer()
        q_play = queue.Queue()
        play_state = {"i": None, "loading": None}

        row = tk.Frame(dlg, bg=p["app"])
        row.pack(side="bottom", fill="x", padx=18, pady=14)
        status_row = tk.Frame(dlg, bg=p["app"])
        status_row.pack(side="bottom", fill="x", padx=18)

        # --- чекбоксы видимости полей ---
        def norm_wipa(s):
            """Убирает внутренние слэши, оставляя одну пару вокруг всей фразы."""
            inner = re.sub(r"\s+", " ", re.sub(r"/+", " ", str(s or ""))).strip()
            return f"/{inner}/" if inner else ""

        # По умолчанию: только текст + одна транскрипция (Wiktionary, если есть)
        has_wipa = any(norm_wipa(seg.get("wiktionary_ipa")) for seg in model["segments"])
        defaults = {"num": False, "ipa": not has_wipa, "wipa": has_wipa,
                    "ru": False, "note": False, "tts": False}
        show_vars = {}
        chk_row = tk.Frame(dlg, bg=p["app"])
        chk_row.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(chk_row, text="Показать:", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
        for key, lbl in (("num", "№"), ("ipa", "IPA"), ("wipa", "Wiktionary"),
                         ("ru", "Ru"), ("note", "Note"), ("tts", "TTS")):
            show_vars[key] = tk.BooleanVar(value=defaults[key])
            CheckButton(chk_row, lbl, show_vars[key], P, bg_key="app").pack(side="left", padx=(10, 0))

        box = tk.Text(dlg, wrap="word", bd=0, relief="flat", highlightthickness=1, height=8,
                      undo=True, maxundo=-1, autoseparators=True,
                      highlightbackground=p["border"], highlightcolor=p["accent"], bg=p["input"],
                      fg=p["text"], insertbackground=p["text"], selectbackground=p["sel"],
                      font=("Segoe UI", 11), padx=10, pady=8)
        box.pack(fill="both", expand=True, padx=18)

        # Теги для форматирования
        box.tag_configure("id", foreground=p["muted"], font=("Consolas", 10))
        box.tag_configure("text", font=("Segoe UI", 12))
        box.tag_configure("ipa", foreground=p["accent_h"], font=("Segoe UI", 10))
        box.tag_configure("wipa", foreground="#20c997", font=("Segoe UI", 10))
        box.tag_configure("ru", foreground=p["muted"], font=("Segoe UI", 9, "italic"))
        box.tag_configure("note", foreground=p["muted"], font=("Segoe UI", 9, "italic"))
        box.tag_configure("tts", foreground=p["muted"], font=("Segoe UI", 9, "italic"))

        def trans_for(seg):
            """Список (поле, строка) для показа транскрипции в сегменте."""
            ipa = str(seg.get("ipa") or "").strip().strip("/")
            wipa = norm_wipa(seg.get("wiktionary_ipa"))
            si, sw = show_vars["ipa"].get(), show_vars["wipa"].get()
            if si and sw and ipa and wipa:
                return [("ipa", f"/{ipa}/"), ("wipa", wipa)]
            if si and ipa:
                return [("ipa", f"/{ipa}/")]
            if sw and wipa:
                return [("wipa", wipa)]
            if si and wipa:      # фолбэк: IPA нет — показываем Wiktionary
                return [("wipa", wipa)]
            if sw and ipa:       # фолбэк: Wiktionary нет — показываем IPA
                return [("ipa", f"/{ipa}/")]
            return []

        saved = {"text": "", "name": stem}

        def render():
            box.delete("1.0", "end")
            for bi, seg in enumerate(model["segments"]):
                if show_vars["num"].get():
                    box.insert("end", f"{str(seg.get('id', '')).zfill(2)}\n", "id")
                if audio_state != "none":
                    tag = f"seg{bi}"
                    box.insert("end", "▶  ", (tag,))
                    box.tag_configure(tag, foreground=p["accent_h"] if audio_state == "ready"
                                      else p["muted"])
                    box.tag_bind(tag, "<Button-1>", lambda e, i=bi: on_icon_click(i))
                    box.tag_bind(tag, "<Enter>", lambda e: box.configure(cursor="hand2"))
                    box.tag_bind(tag, "<Leave>", lambda e: box.configure(cursor=""))
                box.insert("end", f"{seg.get('text', '')}\n", "text")
                for key, line in trans_for(seg):
                    box.insert("end", line + "\n", key)
                if show_vars["ru"].get() and seg.get("translation"):
                    box.insert("end", f"RU: {seg['translation']}\n", ("ru",))
                if show_vars["note"].get() and seg.get("note"):
                    box.insert("end", f"NOTE: {seg['note']}\n", ("note",))
                if show_vars["tts"].get() and seg.get("tts_hint"):
                    box.insert("end", f"TTS: {seg['tts_hint']}\n", ("tts",))
                box.insert("end", "\n")
            saved["text"] = box.get("1.0", "end-1c")
            saved["name"] = name_var.get().strip()

        def line_tags(ln):
            """Теги, которыми строка была выведена (надёжнее, чем догадки по тексту)."""
            raw = box.get(f"{ln}.0", f"{ln}.end")
            tags = set(box.tag_names(f"{ln}.0"))
            m = re.match(r"\s*▶\s*", raw)
            if m:
                tags |= set(box.tag_names(f"{ln}.{m.end()}"))
            return tags

        def collect():
            """Разбирает видимое содержимое обратно в модель.

            Тип строки определяется тегом (id/ipa/wipa/ru/note/tts), а не видом текста:
            так английская фраза с «/…/» или началом «RU:» не превращается в служебную.
            """
            segs = model.get("segments", [])
            new_segs = []

            def finalize(seg):
                if seg is None:
                    return
                seg["text"] = " ".join(seg.pop("_text", []))
                if not str(seg.get("id") or "").strip():
                    seg["id"] = f"{len(new_segs) + 1:02d}"
                for k in ("ipa", "wiktionary_ipa", "translation", "note", "tts_hint"):
                    seg.setdefault(k, "")
                new_segs.append(seg)

            cur = None
            last = int(box.index("end-1c").split(".")[0])
            for ln in range(1, last + 1):
                raw = box.get(f"{ln}.0", f"{ln}.end")
                line = raw.strip()
                if not line:
                    finalize(cur)
                    cur = None
                    continue
                if cur is None:
                    bi = len(new_segs)
                    # Скрытые поля (не выведенные на экран) сохраняем как были
                    cur = dict(segs[bi]) if bi < len(segs) else {}
                    cur["_text"] = []
                tags = line_tags(ln)
                if "id" in tags and re.fullmatch(r"\d{1,4}", line) and not cur["_text"]:
                    cur["id"] = str(int(line)).zfill(2)
                    continue
                if "ru" in tags:
                    cur["translation"] = line[3:].strip() if line.startswith("RU:") else line
                elif "note" in tags:
                    cur["note"] = line[5:].strip() if line.startswith("NOTE:") else line
                elif "tts" in tags:
                    cur["tts_hint"] = line[4:].strip() if line.startswith("TTS:") else line
                elif not tags and line.startswith("RU:"):
                    cur["translation"] = line[3:].strip()
                elif not tags and line.startswith("NOTE:"):
                    cur["note"] = line[5:].strip()
                elif not tags and line.startswith("TTS:"):
                    cur["tts_hint"] = line[4:].strip()
                else:
                    line = re.sub(r"^▶\s*", "", line)
                    if "ipa" in tags:
                        cur["ipa"] = line.strip("/").strip()
                    elif "wipa" in tags:
                        cur["wiktionary_ipa"] = norm_wipa(line)
                    elif not tags and len(line) > 2 and line.startswith("/") and line.endswith("/"):
                        # Строка без тегов (например, вставлена вручную)
                        if show_vars["wipa"].get() and not show_vars["ipa"].get():
                            cur["wiktionary_ipa"] = norm_wipa(line)
                        else:
                            cur["ipa"] = line.strip("/").strip()
                    else:
                        cur["_text"].append(line)
            finalize(cur)
            model["segments"] = new_segs

        def is_dirty():
            collect()
            return (box.get("1.0", "end-1c") != saved["text"]
                    or name_var.get().strip() != saved["name"])


        def on_toggle(*_):
            collect()
            render()

        for var in show_vars.values():
            var.trace_add("write", on_toggle)

        render()

        # --- предпрослушивание фрагментов по значку ▶ ---
        play_status = tk.Label(status_row, text="", anchor="w", bg=p["app"], fg=p["muted"],
                               font=F_SMALL)
        play_status.pack(side="left")

        def default_hint():
            return {"none": "звук не создан",
                    "outdated": "аудио устарело",
                    "mismatch": "аудио не совпадает с текстом",
                    }.get(audio_state, "▶ — прослушать")

        def set_caret(visible):
            """Скрывает мигающий курсор ввода на время проигрывания."""
            try:
                box.configure(insertwidth=2 if visible else 0)
            except tk.TclError:
                pass

        def restore_caret(pos):
            try:
                if dlg.winfo_exists():
                    box.mark_set("insert", pos)
            except tk.TclError:
                pass

        def stop_audio():
            seg_player.stop()
            play_state["i"] = None
            set_caret(True)
            play_status.configure(text=default_hint())

        def start_audio(i):
            take = first_take.get(i)
            if not take:
                play_status.configure(text="нет таймингов")
                return
            # Играем первый повтор фразы — так же, как она звучит в уроке для плеера
            t0, t1 = take["t0"], take["t1"]
            try:
                ok = seg_player.play(t0, t1)
            except Exception:
                play_status.configure(text="нужна библиотека sounddevice")
                return
            if not ok:
                play_status.configure(text="не удалось запустить звук")
                return
            play_state["i"] = i
            set_caret(False)
            play_status.configure(text=f"▶ {str(i + 1).zfill(2)} — играет")

        def on_icon_click(i):
            # клик по значку не должен двигать курсор ввода
            prev_insert = box.index("insert")
            dlg.after_idle(lambda p=prev_insert: restore_caret(p))
            if audio_state == "outdated":
                play_status.configure(text="аудио устарело — создайте заново")
                return "break"
            if audio_state == "mismatch":
                play_status.configure(text="аудио не совпадает с текстом")
                return "break"
            if audio_state != "ready":
                return "break"
            if seg_player.playing and play_state["i"] == i:
                stop_audio()
                return "break"
            take = first_take.get(i)
            if not take:
                play_status.configure(text="нет таймингов")
                return "break"
            t0, t1 = take["t0"], take["t1"]
            if seg_player.loaded(mp3_path, t0, t1):
                start_audio(i)
                return "break"
            if play_state["loading"] == i:
                return "break"
            play_state["loading"] = i
            play_status.configure(text="загрузка…")

            def worker():
                try:
                    seg_player.ensure_loaded(mp3_path, t0, t1)
                    q_play.put(("loaded", i))
                except Exception as e:
                    q_play.put(("error", str(e)))

            threading.Thread(target=worker, daemon=True).start()
            return "break"

        def poll_play():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            try:
                while True:
                    msg = q_play.get_nowait()
                    if msg[0] == "loaded":
                        play_state["loading"] = None
                        start_audio(msg[1])
                    elif msg[0] == "error":
                        play_state["loading"] = None
                        set_caret(True)
                        play_status.configure(text="не удалось загрузить звук: " + msg[1][:60])
            except queue.Empty:
                pass
            if play_state["i"] is not None and not seg_player.playing:
                play_state["i"] = None
                set_caret(True)
                play_status.configure(text=default_hint())
            dlg.after(120, poll_play)

        play_status.configure(text=default_hint())
        dlg.after(120, poll_play)

        def close_editor(force=False):
            if not force and is_dirty():
                choice = ask_save_changes(dlg, P())
                if choice == "cancel":
                    return
                if choice == "save" and not save("save"):
                    return
            seg_player.close()
            dlg.destroy()

        def rename_audio(old_ss, new_ss):
            """Переименовывает готовое аудио вместе с .ss, чтобы его не пришлось создавать заново."""
            try:
                old_mp3 = mp3_for(old_ss)
                new_mp3 = mp3_for(new_ss)
                if old_mp3 != new_mp3 and old_mp3.exists() and not new_mp3.exists():
                    old_mp3.replace(new_mp3)
                    old_tl = sp.timeline_path(old_mp3)
                    if old_tl.exists():
                        old_tl.replace(sp.timeline_path(new_mp3))
            except OSError as e:
                log_event(f"Не удалось переименовать аудио: {e}")

        dlg.protocol("WM_DELETE_WINDOW", close_editor)

        def save(mode="save"):
            nonlocal path, stem
            if not box.get("1.0", "end-1c").strip():
                warn("Текст пуст — сохранять нечего.", parent=dlg)
                return False
            collect()
            model["metadata"] = model.get("metadata", {})
            model["metadata"]["title"] = name_var.get().strip() or stem
            body = json.dumps(model, ensure_ascii=False, indent=2)

            if mode == "as":
                suggested = f"{_clean_name(stem)}{Path(path).suffix}"
                picked = filedialog.asksaveasfilename(
                    parent=dlg, title="Сохранить как", defaultextension=".ss",
                    initialdir=str(Path(path).parent), initialfile=suggested,
                    filetypes=[("Файлы Shadowing Studio", "*.ss"), ("Все файлы", "*.*")])
                if not picked:
                    return False
                target = Path(picked)
                if target.suffix.lower() != ".ss":
                    target = target.with_suffix(".ss")
            elif mode == "version":
                base = Path(path)
                name = _clean_name(base.stem)
                target = base.with_name(f"{name}{base.suffix}")
                k = 2
                while target.exists():
                    target = base.with_name(f"{name}_{k}{base.suffix}")
                    k += 1
            else:
                base = Path(path)
                new_stem = _clean_name(base.stem)
                if new_stem == base.stem:
                    target = base
                else:
                    target = base.with_name(f"{new_stem}{base.suffix}")
                    k = 2
                    while target.exists():
                        target = base.with_name(f"{new_stem}_{k}{base.suffix}")
                        k += 1

            try:
                atomic_write_text(target, body, backup=True)
            except Exception as e:
                err(f"Не удалось сохранить: {e}", "Ошибка", parent=dlg)
                return False
            old_path = Path(path)
            if target != old_path:
                rename_audio(old_path, target)
                old_s = str(old_path)
                if old_s in files:
                    files[files.index(old_s)] = str(target)
                else:
                    add_paths([str(target)])
                path, stem = str(target), target.stem
                name_var.set(stem)
                _update_name_preview()
            saved["text"] = box.get("1.0", "end-1c")
            saved["name"] = name_var.get().strip()
            close_editor(force=True)
            refresh_list()
            return True

        def _ctrl_s(_e=None):
            save("save")
            return "break"

        box.bind("<Control-s>", _ctrl_s)
        dlg.bind("<Control-s>", _ctrl_s)

        ttk.Button(row, text="Отмена", command=close_editor).pack(side="right")
        ttk.Button(row, text="Сохранить", style="Accent.TButton",
                   command=lambda: save("save")).pack(side="right", padx=8)
        ttk.Button(row, text="Сохранить версию",
                   command=lambda: save("version")).pack(side="right")
        ttk.Button(row, text="Сохранить как",
                   command=lambda: save("as")).pack(side="right", padx=8)
        box.focus_set()

    def remove_files():
        input_dir = BASE / "input"
        sel = [int(i) for i in tree.selection()]
        if not sel:
            return
        hidden_here = [i for i in sel if Path(files[i]).parent == input_dir]
        note = ("\n\nФайлы из папки input будут скрыты из списка — вернуть их можно кнопкой 👁."
                if hidden_here else "")
        if not ask_confirm(root, P(), f"Убрать из списка файлов: {len(sel)}?{note}"):
            return
        for idx in reversed(sel):
            f = Path(files[idx])
            if f.parent == input_dir:
                hidden_input.add(f.name)
            files.pop(idx)
        refresh_list()

    def on_tree_delete(_event):
        remove_files()
        return "break"

    def select_all_files(_event=None):
        tree.selection_set(tree.get_children())
        return "break"

    def reveal_file(i):
        f = Path(files[i])
        try:
            if os.name == 'nt':
                subprocess.Popen(['explorer', f'/select,{f}'])
            else:
                folder = f.parent
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(folder)])
        except Exception as e:
            log_line(f"Не удалось открыть папку: {e}")

    def show_context_menu(event):
        row = tree.identify_row(event.y)
        if not row:
            return
        if row not in tree.selection():
            tree.selection_set(row)
        i = int(row)
        p = P()
        m = tk.Menu(root, tearoff=0, bg=p["panel"], fg=p["text"],
                    activebackground=p["accent"], activeforeground=p["white"], bd=0)
        m.add_command(label="Открыть плеер", command=lambda: open_player(i))
        m.add_command(label="Редактировать текст", command=lambda: open_editor(files[i]))
        m.add_separator()
        m.add_command(label="Сгенерировать IPA", command=lambda: start_ipa_generation(i))
        m.add_command(label="Описание урока (DeepSeek)", command=lambda: generate_summaries([i]))
        m.add_command(label="Собрать аудио", command=lambda: start([i]))
        m.add_command(label="Собрать всё сразу", command=lambda: run_all_pipeline())
        m.add_command(label="Предпросмотр урока", command=lambda: preview_like_phone())
        m.add_separator()
        m.add_command(label="Показать в проводнике", command=lambda: reveal_file(i))
        m.add_command(label="Скрыть из списка", command=lambda: remove_files())
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                m.grab_release()
            except tk.TclError:
                pass

    dz.bind("<Button-1>", lambda e: add_files())

    tree.bind("<Button-1>", on_tree_press)
    tree.bind("<Double-Button-1>", on_tree_double)
    tree.bind("<Motion>", on_tree_motion)
    tree.bind("<Delete>", on_tree_delete)
    tree.bind("<Control-a>", select_all_files)
    tree.bind("<Button-3>", show_context_menu)

    right = frame(main, bg="app")
    right.grid(row=0, column=1, sticky="nsew", padx=(7, 0))

    set_panel, sbody = panel(right, "Настройки")
    set_panel.pack(fill="x")
    sbody.columnconfigure(1, weight=1)

    engine_var = tk.StringVar(value=settings["engine"])
    label(sbody, "Движок").grid(row=0, column=0, sticky="w", pady=5)
    engine_cb = ttk.Combobox(sbody, textvariable=engine_var, values=list(ENGINES.keys()), state="readonly")
    engine_cb.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(14, 0))

    fav_voices = set(settings.get("fav_voices") or [])
    voice_var = tk.StringVar(value=settings["voice"])
    label(sbody, "Голос").grid(row=1, column=0, sticky="w", pady=5)

    def get_favs():
        return fav_voices

    def set_favs(new_set):
        fav_voices.clear()
        fav_voices.update(new_set)
        collect_settings()
        save_settings(settings)

    def get_preview(name):
        eng = engine_var.get()
        if eng == "ElevenLabs":
            return eleven_previews.get(name)
        if eng == "Kokoro (локально)":
            p = kokoro_tts.preview_path(name)
            return str(p) if p else None
        p = edge_previews.get(name)
        return str(p) if p else None

    def on_preview_click(name, url_or_path):
        def worker():
            try:
                if str(url_or_path).startswith("http"):
                    preview_player.play_url(name, url_or_path)
                else:
                    preview_player.play_file(name, url_or_path)
                q_prev.put(("ok", name))
            except Exception as e:
                q_prev.put(("err", name, str(e)))
        threading.Thread(target=worker, daemon=True).start()

    q_prev = queue.Queue()

    voice_picker = VoicePicker(sbody, VOICES, voice_var, get_favs, set_favs, P,
                               on_preview=on_preview_click, get_preview=get_preview,
                               bg_key="panel")
    voice_picker.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(14, 0))

    eleven_row = frame(sbody, bg="panel")
    eleven_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
    eleven_row.columnconfigure(1, weight=1)

    key_status = tk.StringVar(value="ключ не задан" if not eleven_key else "ключ задан")
    label(eleven_row, text="ElevenLabs API-ключ").grid(row=0, column=0, sticky="w")
    key_lbl = reg(tk.Label(eleven_row, textvariable=key_status, anchor="w", bd=0),
                  bg="panel", fg="muted")
    key_lbl.grid(row=0, column=1, sticky="w", padx=(10, 0))

    def edit_eleven_key():
        nonlocal eleven_key
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Ключ ElevenLabs")
        dlg.configure(bg=p["app"])
        dlg.geometry("560x180")
        dlg.resizable(False, False)
        dlg.transient(root)
        tk.Label(dlg, text="Вставьте API-ключ ElevenLabs (он хранится вне папки проекта):",
                 bg=p["app"], fg=p["text"], font=F_UI, anchor="w").pack(fill="x", padx=18, pady=(16, 6))
        var = tk.StringVar(value=eleven_key)
        ent = ttk.Entry(dlg, textvariable=var, show="•")
        ent.pack(fill="x", padx=18, pady=(0, 8))
        ent.focus_set()

        def do_save():
            nonlocal eleven_key
            eleven_key = var.get().strip()
            save_eleven_key(eleven_key)
            rebuild_local_vault(settings)   # если мастер-пароль уже задан
            key_status.set("ключ задан" if eleven_key else "ключ не задан")
            dlg.destroy()

        row_btns = tk.Frame(dlg, bg=p["app"])
        row_btns.pack(fill="x", padx=18, pady=10)
        ttk.Button(row_btns, text="Отмена", command=dlg.destroy).pack(side="right")
        ttk.Button(row_btns, text="Сохранить", style="Accent.TButton",
                   command=do_save).pack(side="right", padx=8)

    ttk.Button(eleven_row, text="Ключ…", command=edit_eleven_key).grid(row=0, column=2, sticky="e")

    refresh_btn = ttk.Button(eleven_row, text="Обновить список")
    refresh_btn.grid(row=0, column=3, sticky="e", padx=(6, 0))

    # Новый голос через Voice Design (на free-тарифе — только на сайте ElevenLabs)
    vd_btn = ttk.Button(eleven_row, text="Создать голос…",
                        command=lambda: voice_design_dialog())
    vd_btn.grid(row=1, column=4, sticky="e", padx=(6, 0), pady=(6, 0))

    # Эмоции: тег audio_tags из .ss ставится перед текстом фразы
    emotions_var = tk.BooleanVar(value=bool(settings.get("eleven_emotions", False)))
    emotions_cb = CheckButton(eleven_row, "Эмоции (audio_tags)", emotions_var, P, bg_key="panel")
    emotions_cb.grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))

    # Модель озвучки: v3 понимает теги эмоций, остальные — нет
    model_var = tk.StringVar(value=settings.get("eleven_model") or "eleven_multilingual_v2")
    label(eleven_row, text="Модель").grid(row=2, column=0, sticky="w", pady=(6, 0))
    model_cb = ttk.Combobox(eleven_row, textvariable=model_var, state="readonly")
    model_cb.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(10, 0), pady=(6, 0))

    def model_names():
        return [f"{name} ({mid})" for mid, name in eleven_models.items()]

    def model_id_from_label(label_text):
        for mid, name in eleven_models.items():
            if f"{name} ({mid})" == label_text:
                return mid
        return label_text

    def model_label_from_id(mid):
        name = eleven_models.get(mid)
        return f"{name} ({mid})" if name else mid

    def refresh_model_list():
        names = model_names()
        model_cb.configure(values=names)
        cur = model_var.get()
        if cur not in names:
            model_var.set(model_label_from_id(settings.get("eleven_model") or "eleven_multilingual_v2")
                          if model_label_from_id(settings.get("eleven_model") or "") in names
                          else (names[0] if names else ""))

    # --- Kokoro: локальная озвучка (отдельный Python 3.12 в папке приложения) ---
    kokoro_row = frame(sbody, bg="panel")
    kokoro_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
    kokoro_row.grid_remove()
    kokoro_row.columnconfigure(1, weight=1)
    kk_status_var = tk.StringVar(value="")
    label(kokoro_row, "Kokoro", fg="muted", font=F_SMALL).grid(row=0, column=0, sticky="w")
    kk_status_lbl = reg(tk.Label(kokoro_row, textvariable=kk_status_var, anchor="w", bd=0,
                                 justify="left", wraplength=420, font=F_SMALL),
                        bg="panel", fg="muted")
    kk_status_lbl.grid(row=0, column=1, columnspan=2, sticky="w", padx=(10, 0))
    kk_btn = ttk.Button(kokoro_row, text="Установить…", command=lambda: install_kokoro())
    kk_btn.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
    # Смешивание голосов: тембр = (1−доля)·основной + доля·второй
    kk_mix_names = kokoro_tts.voices_list()
    kk_mix_var = tk.BooleanVar(value=bool(settings.get("kokoro_mix_on", False)))
    kk_mix_cb = CheckButton(kokoro_row, "Смешивать два голоса", kk_mix_var, P, bg_key="panel")
    kk_mix_cb.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
    kk_mix_box = frame(kokoro_row, bg="panel")
    kk_mix_box.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(4, 0))
    kk_mix_box.columnconfigure(1, weight=1)
    label(kk_mix_box, "Второй голос", fg="muted", font=F_SMALL).grid(row=0, column=0, sticky="w")
    kk_mix_voice_var = tk.StringVar(
        value=settings.get("kokoro_mix_voice")
        if settings.get("kokoro_mix_voice") in kk_mix_names else kk_mix_names[1])
    kk_mix_cb2 = ttk.Combobox(kk_mix_box, textvariable=kk_mix_voice_var,
                              values=kk_mix_names, state="readonly")
    kk_mix_cb2.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(10, 0))
    try:
        _kk_pct0 = int(round(float(settings.get("kokoro_mix_pct") or 50)))
    except (TypeError, ValueError):
        _kk_pct0 = 50
    _kk_pct0 = max(5, min(95, _kk_pct0))
    kk_mix_pct_var = tk.DoubleVar(value=float(_kk_pct0))
    kk_mix_pct_lbl_var = tk.StringVar(value=f"{_kk_pct0} %")
    label(kk_mix_box, "Доля второго", fg="muted", font=F_SMALL).grid(row=1, column=0, sticky="w",
                                                                  pady=(4, 0))
    kk_mix_scale = ttk.Scale(kk_mix_box, from_=5, to=95, orient="horizontal",
                             variable=kk_mix_pct_var,
                             command=lambda v: kk_mix_pct_lbl_var.set(
                                 f"{int(round(float(v)))} %"))
    kk_mix_scale.grid(row=1, column=1, sticky="ew", padx=(10, 8), pady=(4, 0))
    reg(tk.Label(kk_mix_box, textvariable=kk_mix_pct_lbl_var, width=5, anchor="e", bd=0),
        bg="panel", fg="muted").grid(row=1, column=2, sticky="e", pady=(4, 0))
    kk_mix_btn = ttk.Button(kk_mix_box, text="▶ Послушать смесь", command=lambda: kk_play_mix())
    kk_mix_btn.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
    kk_q = queue.Queue()
    kk_job = {"running": False}

    def kk_mix_update(*_):
        on = bool(kk_mix_var.get())
        kk_mix_cb2.configure(state="readonly" if on else "disabled")
        try:
            kk_mix_scale.state(["!disabled"] if on else ["disabled"])
        except tk.TclError:
            pass
        kk_mix_btn.configure(state="normal" if on else "disabled")

    def kk_play_mix():
        a = voice_var.get()
        b = kk_mix_voice_var.get()
        try:
            pct = int(round(float(kk_mix_pct_var.get())))
        except (TypeError, ValueError, tk.TclError):
            pct = 50
        pct = max(5, min(95, pct))
        spec = kokoro_tts.mix_spec(a, (b, pct))
        tag = hashlib.sha1(spec.encode("utf-8")).hexdigest()[:10]
        name = f"kk_mix_{tag}"

        def worker():
            try:
                if not kokoro_tts.installed():
                    raise RuntimeError("Kokoro не установлен — нажмите «Установить…»")
                out = kokoro_tts.PREVIEW_DIR / f"{name}.wav"
                if not out.exists():
                    kokoro_tts.synthesize([(name, kokoro_tts.PREVIEW_TEXT)], spec, 1.0,
                                          kokoro_tts.PREVIEW_DIR)
                on_preview_click("kokoro-mix", str(out))
            except Exception as e:
                log_line(f"⚠ Не удалось озвучить смесь голосов: {e}", "err")

        threading.Thread(target=worker, daemon=True).start()

    kk_mix_var.trace_add("write", lambda *_: kk_mix_update())
    kk_mix_update()

    def kk_update_status():
        if kk_job["running"]:
            return
        if kokoro_tts.installed():
            kk_status_var.set("установлен — работает без интернета")
            kk_btn.configure(text="Проверить", state="normal")
        else:
            kk_status_var.set("не установлен: нужен интернет один раз (~380 МБ)")
            kk_btn.configure(text="Установить…", state="normal")

    def install_kokoro():
        if kk_job["running"]:
            return
        kk_job["running"] = True
        kk_btn.configure(text="Установка…", state="disabled")
        kk_status_var.set("Начинаю установку Kokoro…")
        log_line("⬇ Установка Kokoro (локальная озвучка)…")

        def worker():
            cancel = threading.Event()
            kk_job["cancel"] = cancel
            try:
                kokoro_tts.install(lambda t, f=None: kk_q.put(("p", t, f)), cancel)
                kk_q.put(("done", None, None))
            except Exception as e:
                kk_q.put(("err", str(e), None))

        threading.Thread(target=worker, daemon=True).start()

    def poll_kokoro():
        try:
            while True:
                m = kk_q.get_nowait()
                if m[0] == "p":
                    kk_status_var.set(str(m[1])[:80])
                    if not str(m[1]).startswith("Скачиваю"):
                        log_line("  " + str(m[1]))
                elif m[0] == "done":
                    kk_job["running"] = False
                    log_line("✔ Kokoro установлен.")
                    kk_update_status()
                elif m[0] == "err":
                    kk_job["running"] = False
                    log_line(f"⚠ Установка Kokoro не удалась: {m[1]}", "err")
                    kk_status_var.set("ошибка установки — подробности в журнале")
                    kk_btn.configure(text="Повторить", state="normal")
        except queue.Empty:
            pass
        root.after(200, poll_kokoro)

    def apply_eleven_voices(new_map, new_previews):
        nonlocal eleven_map, eleven_previews
        if not new_map: return
        eleven_map = dict(new_map)
        eleven_previews = dict(new_previews)
        settings["eleven_voices_cache"] = dict(new_map)
        settings["eleven_previews"] = dict(new_previews)
        save_settings(settings)
        if engine_var.get() == "ElevenLabs":
            want = settings.get("eleven_voice")
            names = list(eleven_map.keys())
            cur = voice_var.get()
            if cur not in names:
                cur = want if want in names else names[0]
            voice_picker.set_voices(names)
            voice_var.set(cur)

    def refresh_eleven_voices_async(show_errors=True):
        if not eleven_key: return
        refresh_btn.configure(state="disabled")
        mid = model_id_from_label(model_var.get())

        def worker():
            try:
                new_map, new_prev = fetch_british_voices(eleven_key, mid)
                q_voices.put(("ok", new_map, new_prev))
            except Exception as e:
                q_voices.put(("err", f"{e}"))
            try:
                models = fetch_eleven_models(eleven_key)
                if models:
                    q_voices.put(("models", dict(models)))
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    q_voices = queue.Queue()
    refresh_btn.configure(command=lambda: refresh_eleven_voices_async(True))

    def poll_voices():
        try:
            while True:
                m = q_voices.get_nowait()
                refresh_btn.configure(state="normal")
                if m[0] == "ok":
                    if m[1]: apply_eleven_voices(m[1], m[2])
                    else: log_line("⚠ В аккаунте ElevenLabs не найдено британских голосов для этой модели.")
                elif m[0] == "models":
                    eleven_models.clear()
                    eleven_models.update(m[1])
                    settings["eleven_models_cache"] = dict(eleven_models)
                    save_settings(settings)
                    refresh_model_list()
                elif m[0] == "err":
                    log_line(f"⚠ Не удалось получить список голосов ElevenLabs: {m[1]}")
        except queue.Empty:
            pass
        root.after(200, poll_voices)

    def voice_design_dialog():
        """Новый голос (Voice Design): промт → 3 превью → сохранить в My Voices."""
        if not eleven_key:
            warn("Сначала задайте ключ ElevenLabs — кнопка «Ключ…» или окно «Токены».")
            return
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Создать голос (Voice Design)")
        dlg.configure(bg=p["app"])
        dlg.resizable(False, False)
        dlg.transient(root)
        tk.Label(dlg, text="Опишите голос словами — ElevenLabs сделает 3 варианта. Понравившийся\n"
                           "сохранится в My Voices и сразу появится в списке британских голосов.\n"
                           "На бесплатном тарифе создание через API закрыто: откройте Voice Design\n"
                           "на сайте, сохраните голос в My Voices и нажмите «Проверить новые голоса».",
                 bg=p["app"], fg=p["text"], font=F_UI, anchor="w", justify="left",
                 wraplength=560).pack(fill="x", padx=18, pady=(16, 8))
        tk.Label(dlg, text="Описание голоса", bg=p["app"], fg=p["muted"], font=F_SMALL,
                 anchor="w").pack(fill="x", padx=18)
        desc_box = tk.Text(dlg, height=3, wrap="word", bd=0, relief="flat", font=F_UI,
                           padx=8, pady=6, bg=p["input"], fg=p["text"],
                           insertbackground=p["text"], selectbackground=p["sel"],
                           highlightthickness=1, highlightbackground=p["border"],
                           highlightcolor=p["accent"])
        desc_box.insert("1.0", "A clear, natural British voice with a modern RP accent, "
                               "warm and friendly, calm conversational pace.")
        desc_box.pack(fill="x", padx=18, pady=(2, 8))

        btns1 = tk.Frame(dlg, bg=p["app"])
        btns1.pack(fill="x", padx=18)
        gen_btn = ttk.Button(btns1, text="Сгенерировать 3 превью (API)",
                             command=lambda: run_design())
        gen_btn.pack(side="left")
        btns2 = tk.Frame(dlg, bg=p["app"])
        btns2.pack(fill="x", padx=18, pady=(6, 0))
        site_btn = ttk.Button(btns2, text="Открыть Voice Design на сайте",
                              command=lambda: open_site())
        site_btn.pack(side="left")
        check_btn = ttk.Button(btns2, text="Проверить новые голоса",
                               command=lambda: run_fetch())
        check_btn.pack(side="left", padx=(8, 0))

        status_var = tk.StringVar(value="")
        status_lbl = tk.Label(dlg, textvariable=status_var, bg=p["app"], fg=p["muted"],
                              font=F_SMALL, anchor="w", justify="left", wraplength=560)
        status_lbl.pack(fill="x", padx=18, pady=(10, 4))

        prev_frame = tk.Frame(dlg, bg=p["app"])
        prev_frame.pack(fill="x", padx=18, pady=(2, 0))

        save_row = tk.Frame(dlg, bg=p["app"])
        save_row.pack(fill="x", padx=18, pady=(10, 0))
        tk.Label(save_row, text="Имя голоса", bg=p["app"], fg=p["muted"],
                 font=F_SMALL).pack(side="left")
        name_var = tk.StringVar(value="British Voice")
        ttk.Entry(save_row, textvariable=name_var, width=24).pack(side="left", padx=(8, 0))
        save_btn = ttk.Button(save_row, text="Сохранить в My Voices", state="disabled",
                              command=lambda: run_save())
        save_btn.pack(side="left", padx=(10, 0))

        bottom = tk.Frame(dlg, bg=p["app"])
        bottom.pack(fill="x", padx=18, pady=(12, 14))
        ttk.Button(bottom, text="Закрыть", command=dlg.destroy).pack(side="right")

        qd = queue.Queue()
        st = {"busy": False, "previews": [], "paths": [], "text": "", "desc": "",
              "selected": -1, "pick_btns": [], "known": set(eleven_map.values())}

        def set_status(text, ok=None):
            try:
                if not dlg.winfo_exists():
                    return
                status_var.set(text)
                if ok is None:
                    status_lbl.configure(fg=p["muted"])
                else:
                    fail = "#e05c5c" if state["theme"] == "dark" else "#c0392b"
                    status_lbl.configure(fg=(p["text"] if ok else fail))
            except tk.TclError:
                pass

        def set_busy(flag):
            st["busy"] = flag
            try:
                if not dlg.winfo_exists():
                    return
                gen_btn.configure(state="disabled" if flag else "normal")
                check_btn.configure(state="disabled" if flag else "normal")
                can_save = (not flag) and st["selected"] >= 0 and bool(name_var.get().strip())
                save_btn.configure(state="normal" if can_save else "disabled")
            except tk.TclError:
                pass

        def pick_new_voice(name):
            # Новый голос сразу выбираем в списке голосов правой панели
            try:
                if engine_var.get() == "ElevenLabs":
                    voice_var.set(name)
                    collect_settings()
                    save_settings(settings)
            except Exception:
                pass

        def render_previews():
            for w in prev_frame.winfo_children():
                w.destroy()
            st["pick_btns"] = []
            st["selected"] = -1
            for i, pv in enumerate(st["previews"]):
                row = tk.Frame(prev_frame, bg=p["panel"])
                row.pack(fill="x", pady=2)
                dur = pv.get("duration") or 0
                title = f"Вариант {i + 1}" + (f" · {dur:.1f} с" if dur else "")
                tk.Label(row, text=title, bg=p["panel"], fg=p["text"], font=F_UI,
                         width=20, anchor="w").pack(side="left", padx=(8, 6), pady=4)
                ttk.Button(row, text="▶ Прослушать",
                           command=lambda k=i: play_preview(k)).pack(side="left", padx=(0, 6), pady=4)
                pick = ttk.Button(row, text="Выбрать", command=lambda k=i: pick_preview(k))
                pick.pack(side="left", pady=4)
                st["pick_btns"].append(pick)
            set_busy(False)

        def pick_preview(i):
            st["selected"] = i
            for j, b in enumerate(st["pick_btns"]):
                try:
                    b.configure(text=("✓ Выбран" if j == i else "Выбрать"))
                except tk.TclError:
                    pass
            set_busy(False)
            msg = f"Выбран вариант {i + 1} — нажмите «Сохранить в My Voices»."
            if st["text"]:
                msg += f"\nПревью-текст: «{st['text']}»"
            set_status(msg, True)

        def play_preview(i):
            if i >= len(st["paths"]):
                return
            key = f"vd:{st['previews'][i]['id']}"

            def worker():
                try:
                    preview_player.play_file(key, st["paths"][i])
                except Exception as e:
                    qd.put(("status", f"⚠ Не удалось воспроизвести превью: {e}"))

            threading.Thread(target=worker, daemon=True).start()

        def run_design():
            if st["busy"]:
                return
            desc = desc_box.get("1.0", "end").strip()
            if len(desc) < 8:
                set_status("Опишите голос словами: акцент, пол, возраст, характер.", False)
                return
            st["desc"] = desc
            set_busy(True)
            set_status("Генерирую 3 варианта… это может занять 10–40 секунд.")

            def worker():
                try:
                    model_id, previews, text = eleven_design_voice(eleven_key, desc)
                    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                    paths = []
                    for pv in previews:
                        safe = re.sub(r"[^\w-]+", "_", pv["id"])[:40]
                        fp = PREVIEW_DIR / f"vd_{safe}.mp3"
                        fp.write_bytes(pv["audio"])
                        paths.append(str(fp))
                except Exception as e:
                    qd.put(("design_err", str(e)))
                    return
                qd.put(("design_ok", model_id, previews, paths, text))

            threading.Thread(target=worker, daemon=True).start()

        def run_save():
            if st["busy"] or st["selected"] < 0:
                return
            name = name_var.get().strip()
            if not name:
                set_status("Введите имя голоса.", False)
                return
            pv = st["previews"][st["selected"]]
            desc = st["desc"]
            labels = {"accent": "British", "language": "en"} if _BRIT_DESC_RE.search(desc) else None
            mid = model_id_from_label(model_var.get())
            known = set(eleven_map.values())
            set_busy(True)
            set_status("Сохраняю голос в My Voices…")

            def worker():
                try:
                    voice = eleven_save_generated_voice(eleven_key, pv["id"], name, desc,
                                                        labels=labels)
                except Exception as e:
                    qd.put(("save_err", str(e)))
                    return
                saved_name = (voice or {}).get("name") or name
                try:
                    new_map, new_prev = fetch_british_voices(eleven_key, mid)
                    new_names = [n for n, vid in new_map.items() if vid not in known]
                except Exception:
                    new_map, new_prev, new_names = {}, {}, []
                qd.put(("saved", saved_name, new_map, new_prev, new_names))

            threading.Thread(target=worker, daemon=True).start()

        def run_fetch():
            if st["busy"]:
                return
            mid = model_id_from_label(model_var.get())
            known = set(st["known"])
            set_busy(True)
            set_status("Обновляю список голосов ElevenLabs…")

            def worker():
                try:
                    new_map, new_prev = fetch_british_voices(eleven_key, mid)
                except Exception as e:
                    qd.put(("fetch_err", f"⚠ Не удалось получить список голосов: {e}"))
                    return
                new_names = [n for n, vid in new_map.items() if vid not in known]
                qd.put(("fetch_ok", new_map, new_prev, new_names))

            threading.Thread(target=worker, daemon=True).start()

        def open_site():
            st["known"] = set(eleven_map.values())
            try:
                webbrowser.open(ELEVEN_VOICE_DESIGN_URL)
                set_status("Открыл Voice Design в браузере. Сохраните понравившийся вариант в "
                           "My Voices, вернитесь сюда и нажмите «Проверить новые голоса».")
            except Exception as e:
                set_status(f"Не удалось открыть браузер: {e}", False)

        def poll_dlg():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            try:
                while True:
                    m = qd.get_nowait()
                    if m[0] == "design_ok":
                        st["previews"], st["paths"], st["text"] = m[2], m[3], m[4]
                        render_previews()
                        set_status(f"Готово: 3 варианта (модель {m[1]}). Прослушайте и выберите лучший.")
                    elif m[0] in ("design_err", "save_err", "fetch_err"):
                        set_busy(False)
                        set_status(m[1], False)
                    elif m[0] == "fetch_ok":
                        if m[1]:
                            apply_eleven_voices(m[1], m[2])
                            st["known"] = set(m[1].values())
                        new_names = m[3]
                        if new_names and new_names[-1] in eleven_map:
                            pick_new_voice(new_names[-1])
                            set_status(f"✓ Новый голос «{new_names[-1]}» добавлен в список и выбран.",
                                       True)
                        else:
                            set_status("Новых британских голосов не найдено. Если создали на сайте — "
                                       "проверьте, что голос сохранён в My Voices и в описании есть "
                                       "«British» (например: British RP accent).", False)
                        set_busy(False)
                    elif m[0] == "saved":
                        saved_name, new_map, new_prev, new_names = m[1], m[2], m[3], m[4]
                        if new_map:
                            apply_eleven_voices(new_map, new_prev)
                        st["known"] = set(eleven_map.values())
                        pick = saved_name if saved_name in eleven_map else (
                            new_names[-1] if new_names and new_names[-1] in eleven_map else "")
                        if pick:
                            pick_new_voice(pick)
                            set_status(f"✓ Голос «{pick}» сохранён в My Voices и выбран в списке.", True)
                        else:
                            set_status(f"✓ Голос «{saved_name}» сохранён в My Voices. "
                                       "Чтобы выбрать его, нажмите «Обновить список».", True)
                        st["selected"] = -1
                        for b in st["pick_btns"]:
                            try:
                                b.configure(text="Выбрать")
                            except tk.TclError:
                                pass
                        set_busy(False)
                    elif m[0] == "status":
                        set_status(m[1])
            except queue.Empty:
                pass
            try:
                dlg.after(150, poll_dlg)
            except tk.TclError:
                pass

        name_var.trace_add("write", lambda *_: set_busy(False))
        poll_dlg()

    def import_audio_dialog():
        """Урок из аудио/видео и текста: распознать речь, разметить фразы, собрать .ss."""
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not find_ffmpeg():
            err("Не найден ffmpeg — он нужен, чтобы читать и резать аудио.")
            return
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Урок из аудио/видео и текста")
        dlg.configure(bg=p["app"])
        dlg.transient(root)
        dlg.geometry("1040x610")
        dlg.minsize(880, 580)
        dlg.resizable(True, True)

        def stage_geom(name):
            """Высота окна под шаг: выбор файла — компактнее, проверка фраз — выше."""
            try:
                dlg.geometry("1040x760" if name == "review" else "1040x610")
            except tk.TclError:
                pass

        audio_var = tk.StringVar()
        text_var = tk.StringVar()
        title_var = tk.StringVar()
        has_ds = bool(load_deepseek_key())
        tr_var = tk.BooleanVar(value=has_ds)
        ipa_var = tk.BooleanVar(value=True)
        nt_var = tk.BooleanVar(value=False)

        st = {"stage": "setup", "busy": False, "cancel": threading.Event(),
              "items": [], "segs": [], "doc": None, "audio": "", "text": "",
              "duration": 0.0, "summary": {}, "provider": "", "review_f": None,
              "go_back": None, "build_clicked": None,
              "full_path": "", "full_dur": 0.0, "full_env": [], "full_job": None,
              "frag": None, "frag_drag": None, "full_bars": [], "full_ids": {},
              "play": None, "frag_pos": 0.0, "fscale_sync": False, "tick": None,
              "frag_view": None, "undo": [], "undo_fn": None}
        PLAYHEAD = "#e8a04c"
        qd = queue.Queue()

        top = tk.Frame(dlg, bg=p["app"])
        top.pack(fill="both", expand=True, padx=18, pady=(14, 0))
        status_var = tk.StringVar(value="")
        status_lbl = tk.Label(dlg, textvariable=status_var, bg=p["app"], fg=p["muted"],
                              font=F_SMALL, anchor="w", justify="left", wraplength=900)
        status_lbl.pack(fill="x", padx=18, pady=(8, 2))
        pbar = ttk.Progressbar(dlg, mode="indeterminate")
        btn_row = tk.Frame(dlg, bg=p["app"])
        btn_row.pack(fill="x", padx=18, pady=(8, 14))

        def set_status(text, ok=None):
            try:
                if not dlg.winfo_exists():
                    return
                status_var.set(text)
                if ok is None:
                    status_lbl.configure(fg=p["muted"])
                else:
                    fail = "#e05c5c" if state["theme"] == "dark" else "#c0392b"
                    status_lbl.configure(fg=(p["text"] if ok else fail))
            except tk.TclError:
                pass

        def set_buttons(specs):
            for w in btn_row.winfo_children():
                w.destroy()
            for text, cmd, style in reversed(specs):
                kw = {"style": style} if style else {}
                ttk.Button(btn_row, text=text, command=cmd, **kw).pack(side="right", padx=(8, 0))

        def bar_on():
            try:
                pbar.pack(fill="x", padx=18, pady=(0, 2))
                pbar.start(12)
            except tk.TclError:
                pass

        def bar_off():
            try:
                pbar.stop()
                pbar.pack_forget()
            except tk.TclError:
                pass

        # --- шаг 1: файл, фрагмент, параметры ---
        setup_f = tk.Frame(top, bg=p["app"])
        setup_f.columnconfigure(1, weight=1)
        tk.Label(setup_f, anchor="w", justify="left", bg=p["app"], fg=p["muted"], font=F_SMALL,
                 text="Шаг 1 из 2: выберите аудио, видео или текст (при желании — только "
                      "фрагмент записи), затем нажмите «Распознать и разметить».").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        def pick_path(var, title_, types):
            f = filedialog.askopenfilename(parent=dlg, title=title_, filetypes=types)
            if f:
                var.set(f)
                # Название подставляем только для .txt: у .ss своё title в metadata
                if (var is text_var and Path(f).suffix.lower() != ".ss"
                        and not title_var.get().strip()):
                    title_var.set(Path(f).stem)
                if var is audio_var and bool(nt_var.get()) and not title_var.get().strip():
                    title_var.set(Path(f).stem)

        def add_row(r, text, var, title_, types):
            tk.Label(setup_f, text=text, bg=p["app"], fg=p["muted"], font=F_UI,
                     anchor="w").grid(row=r, column=0, sticky="w", pady=4)
            box = tk.Frame(setup_f, bg=p["app"])
            box.grid(row=r, column=1, sticky="ew", padx=(10, 0), pady=4)
            ent = ttk.Entry(box, textvariable=var)
            ent.pack(side="left", fill="x", expand=True)
            btn = ttk.Button(box, text="Выбрать…", width=10,
                             command=lambda: pick_path(var, title_, types))
            btn.pack(side="left", padx=(8, 0))
            return ent, btn

        add_row(1, "Аудио/видео", audio_var, "Аудио- или видеофайл с голосом",
                [("Аудио и видео", "*.mp3 *.wav *.m4a *.aac *.ogg *.opus *.flac *.wma "
                                   "*.mp4 *.webm *.mkv *.mov *.avi *.m4v *.ts *.3gp *.flv"),
                 ("Все файлы", "*.*")])
        text_w = add_row(2, "Текст", text_var, "Текст урока (.txt или .ss)",
                         [("Текст и .ss", "*.txt *.text *.md *.ss"), ("Все файлы", "*.*")])
        text_hint_lbl = tk.Label(
            setup_f, text=".txt: каждая непустая строка — отдельная фраза; подойдёт и .ss",
            bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w")
        text_hint_lbl.grid(row=3, column=1, sticky="w", padx=(10, 0), pady=(0, 4))
        CheckButton(
            setup_f,
            "Текста нет — взять текст из распознавания (DeepSeek разобьёт на фразы)",
            nt_var, P, bg_key="app").grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 4))

        def toggle_no_text(*_):
            nt = bool(nt_var.get())
            state = "disabled" if nt else "normal"
            text_w[0].configure(state=state)
            text_w[1].configure(state=state)
            if nt and not title_var.get().strip():
                ap = audio_var.get().strip().strip('"')
                if ap and Path(ap).is_file():
                    title_var.set(Path(ap).stem)
            text_hint_lbl.configure(
                text=("текст не нужен: фразы возьмём из распознавания (делим на уровне "
                      "B1+ → B2" + ("" if has_ds else ", без DeepSeek — по предложениям и паузам")
                      + "); .ss сохранится рядом с аудио")
                if nt else ".txt: каждая непустая строка — отдельная фраза; подойдёт и .ss")

        nt_var.trace_add("write", toggle_no_text)

        tk.Label(setup_f, text="Название", bg=p["app"], fg=p["muted"], font=F_UI,
                 anchor="w").grid(row=5, column=0, sticky="w", pady=4)
        ttk.Entry(setup_f, textvariable=title_var).grid(
            row=5, column=1, sticky="ew", padx=(10, 0), pady=4)

        opts = tk.Frame(setup_f, bg=p["app"])
        opts.grid(row=7, column=0, columnspan=2, sticky="w", pady=(12, 0))
        if has_ds:
            CheckButton(opts, "Перевод, заметки, описание и теги (DeepSeek)", tr_var, P,
                        bg_key="app").pack(side="left")
        else:
            tk.Label(opts, text="Перевод, описание и теги: нужен ключ DeepSeek (окно «Токены»)",
                     bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
        CheckButton(opts, "Wiktionary IPA", ipa_var, P, bg_key="app").pack(side="left", padx=(14, 0))

        # --- фрагмент: волна всего файла, маркеры «Начало» и «Конец» ---
        frag_f = tk.Frame(setup_f, bg=p["app"])
        frag_f.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        fhead = tk.Frame(frag_f, bg=p["app"])
        fhead.pack(fill="x")
        tk.Label(fhead, text="Фрагмент", bg=p["app"], fg=p["text"], font=F_UI).pack(side="left")
        frag_hint_var = tk.StringVar(
            value="Волна появится после выбора аудио- или видеофайла.")
        tk.Label(fhead, textvariable=frag_hint_var, bg=p["app"], fg=p["muted"],
                 font=F_SMALL).pack(side="left", padx=(10, 0))
        fwave = tk.Canvas(frag_f, height=88, bg=p["input"], bd=0, highlightthickness=1,
                          highlightbackground=p["border"], cursor="sb_h_double_arrow")
        fwave.pack(fill="x", pady=(4, 2))
        fsrow = tk.Frame(frag_f, bg=p["app"])
        fsrow.pack(fill="x", pady=(0, 4))
        fscale_var = tk.DoubleVar(value=0.0)
        fpos_var = tk.StringVar(value="0:00.0")
        fscale = ttk.Scale(fsrow, orient="horizontal", from_=0.0, to=1.0,
                           variable=fscale_var, command=lambda v: on_fscale_move(v))
        fscale.pack(side="left", fill="x", expand=True, padx=(8, 8))
        tk.Label(fsrow, textvariable=fpos_var, bg=p["app"], fg=p["muted"],
                 font=F_SMALL, width=7, anchor="e").pack(side="left")
        frow = tk.Frame(frag_f, bg=p["app"])
        frow.pack(fill="x")
        f0_var = tk.StringVar()
        f1_var = tk.StringVar()
        tk.Label(frow, text="Начало", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
        f0_e = ttk.Entry(frow, textvariable=f0_var, width=8)
        f0_e.pack(side="left", padx=(4, 8))
        tk.Label(frow, text="Конец", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
        f1_e = ttk.Entry(frow, textvariable=f1_var, width=8)
        f1_e.pack(side="left", padx=(4, 10))

        def fmt_ts(t):
            """Время фрагмента: м:сс.д (или ч:мм:сс.д)."""
            t = round(max(0.0, float(t or 0.0)), 1)
            h = int(t // 3600)
            m = int((t % 3600) // 60)
            s = t - h * 3600 - m * 60
            return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m}:{s:04.1f}"

        def parse_ts(s):
            s = str(s or "").strip().replace(",", ".")
            if not s:
                return None
            try:
                total = 0.0
                for part in s.split(":"):
                    total = total * 60.0 + float(part)
                return max(0.0, total)
            except ValueError:
                return None

        def fview():
            """Видимое окно волны фрагмента (v0, v1) с учётом масштаба."""
            dur = float(st.get("full_dur") or 0.0)
            if dur <= 0:
                return 0.0, 1.0
            vw = st.get("frag_view")
            if vw:
                v0, v1 = max(0.0, float(vw[0])), min(dur, float(vw[1]))
                if v1 - v0 >= 0.05:
                    return v0, v1
            return 0.0, dur

        def draw_full_wave():
            fwave.delete("all")
            st["full_bars"] = []
            st["full_ids"] = {}
            w = max(fwave.winfo_width(), 220)
            h = int(fwave.cget("height") or 88)
            env = st.get("full_env") or []
            dur = float(st.get("full_dur") or 0.0)
            fr = st.get("frag")
            if not env or dur <= 0 or not fr:
                fwave.create_text(w / 2, h / 2, text="Волна появится после выбора файла",
                                  fill=p["muted"], font=F_SMALL)
                return
            pad = 10
            cy = h / 2
            half = h / 2 - 8
            bins = max(1, int((w - 2 * pad) / 3))
            n = len(env)
            v0, v1 = fview()
            span = max(0.05, v1 - v0)
            fa = max(0, int(v0 / ss_import.FRAME_SEC))
            fb = min(n, int(math.ceil(v1 / ss_import.FRAME_SEC)) + 1)
            vmax = 0.0
            for k in range(fa, fb):
                if env[k] > vmax:
                    vmax = env[k]
            if vmax <= 0:
                vmax = 1e-6
            a0, a1 = float(fr[0]), float(fr[1])
            for b in range(bins):
                ta = v0 + span * b / bins
                tb = v0 + span * (b + 1) / bins
                ia = max(0, min(n - 1, int(ta / ss_import.FRAME_SEC)))
                ib = min(n, max(ia + 1, int(math.ceil(tb / ss_import.FRAME_SEC))))
                v = 0.0
                for k in range(ia, ib):
                    if env[k] > v:
                        v = env[k]
                hh = max(1.0, (v / vmax) * half)
                x = pad + (b + 0.5) * (w - 2 * pad) / bins
                tc = (ta + tb) / 2.0
                item = fwave.create_line(x, cy - hh, x, cy + hh, width=2,
                                         fill=(p["accent_h"] if a0 <= tc <= a1 else p["muted"]))
                st["full_bars"].append((item, tc))
            for name, t in (("m0", a0), ("m1", a1)):
                if t < v0 - 0.001 or t > v1 + 0.001:
                    continue
                x = pad + ((t - v0) / span) * (w - 2 * pad)
                mid = fwave.create_line(x, 3, x, h - 3, width=2, fill=p["text"])
                knob = fwave.create_polygon(x - 5, 2, x + 5, 2, x, 11,
                                            fill=p["text"], outline=p["text"])
                right = x < w - 76
                lbl = fwave.create_text(x + (7 if right else -7), 3, text=fmt_ts(t),
                                        anchor="nw" if right else "ne",
                                        fill=p["text"], font=F_SMALL)
                st["full_ids"]["m" + name[1]] = mid
                st["full_ids"]["k" + name[1]] = knob
                st["full_ids"]["l" + name[1]] = lbl
            pos = float(st.get("frag_pos") or 0.0)
            if v0 <= pos <= v1:
                xp = pad + ((pos - v0) / span) * (w - 2 * pad)
                st["full_ids"]["p"] = fwave.create_line(xp, 3, xp, h - 3, width=2,
                                                        fill=PLAYHEAD)

        def recolor_full():
            fr = st.get("frag")
            if not fr:
                return
            a0, a1 = float(fr[0]), float(fr[1])
            for item, tc in st.get("full_bars") or []:
                try:
                    fwave.itemconfigure(item, fill=(p["accent_h"] if a0 <= tc <= a1
                                                    else p["muted"]))
                except tk.TclError:
                    pass

        def update_full_markers():
            fr = st.get("frag")
            ids = st.get("full_ids") or {}
            if not fr or not ids:
                return
            w = max(fwave.winfo_width(), 220)
            h = int(fwave.cget("height") or 88)
            v0, v1 = fview()
            span = max(0.05, v1 - v0)
            pad = 10
            for name, t in (("m0", fr[0]), ("m1", fr[1])):
                x = pad + ((float(t) - v0) / span) * (w - 2 * pad)
                mid = ids.get("m" + name[1])
                knob = ids.get("k" + name[1])
                lbl = ids.get("l" + name[1])
                if mid is not None:
                    try:
                        fwave.coords(mid, x, 3, x, h - 3)
                    except tk.TclError:
                        pass
                if knob is not None:
                    try:
                        fwave.coords(knob, x - 5, 2, x + 5, 2, x, 11)
                    except tk.TclError:
                        pass
                if lbl is not None:
                    right = x < w - 76
                    try:
                        fwave.itemconfigure(lbl, text=fmt_ts(t),
                                            anchor="nw" if right else "ne")
                        fwave.coords(lbl, x + (7 if right else -7), 3)
                    except tk.TclError:
                        pass
            recolor_full()

        def clear_frag(msg=""):
            st["full_path"] = ""
            st["full_dur"] = 0.0
            st["full_env"] = []
            st["frag"] = None
            st["frag_drag"] = None
            st["frag_pos"] = 0.0
            st["frag_view"] = None
            st["play"] = None
            st["undo"] = []
            f0_var.set("")
            f1_var.set("")
            frag_hint_var.set(msg or "Волна появится после выбора аудио- или видеофайла.")
            try:
                fpos_var.set("0:00.0")
                st["fscale_sync"] = True
                fscale_var.set(0.0)
            except tk.TclError:
                pass
            finally:
                st["fscale_sync"] = False
            draw_full_wave()

        def push_undo_setup():
            if not st.get("frag"):
                return
            stack = st.setdefault("undo", [])
            stack.append({"stage": "setup", "frag": list(st["frag"])})
            if len(stack) > 100:
                del stack[: len(stack) - 100]

        def set_frag(a, b, record=False):
            dur = float(st.get("full_dur") or 0.0)
            if dur <= 0:
                return
            a = max(0.0, min(float(a), dur))
            b = max(0.0, min(float(b), dur))
            min_len = min(0.2, dur)
            if b < a + min_len:
                if a + min_len <= dur:
                    b = a + min_len
                else:
                    b = dur
                    a = max(0.0, b - min_len)
            new = [round(a, 3), round(b, 3)]
            if record and st.get("frag") and new != st["frag"]:
                push_undo_setup()
            st["frag"] = new
            f0_var.set(fmt_ts(a))
            f1_var.set(fmt_ts(b))
            if a <= 0.001 and abs(b - dur) <= 0.001:
                frag_hint_var.set(f"Весь файл — {fmt_ts(dur)}. Потяните маркеры "
                                  "или введите время.")
            else:
                frag_hint_var.set(f"Выбран фрагмент: {fmt_ts(a)} – {fmt_ts(b)}  ·  "
                                  f"длина {fmt_ts(b - a)}")
            if st.get("full_ids"):
                update_full_markers()
            else:
                draw_full_wave()

        def frag_x(t, w):
            v0, v1 = fview()
            return 10 + ((float(t) - v0) / max(0.05, v1 - v0)) * (w - 20)

        def frag_t(x, w):
            dur = float(st.get("full_dur") or 0.0)
            v0, v1 = fview()
            t = v0 + (float(x) - 10) / max(1.0, (w - 20)) * max(0.05, v1 - v0)
            return max(0.0, min(dur, t))

        def zoom_frag_view(factor, x=None):
            dur = float(st.get("full_dur") or 0.0)
            if dur <= 0 or not st.get("frag"):
                return
            v0, v1 = fview()
            span = max(0.05, v1 - v0)
            new_span = max(0.1, min(dur, span / factor))
            w = max(fwave.winfo_width(), 220)
            frac = 0.5
            if x is not None:
                frac = min(1.0, max(0.0, (float(x) - 10) / max(1.0, w - 20)))
            tm = v0 + frac * span
            n0 = max(0.0, min(dur - new_span, tm - frac * new_span))
            st["frag_view"] = [round(n0, 3), round(n0 + new_span, 3)]
            draw_full_wave()

        def pan_frag_view(frac):
            dur = float(st.get("full_dur") or 0.0)
            if dur <= 0 or not st.get("frag"):
                return
            v0, v1 = fview()
            span = v1 - v0
            if span >= dur - 1e-6:
                return
            n0 = max(0.0, min(dur - span, v0 + frac * span))
            st["frag_view"] = [round(n0, 3), round(n0 + span, 3)]
            draw_full_wave()

        def on_fw_wheel(e, step=None):
            if not st.get("frag") or not st.get("full_dur"):
                return "break"
            if step is None:
                step = getattr(e, "delta", 0)
            if not step:
                return "break"
            if getattr(e, "state", 0) & 0x0001:      # Shift — сдвиг по времени
                pan_frag_view(-0.15 if step > 0 else 0.15)
            else:
                zoom_frag_view(1.25 if step > 0 else 0.8, getattr(e, "x", None))
            return "break"

        def reset_frag_zoom(_e=None):
            if st.get("frag"):
                st["frag_view"] = None
                draw_full_wave()
            return "break"

        def fw_hit_marker(x, w, tol=9.0):
            """Маркер под курсором: 0 — начало, 1 — конец, None — мимо."""
            fr = st.get("frag")
            if not fr:
                return None
            v0, v1 = fview()
            cand = []
            for k, t in ((0, float(fr[0])), (1, float(fr[1]))):
                if v0 - 0.001 <= t <= v1 + 0.001:
                    cand.append((abs(float(x) - frag_x(t, w)), k))
            if not cand:
                return None
            d, k = min(cand)
            return k if d <= tol else None

        def fw_drag_marker(e):
            d = st.get("frag_drag")
            if not d or d.get("mode") != "marker":
                return
            w = max(fwave.winfo_width(), 220)
            x = min(max(float(e.x), 10.0), w - 10.0)
            t = frag_t(x, w)
            a, b = st["frag"]
            if not d.get("pushed"):
                push_undo_setup()
                d["pushed"] = True
            if d["which"] == 0:
                set_frag(t, b)
                set_status(f"Начало фрагмента: {fmt_ts(st['frag'][0])}", True)
            else:
                set_frag(a, t)
                set_status(f"Конец фрагмента: {fmt_ts(st['frag'][1])}", True)
            # маркер ушёл за край увеличенного вида — двигаем окно за ним
            dur = float(st.get("full_dur") or 0.0)
            v0, v1 = fview()
            span = max(0.05, v1 - v0)
            if span < dur - 1e-6 and (t < v0 or t > v1):
                n0 = t - (0.05 * span if t < v0 else 0.95 * span)
                n0 = max(0.0, min(dur - span, n0))
                st["frag_view"] = [round(n0, 3), round(n0 + span, 3)]
                draw_full_wave()

        def on_fw_down(e):
            # Левая кнопка: на маркере — захватить и двигать маркер,
            # иначе — ползунок воспроизведения; отпустили — играем с этой точки
            if not st.get("frag") or not st.get("full_dur"):
                return
            try:
                fwave.focus_set()
            except tk.TclError:
                pass
            w = max(fwave.winfo_width(), 220)
            x = float(e.x)
            hit = fw_hit_marker(x, w)
            on_fscale_press()
            if hit is not None:
                st["frag_drag"] = {"mode": "marker", "which": hit, "pushed": False}
                return
            set_frag_pos(frag_t(x, w))
            st["frag_drag"] = {"mode": "play"}

        def on_fw_move(e):
            d = st.get("frag_drag")
            if not d:
                return
            if d.get("mode") == "marker":
                fw_drag_marker(e)
                return
            if d.get("mode") != "play":
                return
            if not st.get("frag") or not st.get("full_dur"):
                return
            w = max(fwave.winfo_width(), 220)
            x = min(max(float(e.x), 10.0), w - 10.0)
            set_frag_pos(frag_t(x, w), from_play=True)

        def on_fw_up(_e=None):
            d = st.get("frag_drag")
            if not d:
                return
            st["frag_drag"] = None
            if d.get("mode") == "play":
                try:
                    t = float(fscale_var.get())
                except (TypeError, ValueError, tk.TclError):
                    t = float(st.get("frag_pos") or 0.0)
                frag_play("pos", t)

        def on_fw_r_down(e):
            # Правая кнопка: на маркере — захватить и двигать его,
            # иначе — поставить начало или конец фрагмента
            if not st.get("frag") or not st.get("full_dur"):
                return
            w = max(fwave.winfo_width(), 220)
            x = float(e.x)
            a, b = float(st["frag"][0]), float(st["frag"][1])
            hit = fw_hit_marker(x, w)
            on_fscale_press()
            if hit is not None:
                st["frag_drag"] = {"mode": "marker", "which": hit, "pushed": False}
                return
            t = frag_t(x, w)
            # Левее ползунка воспроизведения — начало, правее — конец
            which = 0 if t < float(st.get("frag_pos") or 0.0) else 1
            push_undo_setup()
            if which == 0:
                set_frag(t, b)
                set_status(f"Начало фрагмента: {fmt_ts(st['frag'][0])}", True)
            else:
                set_frag(a, t)
                set_status(f"Конец фрагмента: {fmt_ts(st['frag'][1])}", True)
            st["frag_drag"] = {"mode": "marker", "which": which, "pushed": True}

        def on_fw_r_move(e):
            fw_drag_marker(e)

        def on_fw_r_up(_e=None):
            d = st.get("frag_drag")
            if d and d.get("mode") == "marker":
                st["frag_drag"] = None

        def reset_frag_all():
            set_frag(0.0, float(st.get("full_dur") or 0.0), record=True)
            st["frag_view"] = None
            draw_full_wave()

        def undo_setup():
            stack = st.get("undo") or []
            if not stack or stack[-1].get("stage") != "setup":
                set_status("Отменять нечего.", False)
                return False
            snap = stack.pop()
            if st.get("frag"):
                set_frag(snap["frag"][0], snap["frag"][1])
                set_status("Действие отменено.", True)
            return True

        def apply_frag_fields(_e=None):
            if not st.get("frag") or not st.get("full_dur"):
                return
            a = parse_ts(f0_var.get())
            b = parse_ts(f1_var.get())
            if a is None or b is None:
                a, b = st["frag"]
                f0_var.set(fmt_ts(a))
                f1_var.set(fmt_ts(b))
                return
            set_frag(a, b, record=True)

        def update_full_playhead():
            ids = st.get("full_ids") or {}
            pid = ids.get("p")
            fr = st.get("frag")
            dur = float(st.get("full_dur") or 0.0)
            if pid is None or not fr or dur <= 0:
                return
            w = max(fwave.winfo_width(), 220)
            h = int(fwave.cget("height") or 88)
            v0, v1 = fview()
            t = min(max(float(st.get("frag_pos") or 0.0), 0.0), dur)
            x = 10 + ((t - v0) / max(0.05, v1 - v0)) * (w - 20)
            try:
                fwave.coords(pid, x, 3, x, h - 3)
            except tk.TclError:
                pass

        def set_frag_pos(t, from_play=False):
            dur = float(st.get("full_dur") or 0.0)
            if dur <= 0:
                return
            t = max(0.0, min(float(t or 0.0), dur))
            st["frag_pos"] = t
            if not from_play:
                st["play"] = None
            try:
                fpos_var.set(fmt_ts(t))
            except tk.TclError:
                pass
            st["fscale_sync"] = True
            try:
                fscale_var.set(t)
            except tk.TclError:
                pass
            finally:
                st["fscale_sync"] = False
            update_full_playhead()

        def on_fscale_move(val):
            if st.get("fscale_sync"):
                return
            if not st.get("frag") or not st.get("full_dur"):
                return
            try:
                set_frag_pos(float(val))
            except (TypeError, ValueError):
                pass

        def on_fscale_press(_e=None):
            if not st.get("frag"):
                return
            try:
                preview_player.stop()
            except Exception:
                pass
            st["play"] = None

        def on_fscale_release(_e=None):
            if not st.get("frag"):
                return
            try:
                t = float(fscale_var.get())
            except (TypeError, ValueError, tk.TclError):
                t = float(st.get("frag_pos") or 0.0)
            frag_play("pos", t)

        def tick_frag():
            info = st.get("play")
            if not info:
                return
            try:
                if not preview_player.is_playing(info["key"]):
                    return
                pos = preview_player.position(info["key"])
            except Exception:
                pos = None
            if pos is None:
                return
            t = min(float(info["t1"]), float(info["t0"]) + max(0.0, float(pos)))
            set_frag_pos(t, from_play=True)

        def frag_play(kind, at=None):
            path = (st.get("full_path") or "").strip()
            fr = st.get("frag")
            if not path or not Path(path).is_file() or not fr:
                set_status("Сначала выберите аудио- или видеофайл.", False)
                return
            a, b = float(fr[0]), float(fr[1])
            dur = float(st.get("full_dur") or b)
            note = ""
            if kind == "pos":
                p = max(0.0, min(float(at if at is not None
                                       else st.get("frag_pos") or 0.0), dur))
                if a <= p <= b:
                    t0, t1 = p, b
                else:
                    t0, t1 = p, min(dur, p + 5.0)
                tag = "▶ С позиции"
            elif kind == "from":
                t0, t1 = a, min(dur, a + 5.0)
                tag = "▶ Отсюда"
            elif kind == "to":
                t0, t1 = max(0.0, b - 5.0), b
                tag = "▶ До сюда"
            else:
                t0, t1 = a, min(b, a + 60.0)
                tag = "▶ Выбранное"
                if b - a > 60.0:
                    note = " (первые 60 с)"
            if t1 - t0 < 0.1:
                return
            set_status(f"{tag}{note}: {fmt_ts(t0)} – {fmt_ts(t1)}")
            key = f"frag:{kind}:{t0:.2f}:{t1:.2f}"
            tagh = hashlib.sha1(f"{path}|{t0:.2f}|{t1:.2f}".encode("utf-8")).hexdigest()[:12]

            def worker():
                try:
                    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                    out = PREVIEW_DIR / f"frag_{tagh}.wav"
                    ss_import.cut_phrase(path, t0, t1, out)
                    st["play"] = {"key": key, "t0": t0, "t1": t1}
                    preview_player.play_file(key, str(out))
                except Exception as e:
                    qd.put(("status_err", f"Не удалось прослушать: {e}"))

            threading.Thread(target=worker, daemon=True).start()

        def on_fw_space(_e=None):
            # Пробел: пуск/стоп; пуск — с текущей позиции ползунка
            info = st.get("play")
            if info:
                try:
                    playing = preview_player.is_playing(info["key"])
                except Exception:
                    playing = False
                if playing:
                    on_fscale_press()
                    set_status("Остановлено.")
                    return "break"
            fr = st.get("frag")
            if not fr or not st.get("full_dur"):
                return "break"
            a, b = float(fr[0]), float(fr[1])
            p = float(st.get("frag_pos") or 0.0)
            if p < a or p >= b - 0.1:
                p = a
            frag_play("pos", p)
            return "break"

        fscale.bind("<ButtonPress-1>", on_fscale_press)
        fscale.bind("<ButtonRelease-1>", on_fscale_release)

        ttk.Button(frow, text="▶ Отсюда", command=lambda: frag_play("from")).pack(
            side="left", padx=(0, 6))
        ttk.Button(frow, text="▶ До сюда", command=lambda: frag_play("to")).pack(
            side="left", padx=(0, 6))
        ttk.Button(frow, text="▶ Выбранное", command=lambda: frag_play("all")).pack(
            side="left", padx=(0, 6))
        ttk.Button(frow, text="↺ Весь файл", command=reset_frag_all).pack(
            side="left", padx=(0, 6))
        ttk.Button(frow, text="↶ Отменить", command=lambda: undo_setup()).pack(
            side="left", padx=(0, 6))

        fwave.bind("<Configure>", lambda _e: draw_full_wave())
        fwave.bind("<Button-1>", on_fw_down)
        fwave.bind("<B1-Motion>", on_fw_move)
        fwave.bind("<ButtonRelease-1>", on_fw_up)
        fwave.bind("<Button-3>", on_fw_r_down)
        fwave.bind("<B3-Motion>", on_fw_r_move)
        fwave.bind("<ButtonRelease-3>", on_fw_r_up)
        fwave.bind("<MouseWheel>", lambda e: on_fw_wheel(e))
        fwave.bind("<Button-4>", lambda e: on_fw_wheel(e, 120))
        fwave.bind("<Button-5>", lambda e: on_fw_wheel(e, -120))
        fwave.bind("<KeyPress-0>", reset_frag_zoom)
        fwave.bind("<KP_0>", reset_frag_zoom)
        fwave.bind("<space>", on_fw_space)
        f0_e.bind("<Return>", apply_frag_fields)
        f1_e.bind("<Return>", apply_frag_fields)
        f0_e.bind("<FocusOut>", apply_frag_fields)
        f1_e.bind("<FocusOut>", apply_frag_fields)

        def load_full_wave():
            st["full_job"] = None
            path = audio_var.get().strip().strip('"')
            if not path or not Path(path).is_file():
                if st.get("full_path") or st.get("full_env"):
                    clear_frag()
                return
            if st.get("full_path") == path and st.get("full_env"):
                return
            if st.get("full_path") != path:
                clear_frag("Читаю файл, строю волну…")
            else:
                frag_hint_var.set("Читаю файл, строю волну…")

            def worker():
                try:
                    pcm = ss_import.decode_pcm(path)
                    env = ss_import.rms_envelope(pcm)
                    dur = len(pcm) / 2.0 / ss_import.ANALYSIS_SR
                except Exception as e:
                    qd.put(("full_wave_err", path, str(e)))
                    return
                qd.put(("full_wave", path, dur, env))

            threading.Thread(target=worker, daemon=True).start()

        def on_audio_var(*_):
            job = st.get("full_job")
            if job:
                try:
                    dlg.after_cancel(job)
                except (tk.TclError, ValueError):
                    pass
                st["full_job"] = None
            st["full_job"] = dlg.after(400, load_full_wave)

        audio_var.trace_add("write", on_audio_var)

        tk.Label(setup_f, text="Речь распознаётся: ElevenLabs Scribe (если есть ключ), иначе "
                               "Groq Whisper. Из видео берётся звуковая дорожка.",
                 bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w").grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))
        tk.Label(setup_f, anchor="w", justify="left", bg=p["app"], fg=p["muted"], font=F_SMALL,
                 wraplength=980,
                 text="Волна: левая кнопка — ползунок воспроизведения, правая — начало слева "
                      "от ползунка, конец справа; маркеры можно тянуть мышкой.\n"
                      "Колесо — масштаб · Shift+колесо — сдвиг · 0 — сброс · "
                      "Пробел — пуск/стоп · Ctrl+Z — отменить").grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(4, 0))
        st["tick"] = tick_frag
        st["undo_fn"] = undo_setup
        setup_f.pack(fill="x")

        def cancel_work():
            try:
                st["cancel"].set()
            except Exception:
                pass
            seq_ev = st.get("seq")
            if seq_ev is not None:
                try:
                    seq_ev.set()
                except Exception:
                    pass
            try:
                preview_player.stop()
            except Exception:
                pass
            try:
                dlg.destroy()
            except tk.TclError:
                pass

        def best_close():
            if st["busy"]:
                cancel_work()
            else:
                try:
                    dlg.destroy()
                except tk.TclError:
                    pass

        dlg.protocol("WM_DELETE_WINDOW", best_close)
        dlg.bind("<Escape>", lambda _e: best_close())

        # --- шаг 2: распознавание и разметка ---
        def start_analyze():
            if st["busy"]:
                return
            audio = audio_var.get().strip().strip('"')
            textp = text_var.get().strip().strip('"')
            no_text = bool(nt_var.get())
            if not audio or not Path(audio).is_file():
                set_status("Выберите аудио- или видеофайл с голосом.", False)
                return
            if not no_text and (not textp or not Path(textp).is_file()):
                set_status("Выберите текстовый файл (.txt или .ss) или отметьте «Текста нет».",
                           False)
                return
            if no_text:
                textp = str(Path(audio).with_suffix(".ss"))
            # Выбранный на волне фрагмент: работаем с вырезанным куском
            trim = None
            full_dur = float(st.get("full_dur") or 0.0)
            fr = st.get("frag")
            if st.get("full_path") == audio and full_dur > 0 and fr:
                a, b = float(fr[0]), float(fr[1])
                if a > 0.05 or full_dur - b > 0.05:
                    trim = (max(0.0, a), min(full_dur, b))
            try:
                preview_player.stop()
            except Exception:
                pass
            st["play"] = None
            st["audio"], st["text"] = audio, textp
            st["orig_audio"] = audio
            st["busy"] = True
            st["stage"] = "analyzing"
            st["cancel"] = threading.Event()
            cancel_ev = st["cancel"]
            set_buttons([("Отменить", cancel_work, None)])
            bar_on()
            set_status("Читаю файлы…")
            ekey = eleven_key
            gkey = load_groq_key()
            ds_key = load_deepseek_key()
            title0 = title_var.get().strip()

            def worker():
                try:
                    doc = None
                    segs = []
                    phrases = []
                    if not no_text:
                        doc = ss_import.load_doc(textp)
                        segs = ss_import.doc_segments(doc)
                        if not segs:
                            raise ValueError("в файле нет фраз с текстом")
                        phrases = [str(s["text"]).strip() for s in segs]
                    work_audio = audio
                    if trim is not None:
                        qd.put(("status", "Вырезаю фрагмент…"))
                        clip = Path(audio).with_name(Path(audio).stem + ".clip.mp3")
                        ss_import.cut_audio(audio, trim[0], trim[1], clip)
                        work_audio = str(clip)
                    st["audio"] = work_audio
                    qd.put(("status", "Читаю аудио…"))
                    pcm = ss_import.decode_pcm(work_audio)
                    env = ss_import.rms_envelope(pcm)
                    duration = len(pcm) / 2.0 / ss_import.ANALYSIS_SR
                    if cancel_ev.is_set():
                        return
                    words, provider = ss_import.transcribe_words(
                        work_audio, eleven_key=ekey, groq_key=gkey,
                        progress=lambda m: qd.put(("status", m)), cancel=cancel_ev)
                    if cancel_ev.is_set():
                        return
                    if no_text:
                        clean = [w for w in (words or [])
                                 if str(w.get("text") or "").strip()]
                        if not clean:
                            raise ValueError("речь не распознана — слов нет")
                        if ds_key:
                            chunks, how = deepseek_word_chunks(
                                ds_key, clean, title=title0,
                                progress=lambda m: qd.put(("status", m)))
                            if how == "deepseek":
                                chunker = "DeepSeek (B1+ → B2)"
                            elif how == "mixed":
                                chunker = "DeepSeek + запасной (B1+ → B2)"
                            else:
                                chunker = "по предложениям и паузам"
                        else:
                            chunks = ss_import.local_chunks(clean)
                            chunker = "по предложениям и паузам (нет ключа DeepSeek)"
                        if cancel_ev.is_set():
                            return
                        items, summary = ss_import.items_from_chunks(clean, chunks)
                        if not items:
                            raise ValueError("не удалось разбить текст на фразы")
                        qd.put(("status", "Уточняю границы по тишине…"))
                        ss_import.refine_times(items, env, duration=duration)
                        doc = {
                            "format_version": "1.0",
                            "metadata": {
                                "title": title0 or Path(audio).stem,
                                "source": "audio + STT",
                                "date": time.strftime("%Y-%m-%d"),
                            },
                            "segments": [{"id": f"{i:02d}", "text": it["text"]}
                                         for i, it in enumerate(items, 1)],
                        }
                        segs = ss_import.doc_segments(doc)
                        qd.put(("review", doc, segs, items, summary,
                                f"{provider} · разбивка: {chunker} · текст из распознавания",
                                duration, env))
                        return
                    qd.put(("status", "Сопоставляю с текстом…"))
                    items, summary = ss_import.align_phrases(phrases, words, cancel=cancel_ev)
                    ss_import.refine_times(items, env, duration=duration)
                    qd.put(("review", doc, segs, items, summary, provider, duration, env))
                except ss_import.CancelledError:
                    return
                except Exception as e:
                    qd.put(("error", str(e)))

            threading.Thread(target=worker, daemon=True).start()

        # --- шаг 3: экран проверки и правки границ ---
        def show_review(doc, segs, items, summary, provider, duration, env=None):
            prev_undo = [u for u in (st.get("undo") or []) if u.get("stage") == "setup"]
            st.update({"stage": "review", "doc": doc, "segs": segs, "items": items,
                       "summary": summary, "provider": provider, "duration": duration,
                       "env": env or [], "wave_bars": [], "wave_ids": {}, "word_ids": [],
                       "wave_win": None, "drag": None, "seq": None, "seq_btn": None,
                       "wave_c": None, "wave_pos": None, "wpos_sync": False, "play": None,
                       "undo": prev_undo})
            try:
                setup_f.pack_forget()
            except tk.TclError:
                pass
            if st.get("review_f") is not None:
                try:
                    st["review_f"].destroy()
                except Exception:
                    pass
            rf = tk.Frame(top, bg=p["app"])
            st["review_f"] = rf
            st["tr"] = None
            rf.pack(fill="both", expand=True)

            dur_total = float(st["duration"] or 0) or 1.0
            frame_sec = ss_import.FRAME_SEC
            wave_ctx = 0.8
            no_text_mode = (str((doc.get("metadata") or {}).get("source") or "")
                            == "audio + STT")
            stage_geom("review")

            def placed(it):
                return it.get("t0") is not None and it.get("t1") is not None

            def head_text():
                total = len(items)
                found = sum(1 for it in items if it.get("found"))
                extra = sum(int(it.get("extra") or 0) for it in items)
                if total and found == total and not extra:
                    return f"{provider}  ·  фраз: {total}"
                return (f"{provider}  ·  найдено фраз: {found} из {total}"
                        f"  ·  лишних слов: {extra}")

            head_var = tk.StringVar(value=head_text())
            tk.Label(rf, textvariable=head_var, bg=p["app"], fg=p["text"], font=F_UI,
                     anchor="w").pack(fill="x", pady=(0, 6))

            def update_head():
                try:
                    head_var.set(head_text())
                except tk.TclError:
                    pass

            cols = ("on", "num", "text", "time", "match", "warn")
            wrap = tk.Frame(rf, bg=p["app"])
            wrap.pack(fill="both", expand=True)
            tr = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse", height=8)
            st["tr"] = tr
            heads = {"on": "✓", "num": "№", "text": "Фраза", "time": "Время, с",
                     "match": "Совп.", "warn": "Замечания"}
            widths = {"on": 28, "num": 34, "text": 470, "time": 118, "match": 60, "warn": 190}
            for c in cols:
                tr.heading(c, text=heads[c], anchor="w" if c in ("text", "warn") else "center")
                tr.column(c, width=widths[c], stretch=(c == "text"),
                          anchor="w" if c in ("text", "warn") else "center")
            if no_text_mode:
                # Текст из распознавания: «Совп.» всегда 100% — колонка лишняя
                tr.configure(displaycolumns=("on", "num", "text", "time", "warn"))
            vsb = ttk.Scrollbar(wrap, orient="vertical", command=tr.yview)
            tr.configure(yscrollcommand=vsb.set)
            tr.pack(side="left", fill="both", expand=True)
            vsb.pack(side="right", fill="y")

            wave_c = tk.Canvas(rf, height=104, bg=p["input"], bd=0, highlightthickness=1,
                               highlightbackground=p["border"], cursor="sb_h_double_arrow")
            wave_c.pack(fill="x", pady=(8, 0))
            st["wave_c"] = wave_c
            words_c = tk.Canvas(rf, height=26, bg=p["app"], bd=0, highlightthickness=0)
            words_c.pack(fill="x", pady=(2, 0))
            wsrow = tk.Frame(rf, bg=p["app"])
            wsrow.pack(fill="x", pady=(4, 0))
            wpos_var = tk.DoubleVar(value=0.0)
            wpos_lbl_var = tk.StringVar(value="0.00")
            wscale = ttk.Scale(wsrow, orient="horizontal", from_=0.0, to=1.0,
                               variable=wpos_var, command=lambda v: on_wscale_move(v))
            wscale.pack(side="left", fill="x", expand=True, padx=(8, 8))
            tk.Label(wsrow, textvariable=wpos_lbl_var, bg=p["app"], fg=p["muted"],
                     font=F_SMALL, width=7, anchor="e").pack(side="left")

            desc_var = tk.StringVar(value="Выберите фразу в таблице.")
            tk.Label(rf, textvariable=desc_var, bg=p["app"], fg=p["muted"], font=F_SMALL,
                     anchor="w", justify="left").pack(fill="x", pady=(6, 0))

            def warn_text(it):
                if not it.get("found"):
                    return "не найдено в аудио" if not placed(it) else "границы заданы вручную"
                parts = []
                if float(it.get("conf") or 0) < 0.6:
                    parts.append("мало совпадений")
                if it.get("missing_count"):
                    parts.append("нет слов: " + ", ".join(it["missing"][:3]))
                if it.get("extra"):
                    parts.append(f"лишних: {it['extra']}")
                auto = it.get("auto") or {}
                if (placed(it) and auto.get("t0") is not None
                        and (abs(float(it["t0"]) - float(auto["t0"])) > 1e-6
                             or abs(float(it["t1"]) - float(auto["t1"])) > 1e-6)):
                    parts.append("границы поправлены")
                return "; ".join(parts)

            def row_vals(i):
                it = items[i]
                on = "✓" if it.get("on") else ""
                num = f"{i + 1:02d}"
                if not placed(it):
                    return (on, num, it["text"], "—", "—", warn_text(it))
                conf = ("—" if not it.get("found")
                        else f"{int(round(float(it.get('conf') or 0) * 100))}%")
                return (on, num, it["text"],
                        f"{float(it['t0']):.2f} – {float(it['t1']):.2f}", conf, warn_text(it))

            for i, it in enumerate(items):
                it["auto"] = {"t0": it.get("t0"), "t1": it.get("t1"),
                              "on": bool(it.get("found"))}
                it["on"] = bool(it.get("found"))
                tr.insert("", "end", iid=str(i), values=row_vals(i))

            # --- строки правки: время цифрами, шаг, кнопки ---
            erow = tk.Frame(rf, bg=p["app"])
            erow.pack(fill="x", pady=(6, 0))
            t0_var = tk.StringVar()
            t1_var = tk.StringVar()
            step_var = tk.StringVar(value="50")

            def nudge_btn(parent, which, sign):
                b = ttk.Button(parent, text=("−" if sign < 0 else "+"), width=2)
                b.configure(command=lambda: (nudge(which, sign * step_ms()), tr.focus_set()))
                return b

            tk.Label(erow, text="Начало", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
            e0 = ttk.Entry(erow, textvariable=t0_var, width=7)
            e0.pack(side="left", padx=(4, 2))
            nudge_btn(erow, "t0", -1).pack(side="left", padx=(0, 1))
            nudge_btn(erow, "t0", 1).pack(side="left", padx=(0, 12))
            tk.Label(erow, text="Конец", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
            e1 = ttk.Entry(erow, textvariable=t1_var, width=7)
            e1.pack(side="left", padx=(4, 2))
            nudge_btn(erow, "t1", -1).pack(side="left", padx=(0, 1))
            nudge_btn(erow, "t1", 1).pack(side="left", padx=(0, 12))
            tk.Label(erow, text="Шаг", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
            step_cb = ttk.Combobox(erow, textvariable=step_var, values=("10", "50", "200"),
                                   width=4, state="readonly")
            step_cb.pack(side="left", padx=(4, 2))
            tk.Label(erow, text="мс", bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")

            trow = tk.Frame(rf, bg=p["app"])
            trow.pack(fill="x", pady=(6, 0))
            xrow = tk.Frame(rf, bg=p["app"])
            xrow.pack(fill="x", pady=(6, 0))

            # --- данные: соседи, окно волны, ограничения ---
            def selected():
                sel = tr.selection()
                return int(sel[0]) if sel else None

            def gap_window(i):
                lo, hi = 0.0, dur_total
                for j in range(i - 1, -1, -1):
                    if placed(items[j]):
                        lo = float(items[j]["t1"])
                        break
                for j in range(i + 1, len(items)):
                    if placed(items[j]):
                        hi = float(items[j]["t0"])
                        break
                if hi <= lo:
                    hi = min(dur_total, lo + 2.0)
                return lo, max(hi, lo + 0.4)

            def wave_window(i):
                it = items[i]
                if placed(it):
                    a = max(0.0, float(it["t0"]) - wave_ctx)
                    b = min(dur_total, float(it["t1"]) + wave_ctx)
                    if b - a < 0.5:
                        b = min(dur_total, a + 0.5)
                    return a, max(b, a + 0.2)
                lo, hi = gap_window(i)
                return lo, max(hi, lo + 0.4)

            def clamp_bounds(i, a, b):
                # Границы фразы без привязки к соседям: только 0 … конец файла
                a = max(0.0, min(float(a), dur_total))
                b = min(dur_total, max(0.0, float(b)))
                if b < a + 0.05:
                    if a + 0.05 <= dur_total:
                        b = a + 0.05
                    else:
                        b = dur_total
                        a = max(0.0, b - 0.05)
                return round(a, 3), round(b, 3)

            def set_one(i, which, value):
                it = items[i]
                a, b = float(it["t0"]), float(it["t1"])
                if which == "t0":
                    a = min(max(float(value), 0.0), max(0.0, b - 0.05))
                else:
                    b = max(min(float(value), dur_total), min(dur_total, a + 0.05))
                it["t0"], it["t1"] = round(max(0.0, a), 3), round(max(0.0, b), 3)

            def x_pix(t, win, w):
                pad = 10
                span = max(0.05, win[1] - win[0])
                return pad + (float(t) - win[0]) / span * (w - 2 * pad)

            def t_at(x, win, w):
                pad = 10
                span = max(0.05, win[1] - win[0])
                return win[0] + (float(x) - pad) / max(1.0, (w - 2 * pad)) * span

            # --- лента слов под волной ---
            def word_times(i):
                it = items[i] if 0 <= i < len(items) else {}
                ws = it.get("words")
                out = []
                if isinstance(ws, (list, tuple)):
                    for w in ws:
                        try:
                            txt, wa, wb = str(w[0]), float(w[1]), float(w[2])
                        except (TypeError, ValueError, IndexError):
                            continue
                        if txt.strip():
                            out.append((txt, wa, wb))
                return out

            def draw_words(win=None):
                words_c.delete("all")
                st["word_ids"] = []
                i = selected()
                if i is None:
                    return
                it = items[i]
                w = max(words_c.winfo_width(), 220)
                h = 26
                win0, win1 = win or st.get("wave_win") or (0.0, 1.0)
                ws = word_times(i)
                if not ws:
                    return
                if not (isinstance(it.get("words"), (list, tuple)) and it.get("words")):
                    # нет таймингов слов (фраза не найдена) — просто текст
                    words_c.create_text(10, h / 2, text=str(it.get("text") or ""), anchor="w",
                                        fill=p["muted"], font=F_SMALL)
                    return
                for txt, wa, wb in ws:
                    xm = x_pix((wa + wb) / 2.0, (win0, win1), w)
                    if xm < 2 or xm > w - 2:
                        continue
                    inside = (placed(it) and wa >= float(it["t0"]) - 0.02
                              and wb <= float(it["t1"]) + 0.02)
                    item = words_c.create_text(xm, h / 2, text=txt, anchor="center",
                                               fill=(p["text"] if inside else p["muted"]),
                                               font=F_SMALL)
                    st["word_ids"].append((item, wa, wb))

            def recolor_words():
                i = selected()
                if i is None:
                    return
                it = items[i]
                has = placed(it)
                t0 = float(it["t0"]) if has else -1.0
                t1 = float(it["t1"]) if has else -1.0
                for item, wa, wb in st.get("word_ids") or []:
                    try:
                        words_c.itemconfigure(
                            item, fill=(p["text"] if has and wa >= t0 - 0.02
                                        and wb <= t1 + 0.02 else p["muted"]))
                    except tk.TclError:
                        pass

            # --- ползунок воспроизведения ---
            def update_wave_playhead(t=None):
                win = st.get("wave_win") or (0.0, 1.0)
                pid = (st.get("wave_ids") or {}).get("p")
                if pid is None:
                    return
                if t is None:
                    t = st.get("wave_pos")
                if t is None:
                    return
                w = max(wave_c.winfo_width(), 220)
                h = int(wave_c.cget("height") or 104)
                x = x_pix(float(t), win, w)
                try:
                    wave_c.coords(pid, x, 3, x, h - 3)
                except tk.TclError:
                    pass

            def set_wave_pos(t, from_play=False):
                st["wave_pos"] = float(t)
                if not from_play:
                    st["play"] = None
                try:
                    wpos_lbl_var.set(f"{float(t):.2f}")
                except tk.TclError:
                    pass
                st["wpos_sync"] = True
                try:
                    wpos_var.set(float(t))
                except tk.TclError:
                    pass
                finally:
                    st["wpos_sync"] = False
                update_wave_playhead(float(t))

            def on_wscale_move(val):
                if st.get("wpos_sync"):
                    return
                try:
                    t = float(val)
                except (TypeError, ValueError):
                    return
                win = st.get("wave_win") or (0.0, 1.0)
                t = max(win[0], min(win[1], t))
                st["wave_pos"] = t
                try:
                    wpos_lbl_var.set(f"{t:.2f}")
                except tk.TclError:
                    pass
                update_wave_playhead(t)

            def on_wscale_press(_e=None):
                ev = st.get("seq")
                if ev is not None and not ev.is_set():
                    ev.set()
                sbtn = st.get("seq_btn")
                if sbtn is not None:
                    try:
                        sbtn.configure(text="▶ Всё подряд")
                    except tk.TclError:
                        pass
                try:
                    preview_player.stop()
                except Exception:
                    pass
                st["play"] = None

            def on_wscale_release(_e=None):
                i = selected()
                win = st.get("wave_win")
                if i is None or not win:
                    return
                if not placed(items[i]):
                    set_status("У фразы нет границ — включите её или введите время.", False)
                    return
                try:
                    t = float(wpos_var.get())
                except (TypeError, ValueError, tk.TclError):
                    t = float(st.get("wave_pos") or win[0])
                t = max(win[0], min(win[1], t))
                if win[1] - t < 0.05:
                    t = max(win[0], win[1] - 2.0)
                play_range(t, win[1])

            # --- волна и маркеры ---
            def recolor_bars():
                i = selected()
                if i is None:
                    return
                it = items[i]
                has = placed(it)
                t0 = float(it["t0"]) if has else -1.0
                t1 = float(it["t1"]) if has else -1.0
                for item, tc in st.get("wave_bars") or []:
                    try:
                        wave_c.itemconfigure(item, fill=(p["accent_h"] if has and t0 <= tc <= t1
                                                         else p["muted"]))
                    except tk.TclError:
                        pass

            def draw_wave(win=None):
                wave_c.delete("all")
                st["wave_bars"] = []
                st["wave_ids"] = {}
                w = max(wave_c.winfo_width(), 220)
                h = int(wave_c.cget("height") or 104)
                pad = 10
                i = selected()
                if i is None:
                    wave_c.create_text(w / 2, h / 2, text="Выберите фразу в таблице",
                                       fill=p["muted"], font=F_SMALL)
                    return
                it = items[i]
                env = st.get("env") or []
                if win is not None:
                    win0, win1 = float(win[0]), float(win[1])
                elif st.get("wave_win") is not None:
                    win0, win1 = st["wave_win"]
                else:
                    win0, win1 = wave_window(i)
                st["wave_win"] = (float(win0), float(win1))
                span = max(0.05, win1 - win0)
                cy = h / 2
                half = h / 2 - 8
                bins = max(1, int((w - 2 * pad) / 3))
                fa = max(0, int(win0 / frame_sec))
                fb = min(len(env), int(math.ceil(win1 / frame_sec)) + 1)
                vmax = 0.0
                for k in range(fa, fb):
                    if env[k] > vmax:
                        vmax = env[k]
                if vmax <= 0:
                    vmax = 1e-6
                bars = []
                for b in range(bins):
                    ta = win0 + span * b / bins
                    tb = win0 + span * (b + 1) / bins
                    ia = max(0, int(ta / frame_sec))
                    ib = min(len(env), max(ia + 1, int(math.ceil(tb / frame_sec))))
                    v = 0.0
                    for k in range(ia, ib):
                        if env[k] > v:
                            v = env[k]
                    hh = max(1.0, (v / vmax) * half)
                    x = x_pix((ta + tb) / 2, (win0, win1), w)
                    item = wave_c.create_line(x, cy - hh, x, cy + hh, width=2, fill=p["muted"])
                    bars.append((item, (ta + tb) / 2.0))
                st["wave_bars"] = bars
                if placed(it):
                    t0, t1 = float(it["t0"]), float(it["t1"])
                    for name, t in (("m0", t0), ("m1", t1)):
                        x = x_pix(t, (win0, win1), w)
                        if x < pad - 4 or x > w - pad + 4:
                            continue
                        mid = wave_c.create_line(x, 3, x, h - 3, width=2, fill=p["text"])
                        knob = wave_c.create_polygon(x - 5, 2, x + 5, 2, x, 11,
                                                     fill=p["text"], outline=p["text"])
                        right_side = x < w - 50
                        lbl = wave_c.create_text(
                            x + (7 if right_side else -7), 4, text=f"{t:.2f}",
                            anchor="nw" if right_side else "ne", fill=p["text"], font=F_SMALL)
                        st["wave_ids"]["m" + name[1]] = mid
                        st["wave_ids"]["k" + name[1]] = knob
                        st["wave_ids"]["l" + name[1]] = lbl
                    recolor_bars()
                else:
                    wave_c.create_text(w / 2, 16, text="границы не заданы — включите фразу "
                                       "или введите время", fill=p["muted"], font=F_SMALL)
                # ползунок: диапазон = видимое окно, курсор — позиция воспроизведения
                try:
                    wscale.configure(from_=win0, to=max(win0 + 0.01, win1))
                except tk.TclError:
                    pass
                if placed(it):
                    ppos = st.get("wave_pos")
                    if ppos is None:
                        st["wave_pos"] = float(it["t0"])
                    elif not (win0 <= float(ppos) <= win1):
                        if not st.get("play"):
                            st["wave_pos"] = float(it["t0"])
                    ppos = st.get("wave_pos")
                    if ppos is not None and win0 <= float(ppos) <= win1:
                        xp = x_pix(float(ppos), (win0, win1), w)
                        st["wave_ids"]["p"] = wave_c.create_line(
                            xp, 3, xp, h - 3, width=2, fill=PLAYHEAD)
                        st["wpos_sync"] = True
                        try:
                            wpos_var.set(float(ppos))
                            wpos_lbl_var.set(f"{float(ppos):.2f}")
                        except tk.TclError:
                            pass
                        finally:
                            st["wpos_sync"] = False
                draw_words((win0, win1))

            def update_wave_markers(win=None):
                i = selected()
                if i is None or not placed(items[i]):
                    return
                it = items[i]
                ids = st.get("wave_ids") or {}
                win = win or st.get("wave_win") or (0.0, 1.0)
                w = max(wave_c.winfo_width(), 220)
                h = int(wave_c.cget("height") or 104)
                for name, t in (("m0", float(it["t0"])), ("m1", float(it["t1"]))):
                    mid = ids.get("m" + name[1])
                    knob = ids.get("k" + name[1])
                    lbl = ids.get("l" + name[1])
                    if mid is None:
                        continue
                    x = x_pix(t, win, w)
                    try:
                        wave_c.coords(mid, x, 3, x, h - 3)
                        if knob is not None:
                            wave_c.coords(knob, x - 5, 2, x + 5, 2, x, 11)
                        if lbl is not None:
                            wave_c.itemconfigure(lbl, text=f"{t:.2f}")
                            wave_c.coords(lbl, x + (7 if name == "m0" else -7), 4)
                    except tk.TclError:
                        pass
                recolor_bars()
                recolor_words()

            # --- масштаб/сдвиг волны; левая кнопка — ползунок, правая — границы ---
            MIN_WAVE_SPAN = 0.1

            def clamp_view(v0, v1):
                span = max(MIN_WAVE_SPAN, min(dur_total, float(v1) - float(v0)))
                a = float(v0)
                if a < 0.0:
                    a = 0.0
                if a + span > dur_total:
                    a = max(0.0, dur_total - span)
                return (round(a, 3), round(a + span, 3))

            def zoom_wave(factor, x=None):
                i = selected()
                if i is None:
                    return
                win = st.get("wave_win") or wave_window(i)
                w = max(wave_c.winfo_width(), 220)
                span = max(0.05, win[1] - win[0])
                new_span = max(MIN_WAVE_SPAN, min(dur_total, span / factor))
                frac = 0.5
                if x is not None:
                    frac = min(1.0, max(0.0, (float(x) - 10) / max(1.0, w - 20)))
                tm = win[0] + frac * span
                draw_wave(clamp_view(tm - frac * new_span, tm - frac * new_span + new_span))

            def pan_wave(frac):
                i = selected()
                if i is None:
                    return
                win = st.get("wave_win") or wave_window(i)
                span = win[1] - win[0]
                if span >= dur_total - 1e-6:
                    return
                draw_wave(clamp_view(win[0] + frac * span, win[1] + frac * span))

            def reset_wave_zoom(_e=None):
                i = selected()
                if i is not None:
                    draw_wave(wave_window(i))
                return "break"

            def on_wave_wheel(e, step=None):
                if not items:
                    return "break"
                if step is None:
                    step = getattr(e, "delta", 0)
                if not step:
                    return "break"
                if getattr(e, "state", 0) & 0x0001:      # Shift — сдвиг по времени
                    pan_wave(-0.15 if step > 0 else 0.15)
                else:
                    zoom_wave(1.25 if step > 0 else 0.8, getattr(e, "x", None))
                return "break"

            def follow_view(t, win):
                v0, v1 = float(win[0]), float(win[1])
                span = max(0.1, v1 - v0)
                if span >= dur_total - 1e-6:
                    return None
                t = float(t)
                if v0 <= t <= v1:
                    return None
                n0 = t - (0.05 * span if t < v0 else 0.95 * span)
                n0 = max(0.0, min(dur_total - span, n0))
                return (round(n0, 3), round(n0 + span, 3))

            def wave_hit_marker(x, win, i, w, tol=9.0):
                """Маркер фразы под курсором: 0 — начало, 1 — конец, None — мимо."""
                it = items[i]
                if not placed(it):
                    return None
                cand = []
                for k, key_ in ((0, "t0"), (1, "t1")):
                    px = x_pix(float(it[key_]), win, w)
                    if 6 <= px <= w - 6:          # только видимый на волне маркер
                        cand.append((abs(float(x) - px), k))
                if not cand:
                    return None
                d, k = min(cand)
                return k if d <= tol else None

            def wave_drag_marker(e):
                d = st.get("drag")
                if not d or d.get("mode") != "marker":
                    return
                w = max(wave_c.winfo_width(), 220)
                win = d["win"]
                if not d.get("pushed"):
                    push_undo()
                    d["pushed"] = True
                set_one(d["i"], d["which"], t_at(float(e.x), win, w))
                val = items[d["i"]][d["which"]]
                set_status(f"Фраза {d['i'] + 1:02d}: "
                           + ("начало" if d["which"] == "t0" else "конец")
                           + f" {float(val):.2f} с", True)
                refresh_light(d["i"])
                nv = follow_view(float(items[d["i"]][d["which"]]), st.get("wave_win") or win)
                if nv is not None:
                    d["win"] = nv
                    draw_wave(nv)

            def on_wave_down(e):
                # Левая кнопка: на маркере — захватить и двигать маркер,
                # иначе — ползунок воспроизведения; отпустили — играем с этой точки
                i = selected()
                if i is None:
                    return
                if not placed(items[i]):
                    set_status("У фразы ещё нет границ — нажмите «Вкл/выкл» или введите время.",
                               False)
                    return
                win = st.get("wave_win") or wave_window(i)
                w = max(wave_c.winfo_width(), 220)
                x = float(e.x)
                hit = wave_hit_marker(x, win, i, w)
                on_wscale_press()
                if hit is not None:
                    st["drag"] = {"mode": "marker", "i": i,
                                  "which": "t0" if hit == 0 else "t1",
                                  "win": win, "pushed": False}
                    return
                t = max(win[0], min(win[1], t_at(x, win, w)))
                set_wave_pos(t)
                st["drag"] = {"mode": "play", "win": win}

            def on_wave_move(e):
                d = st.get("drag")
                if not d:
                    return
                if d.get("mode") == "marker":
                    wave_drag_marker(e)
                    return
                if d.get("mode") != "play":
                    return
                win = d["win"]
                w = max(wave_c.winfo_width(), 220)
                x = min(max(float(e.x), 10.0), w - 10.0)
                t = max(win[0], min(win[1], t_at(x, win, w)))
                set_wave_pos(t, from_play=True)

            def on_wave_up(_e=None):
                d = st.get("drag")
                if not d:
                    return
                st["drag"] = None
                if d.get("mode") == "play":
                    i = selected()
                    win = st.get("wave_win")
                    if i is not None and win and placed(items[i]):
                        t = float(st.get("wave_pos") if st.get("wave_pos") is not None
                                  else win[0])
                        t = max(win[0], min(win[1], t))
                        if win[1] - t < 0.05:
                            t = max(win[0], win[1] - 2.0)
                        play_range(t, win[1])
                    try:
                        tr.focus_set()
                    except tk.TclError:
                        pass
                    return
                draw_wave()
                try:
                    tr.focus_set()
                except tk.TclError:
                    pass

            def on_wave_r_down(e):
                # Правая кнопка: на маркере — захватить и двигать его,
                # иначе — поставить начало или конец фразы
                i = selected()
                if i is None:
                    return
                it = items[i]
                if not placed(it):
                    set_status("У фразы ещё нет границ — нажмите «Вкл/выкл» или введите время.",
                               False)
                    return
                win = st.get("wave_win") or wave_window(i)
                w = max(wave_c.winfo_width(), 220)
                x = float(e.x)
                hit = wave_hit_marker(x, win, i, w)
                on_wscale_press()
                if hit is not None:
                    st["drag"] = {"mode": "marker", "i": i,
                                  "which": "t0" if hit == 0 else "t1",
                                  "win": win, "pushed": False}
                    return
                t = t_at(x, win, w)
                pos = st.get("wave_pos")
                if pos is None:
                    pos = float(it["t0"])
                # Левее ползунка воспроизведения — начало, правее — конец
                which = "t0" if t < float(pos) else "t1"
                push_undo()
                set_one(i, which, t)
                val = items[i][which]
                set_status(f"Фраза {i + 1:02d}: "
                           + ("начало" if which == "t0" else "конец")
                           + f" {float(val):.2f} с", True)
                refresh_light(i)
                st["drag"] = {"mode": "marker", "i": i, "which": which, "win": win,
                              "pushed": True}

            def on_wave_r_move(e):
                wave_drag_marker(e)

            def on_wave_r_up(_e=None):
                d = st.get("drag")
                if not d or d.get("mode") != "marker":
                    return
                st["drag"] = None
                draw_wave()
                try:
                    tr.focus_set()
                except tk.TclError:
                    pass

            wave_c.bind("<Configure>", lambda _e: draw_wave())
            wave_c.bind("<Button-1>", on_wave_down)
            wave_c.bind("<B1-Motion>", on_wave_move)
            wave_c.bind("<ButtonRelease-1>", on_wave_up)
            wave_c.bind("<Button-3>", on_wave_r_down)
            wave_c.bind("<B3-Motion>", on_wave_r_move)
            wave_c.bind("<ButtonRelease-3>", on_wave_r_up)
            wave_c.bind("<MouseWheel>", lambda e: on_wave_wheel(e))
            wave_c.bind("<Button-4>", lambda e: on_wave_wheel(e, 120))
            wave_c.bind("<Button-5>", lambda e: on_wave_wheel(e, -120))

            # --- синхронизация полей и описания ---
            def sync_fields():
                i = selected()
                st["fields_for"] = i
                if i is None or not placed(items[i]):
                    t0_var.set("")
                    t1_var.set("")
                    return
                it = items[i]
                t0_var.set(f"{float(it['t0']):.2f}")
                t1_var.set(f"{float(it['t1']):.2f}")

            def update_desc(*_):
                i = selected()
                if i is None:
                    desc_var.set("Выберите фразу в таблице.")
                    return
                it = items[i]
                if not placed(it):
                    desc_var.set(f"Фраза {i + 1:02d}: в аудио не найдена. "
                                 "«Вкл/выкл» или ввод времени — задать границы вручную.")
                    return
                parts = [f"Фраза {i + 1:02d}: {float(it['t0']):.2f}–{float(it['t1']):.2f} с"]
                if not it.get("found"):
                    parts.append("границы заданы вручную")
                elif not no_text_mode:
                    parts.append(f"совпадение {int(round(float(it.get('conf') or 0) * 100))}%")
                if it.get("missing_count"):
                    parts.append("нет слов: " + ", ".join(it["missing"][:4]))
                if it.get("extra"):
                    parts.append(f"лишних слов: {it['extra']}")
                if not it.get("on"):
                    parts.append("(выключена)")
                desc_var.set("  ·  ".join(parts))

            def refresh_light(i):
                if tr.exists(str(i)):
                    tr.item(str(i), values=row_vals(i))
                sync_fields()
                update_desc()
                drag = st.get("drag") or {}
                update_wave_markers(drag.get("win"))

            def refresh_ui(i):
                if tr.exists(str(i)):
                    tr.item(str(i), values=row_vals(i))
                sync_fields()
                update_desc()
                draw_wave()

            def on_select(*_):
                i = selected()
                it = items[i] if i is not None else None
                st["wave_pos"] = (float(it["t0"]) if it and placed(it) else None)
                st["wave_win"] = None
                sync_fields()
                update_desc()
                draw_wave()

            def step_ms():
                try:
                    v = int(float(step_var.get()))
                except (TypeError, ValueError):
                    v = 50
                return max(5, min(1000, v)) / 1000.0

            def nudge(which, delta):
                i = selected()
                if i is None:
                    return
                it = items[i]
                if not placed(it):
                    set_status("У фразы ещё нет границ — нажмите «Вкл/выкл» или введите время.",
                               False)
                    return
                cur = float(it["t0"]) if which == "t0" else float(it["t1"])
                push_undo()
                set_one(i, which, cur + delta)
                refresh_ui(i)

            def apply_fields(_e=None):
                # Применяем к той фразе, для которой поля были заполнены
                # (при щелчке по таблице фокус уходит раньше, чем меняется выбор)
                i = st.get("fields_for")
                if i is None or not (0 <= i < len(items)):
                    return
                def parse(s):
                    s = str(s).strip().replace(",", ".")
                    if not s:
                        return None
                    try:
                        return float(s)
                    except ValueError:
                        return None
                a, b = parse(t0_var.get()), parse(t1_var.get())
                if a is None or b is None:
                    sync_fields()
                    return
                it = items[i]
                a2, b2 = clamp_bounds(i, a, b)
                on_new = bool(it.get("on") or (not placed(it)))
                if (it.get("t0"), it.get("t1")) != (a2, b2) or (
                        not it.get("found") and not it.get("on") and on_new):
                    push_undo()
                it["t0"], it["t1"] = a2, b2
                if not it.get("found") and not it.get("on"):
                    it["on"] = True
                refresh_ui(i)

            e0.bind("<Return>", apply_fields)
            e1.bind("<Return>", apply_fields)
            e0.bind("<FocusOut>", apply_fields)
            e1.bind("<FocusOut>", apply_fields)

            def toggle_sel():
                i = selected()
                if i is None:
                    return
                it = items[i]
                if it.get("on"):
                    push_undo()
                    it["on"] = False
                    refresh_ui(i)
                    return
                if not placed(it):
                    lo, hi = gap_window(i)
                    mid = (lo + hi) / 2.0
                    half = min(1.0, max(0.3, (hi - lo) * 0.15))
                    a, b = clamp_bounds(i, mid - half, mid + half)
                    push_undo()
                    it["t0"], it["t1"] = a, b
                    it["on"] = True
                    refresh_ui(i)
                    set_status(f"Фраза {i + 1:02d}: границы заданы примерно — "
                               "поправьте маркерами или временем.", True)
                    return
                push_undo()
                it["on"] = True
                refresh_ui(i)

            def reset_one(i):
                it = items[i]
                a = it.get("auto") or {}
                it["t0"] = a.get("t0")
                it["t1"] = a.get("t1")
                it["on"] = bool(a.get("on"))

            def reset_selected():
                i = selected()
                if i is None:
                    return
                push_undo()
                reset_one(i)
                refresh_ui(i)

            def reset_all():
                push_undo()
                for k in range(len(items)):
                    reset_one(k)
                for k in range(len(items)):
                    if tr.exists(str(k)):
                        tr.item(str(k), values=row_vals(k))
                sel = selected()
                refresh_ui(sel if sel is not None else -1)

            # --- отмена действий (Ctrl+Z / Ctrl+Я) ---
            def push_undo():
                stack = st.setdefault("undo", [])
                stack.append({"stage": "review", "items": copy.deepcopy(items),
                              "segs": copy.deepcopy(segs), "sel": selected()})
                if len(stack) > 100:
                    del stack[: len(stack) - 100]

            def undo_review():
                stack = st.get("undo") or []
                if not stack or stack[-1].get("stage") != "review":
                    set_status("Отменять нечего.", False)
                    return False
                snap = stack.pop()
                stop_playback()
                items[:] = copy.deepcopy(snap["items"])
                segs[:] = copy.deepcopy(snap["segs"])
                st["wave_win"] = None
                rebuild_table(select=snap.get("sel"))
                set_status("Действие отменено.", True)
                return True

            # --- редактирование текста и разбивки фраз ---
            def clear_seg_extras(seg):
                for k in ("translation", "note", "wiktionary_ipa", "ipa", "tts_hint",
                          "audio_tags"):
                    seg.pop(k, None)

            def rebuild_table(select=None):
                for iid in tr.get_children():
                    tr.delete(iid)
                for idx, it in enumerate(items):
                    it["i"] = idx
                    it.setdefault("on", bool(it.get("found")))
                    if not isinstance(it.get("auto"), dict):
                        it["auto"] = {"t0": it.get("t0"), "t1": it.get("t1"),
                                      "on": bool(it.get("on"))}
                    tr.insert("", "end", iid=str(idx), values=row_vals(idx))
                update_head()
                if items:
                    k = 0 if select is None else max(0, min(int(select), len(items) - 1))
                    tr.selection_set(str(k))
                    tr.see(str(k))
                    tr.focus_set()
                    on_select()
                else:
                    sync_fields()
                    update_desc()
                    draw_wave()

            def apply_text_change(i, new_text):
                new_text = " ".join(str(new_text or "").split())
                if not new_text:
                    return False
                it = items[i]
                if new_text == str(it.get("text") or "").strip():
                    return True
                old_n = len(ss_import._tokens(it.get("text") or ""))
                new_n = len(ss_import._tokens(new_text))
                push_undo()
                if new_n != old_n:
                    it["words"] = []
                it["text"] = new_text
                segs[i]["text"] = new_text
                clear_seg_extras(segs[i])
                refresh_ui(i)
                return True

            def apply_split(i, left, right):
                it = items[i]
                if not placed(it):
                    set_status("Сначала задайте границы фразы — потом делите.", False)
                    return False
                pair = ss_import.split_phrase(it, left, right)
                if pair is None:
                    set_status("Не удалось разделить: обе части должны быть непустыми.", False)
                    return False
                a_it, b_it = pair
                push_undo()
                a_it["i"], b_it["i"] = i, i + 1
                items[i:i + 1] = [a_it, b_it]
                seg_a = segs[i]
                seg_a["text"] = a_it["text"]
                clear_seg_extras(seg_a)
                segs.insert(i + 1, {"text": b_it["text"]})
                rebuild_table(select=i + 1)
                set_status(f"Фраза {i + 1:02d} разделена на {i + 1:02d} и {i + 2:02d}. "
                           "Поправьте границы, если нужно.", True)
                return True

            def apply_merge(i):
                if i < 0 or i + 1 >= len(items):
                    set_status("Нет следующей фразы для объединения.", False)
                    return False
                merged = ss_import.merge_phrase_items(items[i], items[i + 1])
                push_undo()
                merged["i"] = i
                items[i:i + 2] = [merged]
                seg = segs[i]
                seg["text"] = merged["text"]
                clear_seg_extras(seg)
                del segs[i + 1]
                rebuild_table(select=i)
                set_status(f"Фразы {i + 1:02d} и {i + 2:02d} объединены.", True)
                return True

            def apply_delete(i):
                if len(items) <= 1:
                    set_status("Нельзя удалить единственную фразу — можно выключить её "
                               "«Вкл/выкл».", False)
                    return False
                push_undo()
                del items[i]
                del segs[i]
                rebuild_table(select=min(i, len(items) - 1))
                set_status(f"Фраза {i + 1:02d} удалена.", True)
                return True

            def edit_phrase_dialog(i=None):
                if i is None:
                    i = selected()
                if i is None or not (0 <= i < len(items)):
                    return
                stop_playback()
                ed = tk.Toplevel(dlg)
                ed.title(f"Текст фразы {i + 1:02d}")
                ed.configure(bg=p["app"])
                ed.transient(dlg)
                ed.resizable(True, True)
                ed.geometry("740x240")
                tk.Label(
                    ed, bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w", justify="left",
                    text="Исправьте текст фразы. Чтобы разделить её на две, поставьте курсор "
                         "в место разреза и нажмите «Разделить по курсору».").pack(
                    fill="x", padx=16, pady=(12, 6))
                txt = tk.Text(ed, height=2, wrap="word", font=F_UI, bg=p["input"], fg=p["text"],
                              insertbackground=p["text"], bd=0, highlightthickness=1,
                              highlightbackground=p["border"], highlightcolor=p["accent"],
                              selectbackground=p["sel"], selectforeground=p["text"],
                              padx=8, pady=6)
                txt.pack(fill="x", padx=16)
                txt.insert("1.0", str(items[i].get("text") or ""))
                txt.focus_set()
                hint_var = tk.StringVar(value="")
                tk.Label(ed, textvariable=hint_var, bg=p["app"], fg="#e05c5c",
                         font=F_SMALL, anchor="w").pack(fill="x", padx=16, pady=(6, 0))
                btns = tk.Frame(ed, bg=p["app"])
                btns.pack(fill="x", padx=16, pady=(8, 12))

                def close_ed():
                    try:
                        ed.grab_release()
                    except tk.TclError:
                        pass
                    try:
                        ed.destroy()
                    except tk.TclError:
                        pass
                    try:
                        tr.focus_set()
                    except tk.TclError:
                        pass

                def do_save(_e=None):
                    new = " ".join(txt.get("1.0", "end").split())
                    if not new:
                        hint_var.set("Текст не может быть пустым.")
                        return "break"
                    apply_text_change(i, new)
                    set_status(f"Текст фразы {i + 1:02d} изменён.", True)
                    close_ed()
                    return "break"

                def do_split(_e=None):
                    raw = txt.get("1.0", "end")
                    try:
                        pos = len(txt.get("1.0", "insert"))
                    except tk.TclError:
                        pos = 0
                    left, right = ss_import.split_text_at(raw, pos)
                    if not left or not right:
                        hint_var.set("Поставьте курсор между словами — по обе стороны "
                                     "от него должен остаться текст.")
                        return
                    if apply_split(i, left, right):
                        close_ed()

                def do_merge(_e=None):
                    if i + 1 >= len(items):
                        hint_var.set("Это последняя фраза — объединять не с чем.")
                        return
                    if apply_merge(i):
                        close_ed()

                def do_delete(_e=None):
                    if len(items) <= 1:
                        hint_var.set("Нельзя удалить единственную фразу.")
                        return
                    if apply_delete(i):
                        close_ed()

                txt.bind("<Return>", do_save)
                txt.bind("<Escape>", lambda _e: close_ed())
                ttk.Button(btns, text="Разделить по курсору", command=do_split).pack(
                    side="left", padx=(0, 6))
                ttk.Button(btns, text="⇄ Объединить со следующей", command=do_merge).pack(
                    side="left", padx=(0, 6))
                ttk.Button(btns, text="🗑 Удалить фразу", command=do_delete).pack(side="left")
                ttk.Button(btns, text="Сохранить", style="Accent.TButton",
                           command=do_save).pack(side="right")
                ttk.Button(btns, text="Отмена", command=close_ed).pack(side="right", padx=(0, 8))
                ed.bind("<Escape>", lambda _e: close_ed())
                ed.protocol("WM_DELETE_WINDOW", close_ed)
                try:
                    ed.grab_set()
                except tk.TclError:
                    pass

            def edit_selected():
                i = selected()
                if i is not None:
                    edit_phrase_dialog(i)

            def merge_selected():
                i = selected()
                if i is not None:
                    apply_merge(i)

            def delete_selected():
                i = selected()
                if i is not None:
                    apply_delete(i)

            def on_dbl_click(e):
                iid = tr.identify_row(e.y)
                if iid:
                    edit_phrase_dialog(int(iid))

            def on_f2(_e=None):
                edit_selected()
                return "break"

            tr.bind("<Double-1>", on_dbl_click)
            tr.bind("<F2>", on_f2)

            # --- прослушивание ---
            auto_var = tk.BooleanVar(value=True)

            def set_play_info(key, t0, t1):
                st["play"] = {"key": key, "t0": float(t0), "t1": float(t1)}

            def play_range(t0, t1):
                """Прослушать диапазон [t0, t1] (ползунок воспроизведения)."""
                t0 = max(0.0, float(t0))
                t1 = min(dur_total, float(t1))
                if t1 - t0 < 0.05:
                    return
                key = f"imprange:{t0:.2f}:{t1:.2f}"
                tag = hashlib.sha1(f"{t0:.2f}:{t1:.2f}".encode()).hexdigest()[:10]
                set_status(f"Слушаю с {t0:.2f} по {t1:.2f} с…")

                def worker():
                    try:
                        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                        out = PREVIEW_DIR / f"imp_range_{tag}.wav"
                        ss_import.cut_phrase(st["audio"], t0, t1, out)
                        set_play_info(key, t0, t1)
                        preview_player.play_file(key, str(out))
                    except Exception as e:
                        qd.put(("status_err", f"Не удалось прослушать: {e}"))

                threading.Thread(target=worker, daemon=True).start()

            def play_start_for(i):
                """С какого места слушать фразу: с ползунка, если он внутри неё, иначе с начала."""
                it = items[i]
                a, b = float(it["t0"]), float(it["t1"])
                p = st.get("wave_pos")
                if p is not None and a <= float(p) <= b - 0.05:
                    return float(p)
                return a

            def play_one(i, with_ctx=False, start_t=None):
                it = items[i]
                if not placed(it):
                    set_status("У этой фразы ещё нет границ — включите её или введите время.",
                               False)
                    return
                t0, t1 = float(it["t0"]), float(it["t1"])
                from_pos = start_t is not None and t0 <= float(start_t) <= t1 - 0.05
                if from_pos:
                    t0 = float(start_t)
                if with_ctx:
                    if not from_pos:
                        t0 = max(0.0, t0 - 0.6)
                    t1 = min(dur_total, t1 + 0.6)
                key = f"imp:{i}:{t0:.2f}:{t1:.2f}"
                name = f"imp_slice_{int(t0 * 100)}_{int(t1 * 100)}.wav"
                set_status(f"Слушаю фразу {i + 1:02d}" + (" с запасом…" if with_ctx else "…"))

                def worker():
                    try:
                        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                        out = PREVIEW_DIR / name
                        ss_import.cut_phrase(st["audio"], t0, t1, out)
                        set_play_info(key, t0, t1)
                        preview_player.play_file(key, str(out))
                    except Exception as e:
                        qd.put(("status_err", f"Не удалось прослушать: {e}"))

                threading.Thread(target=worker, daemon=True).start()

            def reset_seq_btn():
                sbtn = st.get("seq_btn")
                if sbtn is not None:
                    try:
                        sbtn.configure(text="▶ Всё подряд")
                    except tk.TclError:
                        pass

            def stop_seq():
                ev = st.get("seq")
                if ev is not None and not ev.is_set():
                    ev.set()
                reset_seq_btn()
                st["play"] = None
                try:
                    preview_player.stop()
                except Exception:
                    pass

            def play_all(start_k=None, start_t=None):
                ev = st.get("seq")
                if ev is not None and not ev.is_set():
                    stop_seq()
                    return
                idxs = [k for k, it in enumerate(items) if it.get("on") and placed(it)]
                if start_k is not None:
                    idxs = [k for k in idxs if k >= start_k]
                if not idxs:
                    set_status("Нет включённых фраз с границами." if start_k is None
                               else "Дальше нет включённых фраз с границами.", False)
                    return
                ev = threading.Event()
                st["seq"] = ev
                sbtn = st.get("seq_btn")
                if sbtn is not None:
                    try:
                        sbtn.configure(text="■ Стоп")
                    except tk.TclError:
                        pass

                def worker():
                    try:
                        for n, k in enumerate(idxs, 1):
                            if ev.is_set():
                                break
                            qd.put(("seq_pos", k))
                            it = items[k]
                            t0, t1 = float(it["t0"]), float(it["t1"])
                            if (n == 1 and start_t is not None
                                    and t0 <= float(start_t) <= t1 - 0.05):
                                t0 = float(start_t)
                            PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                            out = PREVIEW_DIR / f"imp_seq_{n:02d}.wav"
                            ss_import.cut_phrase(st["audio"], t0, t1, out)
                            if ev.is_set():
                                break
                            key = f"impseq:{n}"
                            set_play_info(key, t0, t1)
                            preview_player.play_file(key, str(out))
                            qd.put(("status", f"▶ Всё подряд: {n} из {len(idxs)} — фраза {k + 1:02d}"))
                            deadline = time.time() + (t1 - t0) + 4.0
                            while time.time() < deadline and not ev.is_set():
                                if not preview_player.is_playing(key):
                                    break
                                time.sleep(0.05)
                            if ev.is_set():
                                break
                            time.sleep(0.25)
                        else:
                            qd.put(("status", "▶ Всё подряд: послушали все фразы."))
                    except Exception as e:
                        qd.put(("status_err", f"Не удалось проиграть: {e}"))
                    finally:
                        qd.put(("seq_done", ev))

                threading.Thread(target=worker, daemon=True).start()

            def play_sel(with_ctx=False):
                ev = st.get("seq")
                if ev is not None and not ev.is_set():
                    stop_seq()
                    return
                i = selected()
                if i is None:
                    return
                start = play_start_for(i) if placed(items[i]) else None
                if auto_var.get():
                    play_all(i, start_t=start)
                else:
                    play_one(i, with_ctx, start_t=start)

            def is_playing_now():
                info = st.get("play")
                if not info:
                    return False
                try:
                    return bool(preview_player.is_playing(info["key"]))
                except Exception:
                    return False

            def stop_playback():
                ev = st.get("seq")
                if ev is not None:
                    ev.set()
                st["play"] = None
                try:
                    preview_player.stop()
                except Exception:
                    pass

            def tick_review():
                info = st.get("play")
                if not info:
                    return
                try:
                    if not preview_player.is_playing(info["key"]):
                        return
                    pos = preview_player.position(info["key"])
                except Exception:
                    pos = None
                if pos is None:
                    return
                t = min(float(info["t1"]), float(info["t0"]) + max(0.0, float(pos)))
                win = st.get("wave_win") or (0.0, 1.0)
                if win[0] - 0.05 <= t <= win[1] + 0.05:
                    set_wave_pos(t, from_play=True)

            st["tick"] = tick_review
            st["undo_fn"] = undo_review

            # --- клавиши ---
            def on_space(_e=None):
                # Пробел: пуск/стоп; пуск — с текущей позиции ползунка
                ev = st.get("seq")
                if ev is not None and not ev.is_set():
                    stop_seq()
                    return "break"
                if is_playing_now():
                    stop_playback()
                    set_status("Остановлено.")
                    return "break"
                play_sel(False)
                return "break"

            def on_toggle(_e=None):
                toggle_sel()
                return "break"

            def on_enter(_e=None):
                play_sel(False)
                return "break"

            def hot(which, sign):
                def h(_e=None):
                    nudge(which, sign * step_ms())
                    return "break"
                return h

            tr.bind("<<TreeviewSelect>>", on_select)
            tr.bind("<space>", on_space)
            tr.bind("<Return>", on_enter)
            tr.bind("<slash>", on_toggle)
            tr.bind("<Cyrillic_io>", on_toggle)
            tr.bind("0", reset_wave_zoom)
            tr.bind("<KP_0>", reset_wave_zoom)
            for keys, fn in ((("<bracketleft>", "<Cyrillic_ha>"), hot("t0", -1)),
                             (("<bracketright>", "<Cyrillic_hardsign>"), hot("t0", 1)),
                             (("<comma>", "<Cyrillic_be>"), hot("t1", -1)),
                             (("<period>", "<Cyrillic_yu>"), hot("t1", 1))):
                for ks in keys:
                    tr.bind(ks, fn)

            def act(fn):
                def w():
                    fn()
                    try:
                        tr.focus_set()
                    except tk.TclError:
                        pass
                return w

            ttk.Button(erow, text="↺ Все", command=act(reset_all)).pack(side="right", padx=(6, 0))
            ttk.Button(erow, text="↺ К авто", command=act(reset_selected)).pack(
                side="right", padx=(6, 0))
            ttk.Button(erow, text="Вкл/выкл", command=act(toggle_sel)).pack(
                side="right", padx=(10, 0))

            seq_btn = ttk.Button(trow, text="▶ Всё подряд", command=act(play_all))
            st["seq_btn"] = seq_btn
            ttk.Button(trow, text="▶ Слушать", command=act(lambda: play_sel(False))).pack(
                side="left", padx=(0, 6))
            ttk.Button(trow, text="▶ С запасом", command=act(lambda: play_sel(True))).pack(
                side="left", padx=(0, 6))
            seq_btn.pack(side="left", padx=(0, 10))
            CheckButton(trow, "Автоматически все подряд", auto_var, P, bg_key="app").pack(
                side="left")
            ttk.Button(xrow, text="✎ Изменить текст…", command=edit_selected).pack(
                side="left", padx=(0, 6))
            ttk.Button(xrow, text="⇄ Объединить со следующей",
                       command=act(merge_selected)).pack(side="left", padx=(0, 6))
            ttk.Button(xrow, text="🗑 Удалить фразу", command=act(delete_selected)).pack(
                side="left", padx=(0, 6))
            ttk.Button(xrow, text="↶ Отменить", command=act(undo_review)).pack(
                side="left", padx=(0, 8))
            tk.Label(xrow, text="двойной клик по фразе (или F2) — редактировать текст и делить",
                     bg=p["app"], fg=p["muted"], font=F_SMALL).pack(side="left")
            wscale.bind("<ButtonPress-1>", on_wscale_press)
            wscale.bind("<ButtonRelease-1>", on_wscale_release)
            tk.Label(rf, text="Мышь: левая кнопка — ползунок воспроизведения, правая — начало слева "
                              "от ползунка, конец справа; маркеры можно тянуть мышкой · колесо — "
                              "масштаб · Shift+колесо — сдвиг · 0 — сброс масштаба",
                     bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w", justify="left",
                     wraplength=980).pack(fill="x", pady=(4, 0))
            tk.Label(rf, text="Клавиши: ↑↓ — выбрать фразу · [ ] — начало · , . — конец · "
                              "Пробел — пуск/стоп с позиции · Enter — слушать с позиции · "
                              "/ — вкл/выкл · Ctrl+Z — отменить",
                     bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w", justify="left",
                     wraplength=980).pack(fill="x", pady=(2, 0))

            def go_back():
                if st["busy"]:
                    return
                stop_playback()
                try:
                    rf.destroy()
                except Exception:
                    pass
                st["review_f"] = None
                st["stage"] = "setup"
                st["tick"] = tick_frag
                st["undo_fn"] = undo_setup
                stage_geom("setup")
                setup_f.pack(fill="x")
                set_buttons([("Отмена", dlg.destroy, None),
                             ("Распознать и разметить", start_analyze, "Accent.TButton")])
                set_status("")

            def build_clicked():
                if st["busy"]:
                    return
                kept = [{"seg": segs[i], "t0": items[i]["t0"], "t1": items[i]["t1"]}
                        for i in range(len(items))
                        if items[i].get("on") and placed(items[i])]
                if not kept:
                    set_status("Не выбрано ни одной фразы — включите хотя бы одну.", False)
                    return
                stop_playback()
                doc = ss_import.finalize_doc(st["doc"], kept)
                meta = doc.get("metadata")
                if not isinstance(meta, dict):
                    meta = {}
                    doc["metadata"] = meta
                title = (title_var.get().strip() or str(meta.get("title") or "")
                         or Path(st["text"]).stem)
                meta["title"] = title
                text_path = Path(st["text"])
                if text_path.suffix.lower() == ".ss":
                    out_ss = text_path
                    need_confirm = False
                else:
                    out_ss = text_path.with_suffix(".ss")
                    need_confirm = out_ss.exists()
                # Путь к исходному аудио — относительно папки .ss, чтобы урок
                # можно было переносить; на другой диск — абсолютный
                audio_abs = Path(st["audio"]).resolve()
                try:
                    rel = os.path.relpath(audio_abs, out_ss.parent.resolve())
                    meta["source_audio"] = rel.replace("\\", "/")
                except ValueError:
                    meta["source_audio"] = str(audio_abs)
                if need_confirm:
                    ok = ask_confirm(dlg, P(), f"Файл {out_ss.name} уже существует. Заменить его?",
                                     "Урок из аудио/видео")
                    if not ok:
                        return
                do_tr = bool(tr_var.get())
                do_notes = do_tr
                do_ipa = bool(ipa_var.get())
                ds_key = load_deepseek_key()
                st["busy"] = True
                st["stage"] = "building"
                st["cancel"] = threading.Event()
                cancel_ev = st["cancel"]
                set_buttons([("Отменить", cancel_work, None)])
                bar_on()
                set_status("Готовлю текст урока…")

                def worker():
                    try:
                        warnings = []
                        if do_tr and not ds_key:
                            warnings.append("перевод, заметки, описание и теги пропущены: "
                                            "нет ключа DeepSeek")
                            if do_ipa:
                                warnings += enrich_ss_doc(
                                    doc, do_ipa=True,
                                    progress=lambda m: qd.put(("status", m)), cancel=cancel_ev)
                        elif do_tr or do_ipa:
                            warnings += enrich_ss_doc(
                                doc, deepseek_key=ds_key if do_tr else "",
                                do_translate=do_tr, do_notes=do_notes, do_ipa=do_ipa,
                                do_meta=do_tr,
                                progress=lambda m: qd.put(("status", m)), cancel=cancel_ev)
                        if cancel_ev.is_set():
                            return
                        qd.put(("status", "Записываю .ss…"))
                        atomic_write_text(out_ss, json.dumps(doc, ensure_ascii=False, indent=2),
                                          backup=out_ss.exists())
                        qd.put(("built", str(out_ss), warnings))
                    except ss_import.CancelledError:
                        return
                    except Exception as e:
                        qd.put(("error", str(e)))

                threading.Thread(target=worker, daemon=True).start()

            st["go_back"] = go_back
            st["build_clicked"] = build_clicked
            set_buttons([("← Назад", go_back, None),
                         ("Отмена", dlg.destroy, None),
                         ("Собрать урок", build_clicked, "Accent.TButton")])
            set_status("Шаг 2 из 2: проверьте фразы и границы, затем нажмите «Собрать урок».")

            # Первая фраза выбрана сразу — волна видна без лишнего клика
            if items:
                tr.selection_set("0")
                on_select()
                tr.focus_set()

        def finish_import(ss_path, warnings):
            try:
                dlg.destroy()
            except tk.TclError:
                pass
            for w in warnings or []:
                log_line("⚠ " + w)
            add_paths([ss_path])
            idx = -1
            for k, f in enumerate(files):
                try:
                    if Path(f) == Path(ss_path):
                        idx = k
                        break
                except Exception:
                    continue
            refresh_list()
            if idx < 0:
                return
            try:
                tree.selection_set(str(idx))
            except tk.TclError:
                pass
            log_line(f"≡ {Path(ss_path).name}: урок из аудио — собираю озвучку")
            start([idx])

        def poll_dlg():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            try:
                while True:
                    m = qd.get_nowait()
                    if m[0] == "status":
                        set_status(m[1])
                    elif m[0] == "status_err":
                        set_status(m[1], False)
                    elif m[0] == "full_wave":
                        if m[1] == audio_var.get().strip().strip('"'):
                            st["full_path"] = m[1]
                            st["full_dur"] = float(m[2])
                            st["full_env"] = m[3]
                            st["frag"] = [0.0, round(float(m[2]), 3)]
                            st["frag_pos"] = 0.0
                            try:
                                fscale.configure(from_=0.0, to=max(0.01, float(m[2])))
                            except tk.TclError:
                                pass
                            set_frag(0.0, float(m[2]))
                            set_frag_pos(0.0)
                    elif m[0] == "full_wave_err":
                        if m[1] == audio_var.get().strip().strip('"'):
                            clear_frag("Не удалось прочитать файл: " + str(m[2])[:100])
                    elif m[0] == "seq_pos":
                        k = int(m[1])
                        wtr = st.get("tr")
                        if wtr is not None and st.get("stage") == "review":
                            try:
                                if wtr.exists(str(k)):
                                    wtr.selection_set(str(k))
                                    wtr.see(str(k))
                            except tk.TclError:
                                pass
                    elif m[0] == "seq_done":
                        ev2 = st.get("seq")
                        # Старый остановленный поток мог прислать seq_done уже
                        # после запуска нового воспроизведения — такое не трогаем
                        if len(m) > 1 and m[1] is not ev2:
                            continue
                        if ev2 is not None:
                            try:
                                ev2.set()
                            except Exception:
                                pass
                        st["seq"] = None
                        st["play"] = None
                        sb = st.get("seq_btn")
                        if sb is not None:
                            try:
                                sb.configure(text="▶ Всё подряд")
                            except tk.TclError:
                                pass
                    elif m[0] == "error":
                        st["busy"] = False
                        bar_off()
                        if st["stage"] == "building" and st.get("go_back"):
                            st["stage"] = "review"
                            set_buttons([("← Назад", st["go_back"], None),
                                         ("Отмена", dlg.destroy, None),
                                         ("Собрать урок", st["build_clicked"], "Accent.TButton")])
                        else:
                            st["stage"] = "setup"
                            st["tick"] = tick_frag
                            st["undo_fn"] = undo_setup
                            stage_geom("setup")
                            setup_f.pack(fill="x")
                            set_buttons([("Отмена", dlg.destroy, None),
                                         ("Распознать и разметить", start_analyze, "Accent.TButton")])
                        set_status(m[1], False)
                    elif m[0] == "review":
                        st["busy"] = False
                        bar_off()
                        show_review(*m[1:])
                    elif m[0] == "built":
                        finish_import(m[1], m[2])
            except queue.Empty:
                pass
            try:
                dlg.after(150, poll_dlg)
            except tk.TclError:
                pass

        def tick_playhead():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            try:
                fn = st.get("tick")
                if fn is not None:
                    fn()
            except tk.TclError:
                pass
            except Exception:
                pass
            try:
                dlg.after(80, tick_playhead)
            except tk.TclError:
                pass

        def ui_undo(_e=None):
            fn = st.get("undo_fn")
            if fn is not None:
                try:
                    fn()
                except tk.TclError:
                    pass
            return "break"

        def ui_ctrl_key(e):
            if not (getattr(e, "state", 0) & 0x0004):
                return None
            ks = str(getattr(e, "keysym", ""))
            if ks in ("z", "Z", "Cyrillic_ya", "Cyrillic_YA", "??"):
                return ui_undo(e)
            return None

        for seq in ("<Control-z>", "<Control-Z>", "<Control-Cyrillic_ya>",
                    "<Control-Cyrillic_YA>"):
            try:
                dlg.bind(seq, ui_undo)
            except tk.TclError:
                pass
        try:
            dlg.bind("<Control-KeyPress>", ui_ctrl_key)
        except tk.TclError:
            pass

        set_buttons([("Отмена", dlg.destroy, None),
                     ("Распознать и разметить", start_analyze, "Accent.TButton")])
        poll_dlg()
        tick_playhead()

    def poll_previews():
        try:
            while True:
                m = q_prev.get_nowait()
                if m[0] == "ok":
                    try: voice_picker.redraw_rows()
                    except Exception: pass
                elif m[0] == "err":
                    log_line(f"⚠ Не удалось воспроизвести превью «{m[1]}»: {m[2]}")
                elif m[0] == "log":
                    log_line(m[1])
                elif m[0] == "edge_previews":
                    edge_previews.update(m[1])
                    try: voice_picker.redraw_rows()
                    except Exception: pass
        except queue.Empty:
            pass
        root.after(200, poll_previews)

    def gen_edge_previews_async():
        def worker():
            try:
                new = ensure_edge_previews(VOICES, log=lambda s: q_prev.put(("log", s)))
                if new: q_prev.put(("edge_previews", new))
            except Exception as e:
                q_prev.put(("log", f"⚠ превью Edge: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def update_engine_ui():
        eng = engine_var.get()
        is_eleven = (eng == "ElevenLabs")
        is_kokoro = (eng == "Kokoro (локально)")
        if is_eleven:
            eleven_row.grid()
            refresh_model_list()
            names = list(eleven_map.keys()) or list(ELEVEN_FALLBACK.keys())
            voice_picker.set_voices(names)
            want = settings.get("eleven_voice")
            if voice_var.get() not in names:
                voice_var.set(want if want in names else names[0])
            if eleven_key and not eleven_cache:
                refresh_eleven_voices_async(show_errors=False)
        else:
            eleven_row.grid_remove()
        if is_kokoro:
            kokoro_row.grid()
            kk_update_status()
            names = kokoro_tts.voices_list()
            voice_picker.set_voices(names)
            want = settings.get("kokoro_voice")
            if voice_var.get() not in names:
                voice_var.set(want if want in names else names[0])
        else:
            kokoro_row.grid_remove()
        if not is_eleven and not is_kokoro:
            voice_picker.set_voices(VOICES)
            if voice_var.get() not in VOICES:
                voice_var.set(settings.get("voice") if settings.get("voice") in VOICES else VOICES[0])
            if len(edge_previews) < len(VOICES):
                gen_edge_previews_async()

    def on_model_change(_e=None):
        # Голоса зависят от модели — перечитываем список
        mid = model_id_from_label(model_var.get())
        if emotions_var.get() and mid not in ELEVEN_TAG_MODELS:
            log_line("⚠ Выбранная модель не понимает теги эмоций — тег будет прочитан вслух.")
        if eleven_key:
            refresh_eleven_voices_async(show_errors=False)
        update_rate_range()

    model_cb.bind("<<ComboboxSelected>>", on_model_change)

    def on_engine_change(_e=None):
        update_engine_ui()
        on_emotions_change()

    engine_cb.bind("<<ComboboxSelected>>", on_engine_change)

    try:
        _rate_init = int(round(float(settings["rate"])))
    except (TypeError, ValueError):
        _rate_init = 0
    _rate_init = max(-50, min(50, _rate_init))
    rate_var = tk.IntVar(value=_rate_init)
    rate_entry_var = tk.StringVar(value=str(_rate_init))

    def _rate_bounds():
        # ElevenLabs принимает скорость только в диапазоне 0.7–1.2 (−30…+20 %)
        return (-30, 20) if engine_var.get() == "ElevenLabs" else (-50, 50)

    def _speed_supported():
        """Модель ElevenLabs принимает voice_settings.speed?"""
        if engine_var.get() != "ElevenLabs":
            return True
        return model_id_from_label(model_var.get()) not in ELEVEN_NO_SPEED

    def _rate_from_slider(v):
        try: iv = int(round(float(v)))
        except (ValueError, tk.TclError): return
        rate_var.set(iv)
        if rate_entry_var.get() != str(iv): rate_entry_var.set(str(iv))

    def _apply_rate_entry(_e=None):
        try: iv = int(round(float(rate_entry_var.get().strip().replace(",", "."))))
        except (ValueError, tk.TclError): iv = rate_var.get()
        lo, hi = _rate_bounds()
        iv = max(lo, min(hi, iv))
        if iv != rate_var.get(): rate_var.set(iv)
        if rate_entry_var.get() != str(iv): rate_entry_var.set(str(iv))
        return "break"

    label(sbody, "Скорость").grid(row=3, column=0, sticky="w", pady=5)
    _sp_box = frame(sbody, bg="panel")
    _sp_box.grid(row=3, column=1, sticky="ew", padx=(14, 8))
    rate_scale = ttk.Scale(_sp_box, from_=-50, to=50, variable=rate_var, orient="horizontal",
                           command=_rate_from_slider)
    rate_scale.pack(fill="x")
    rate_hint = label(_sp_box, "", fg="muted", font=F_SMALL)
    rate_hint.pack(anchor="w")
    _rate_box = frame(sbody, bg="panel")
    _rate_box.grid(row=3, column=2, sticky="e")
    _rate_entry = ttk.Entry(_rate_box, textvariable=rate_entry_var, width=5, justify="center")
    _rate_entry.pack(side="left")
    _rate_entry.bind("<FocusOut>", _apply_rate_entry)
    _rate_entry.bind("<Return>", _apply_rate_entry)
    label(_rate_box, "%", fg="muted").pack(side="left", padx=(3, 0))

    def update_rate_range():
        lo, hi = _rate_bounds()
        rate_scale.configure(from_=lo, to=hi)
        iv = max(lo, min(hi, int(rate_var.get())))
        if iv != rate_var.get():
            rate_var.set(iv)
        if rate_entry_var.get() != str(iv):
            rate_entry_var.set(str(iv))
        ok = _speed_supported()
        # Модель без поддержки скорости — настройка неактивна
        rate_scale.configure(state="normal" if ok else "disabled")
        _rate_entry.configure(state="normal" if ok else "disabled")
        rate_hint.configure(text=f"{lo}…+{hi} %" if ok else "модель не поддерживает скорость")

    def on_emotions_change():
        # Теги понимает только Eleven v3 — переключаемся на неё автоматически
        if emotions_var.get() and engine_var.get() == "ElevenLabs":
            mid = model_id_from_label(model_var.get())
            if mid not in ELEVEN_TAG_MODELS:
                want = model_label_from_id("eleven_v3")
                if want in model_names():
                    model_var.set(want)
                    log_line("ℹ Эмоции включены: выбрана модель Eleven v3 — только она понимает теги.")
                else:
                    emotions_var.set(False)
                    log_line("⚠ Для тегов эмоций нужна модель Eleven v3 — она недоступна.")
        update_rate_range()

    emotions_var.trace_add("write", lambda *_: on_emotions_change())
    if emotions_var.get():
        on_emotions_change()   # сохранённые настройки могли остаться с моделью без тегов

    rep_var = tk.IntVar(value=int(settings["repeats"]))
    label(sbody, "Повторов").grid(row=4, column=0, sticky="w", pady=5)
    ttk.Spinbox(sbody, from_=1, to=10, width=6, textvariable=rep_var).grid(row=4, column=1, sticky="w", padx=(14, 0))

    pause_var = tk.IntVar(value=int(settings["pause"]))
    label(sbody, "Пауза после фразы").grid(row=5, column=0, sticky="w", pady=5)
    pf = frame(sbody)
    pf.grid(row=5, column=1, sticky="w", padx=(14, 0))
    ttk.Spinbox(pf, from_=0, to=300, increment=5, width=6, textvariable=pause_var).pack(side="left")
    label(pf, "  %", fg="muted").pack(side="left")
    # Отрицательная пауза ломает склейку: при -100% пауза становится нулевой,
    # при меньших значениях — отрицательной. Держим поле в пределах 0…300.
    def _clamp_pause(*_):
        try:
            v = int(pause_var.get())
        except (tk.TclError, ValueError):
            return
        if v < 0:
            pause_var.set(0)
        elif v > 300:
            pause_var.set(300)
    pause_var.trace_add("write", _clamp_pause)
    _clamp_pause()

    over_var = tk.BooleanVar(value=bool(settings["overwrite"]))
    open_var = tk.BooleanVar(value=bool(settings["open_after"]))
    player_var = tk.BooleanVar(value=bool(settings.get("add_player", True)))

    CheckButton(sbody, "Пересоздавать готовое аудио", over_var, P).grid(
        row=6, column=0, columnspan=3, sticky="w", pady=(10, 2))
    CheckButton(sbody, "Открыть папку после завершения", open_var, P).grid(
        row=7, column=0, columnspan=3, sticky="w", pady=2)
    CheckButton(sbody, "Добавлять плеер в VLC-экспорт", player_var, P).grid(
        row=8, column=0, columnspan=3, sticky="w", pady=2)
    label(sbody, "Изменения применятся при следующей сборке", fg="muted", font=F_SMALL).grid(
        row=9, column=0, columnspan=3, sticky="w", pady=(10, 0))

    out_panel, obody = panel(right, "Сохранение")
    out_panel.pack(fill="x", pady=(14, 0))
    obody.columnconfigure(0, weight=1)
    out_var = tk.StringVar(value=settings["out"])
    ttk.Entry(obody, textvariable=out_var).grid(row=0, column=0, sticky="ew", padx=(0, 8))
    out_var.trace_add("write", lambda *_: refresh_list())

    def pick_out():
        d = pick_folder("Папка для mp3", out_var.get(),
                        [out_var.get(), settings.get("vlc_out")])
        if d: out_var.set(d)

    def open_out():
        p = Path(out_var.get())
        p.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt": os.startfile(str(p))
            else: subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(p)])
        except Exception as e: log_line(f"Не удалось открыть папку: {e}")

    ttk.Button(obody, text="Выбрать…", command=pick_out).grid(row=0, column=1)
    ttk.Button(obody, text="Открыть папку", command=open_out).grid(row=1, column=0, columnspan=2,
                                                                    sticky="w", pady=(10, 0))

    bottom = frame(root, bg="app")
    bottom.grid(row=2, column=0, sticky="nsew", padx=24, pady=(14, 20))
    bottom.columnconfigure(0, weight=1)

    acts = frame(bottom, bg="app")
    acts.grid(row=0, column=0, sticky="ew")
    # Скрытые кнопки оставлены для совместимости со старыми обработчиками
    # состояния busy: видимое действие теперь одно — primary_btn.
    gen_all_btn = ttk.Button(acts, text="▶  Все файлы", command=lambda: start(None))
    gen_sel_btn = ttk.Button(acts, text="▶  Выбранные",
                             command=lambda: start([int(i) for i in tree.selection()]))
    force_reset = tk.BooleanVar(value=False)
    all_btn = ttk.Button(acts, text="⚡  Всё сразу", command=lambda: run_all_pipeline())
    preview_btn = ttk.Button(acts, text="👁  Предпросмотр",
                             command=lambda: preview_like_phone())

    # «Ещё»: сюда убраны действия, которые не должны конкурировать с главной кнопкой
    _mp = P()
    export_menu = tk.Menu(root, tearoff=0, bg=_mp["panel"], fg=_mp["text"],
                          activebackground=_mp["accent"], activeforeground=_mp["white"], bd=0)
    export_menu.add_command(label="Урок из аудио/видео и текста…",
                            command=lambda: import_audio_dialog())
    export_menu.add_separator()
    export_menu.add_command(label="Собрать аудио для всех",
                            command=lambda: start(None))
    export_menu.add_command(label="Собрать аудио для выбранных",
                            command=lambda: start([int(i) for i in tree.selection()]))
    export_menu.add_checkbutton(label="Пересоздать аудио и вопросы", variable=force_reset)
    export_menu.add_separator()
    export_menu.add_command(label="Уроки в папку (для плеера)",
                            command=lambda: export_player())
    export_menu.add_command(label="Уроки .lesson на компьютер",
                            command=lambda: export_lesson_files())
    export_menu.add_command(label="Уроки в GitHub (синхронизация)",
                            command=lambda: export_lesson_v2())
    export_menu.add_command(label="Обновить плеер на GitHub",
                            command=lambda: update_player_click())
    export_menu.add_separator()
    export_menu.add_command(label="Предпросмотр выбранного",
                            command=lambda: preview_like_phone())
    export_menu.add_command(label="Подготовить вопросы Practice",
                            command=lambda: generate_quizzes())
    export_menu.add_command(label="Описания уроков (DeepSeek)",
                            command=lambda: generate_summaries())
    export_menu.add_command(label="Practice: ключ и промты",
                            command=lambda: practice_settings_dialog())
    export_menu.add_command(label="Токены и мастер-пароль (для плееров)",
                            command=lambda: tokens_dialog())
    export_menu.add_separator()
    export_menu.add_command(label="Для VLC (mp4 + субтитры)",
                            command=lambda: export_for_vlc())

    primary_btn = ttk.Button(acts, text="Сделать всё", style="Accent.TButton",
                             command=lambda: primary_action())
    primary_btn.pack(side="left")
    # Экспорт .lesson: в выбранной папке — папка на урок со всеми файлами
    lesson_btn = ttk.Button(acts, text="⤓  .lesson",
                            command=lambda: export_lesson_files())
    lesson_btn.pack(side="left", padx=(10, 0))
    summary_btn = ttk.Button(acts, text="✎  Описания",
                             command=lambda: generate_summaries())
    summary_btn.pack(side="left", padx=(10, 0))
    export_btn = ttk.Button(acts, text="Ещё ▾",
                            command=lambda: export_menu.tk_popup(
                                export_btn.winfo_rootx(),
                                export_btn.winfo_rooty() + export_btn.winfo_height()))
    export_btn.pack(side="left", padx=(10, 0))
    cancel_btn = ttk.Button(acts, text="■  Остановить", state="disabled")
    cancel_btn.pack(side="left", padx=(10, 0))
    status_var = tk.StringVar(value="Готово к работе")
    label(acts, textvariable=status_var, bg="app", fg="muted").pack(side="left", padx=10)

    def update_gen_buttons(*_):
        try:
            if busy["mode"]:
                gen_sel_btn.configure(state="disabled")
            else:
                gen_sel_btn.configure(state="normal" if tree.selection() else "disabled")
        except tk.TclError:
            pass
        update_primary_button()

    tree.bind("<<TreeviewSelect>>", update_gen_buttons)

    bar = ttk.Progressbar(bottom, mode="determinate")
    bar.grid(row=1, column=0, sticky="ew", pady=(12, 10))

    log_wrap = frame(bottom, bg="app")
    log_wrap.grid(row=2, column=0, sticky="nsew")
    bottom.rowconfigure(2, weight=1)
    log = reg(tk.Text(log_wrap, height=6, bd=0, highlightthickness=1, relief="flat", font=("Consolas", 9),
                      state="disabled", wrap="word", padx=10, pady=8),
              bg="logbg", fg="text", insertbackground="text", highlightbackground="border",
              selectbackground="sel")
    log.pack(fill="both", expand=True)
    log.tag_configure("err", foreground="#e05c5c")

    root.columnconfigure(0, weight=1)
    root.rowconfigure(1, weight=1)
    root.rowconfigure(2, weight=0)

    def log_line(s, kind=None):
        # kind="err" — строка ошибки: красная, чтобы сразу бросалась в глаза
        log.configure(state="normal")
        if kind:
            log.insert("end", s + "\n", kind)
        else:
            log.insert("end", s + "\n")
        log.see("end")
        log.configure(state="disabled")

    def log_err(s):
        log_line(s, "err")

    def apply_theme():
        style_ttk()
        p = P()
        log.tag_configure("err", foreground="#e05c5c" if state["theme"] == "dark" else "#c0392b")
        for w, m in themed:
            try: w.configure(**{opt: p[key] for opt, key in m.items()})
            except tk.TclError: pass
        redraw_dz()
        refresh_list()
        theme_btn._draw()
        for pw in list(sp.PlayerWindow._open):
            try:
                if pw.winfo_exists(): pw.apply_palette(p)
            except Exception: pass
        for cb in list(CheckButton._all):
            try:
                if cb.winfo_exists(): cb.apply_palette()
            except Exception: pass
        try: voice_picker.apply_palette()
        except Exception: pass

    if dnd:
        def on_drop(event):
            add_paths(root.tk.splitlist(event.data))
            redraw_dz(False)
            return event.action
        def on_enter(event):
            redraw_dz(True)
            return event.action
        def on_leave(event):
            redraw_dz(False)
            return event.action
        for w in (dz, tree):
            w.drop_target_register(DND_FILES)
            w.dnd_bind("<<Drop>>", on_drop)
            w.dnd_bind("<<DropEnter>>", on_enter)
            w.dnd_bind("<<DropLeave>>", on_leave)

    q = queue.Queue()
    cancel = threading.Event()
    busy = {"mode": None}

    def work(jobs, cfg, total):
        done = 0
        results = []
        try:
            for txt, out, chunks, extras, tts_hints in jobs:
                q.put(("log", f"▶ {Path(txt).name}"))

                def step(msg, _name=Path(txt).name):
                    nonlocal done
                    done += 1
                    q.put(("progress", done, total, f"{_name}: {msg}"))

                real, exp = build_file(chunks, extras, tts_hints, out, cfg, step, cancel)
                m, s = divmod(int(real), 60)
                q.put(("log", f"✔ {Path(out).name}  ({m} мин {s:02d} с)"))
                if abs(real - exp) > 2:
                    q.put(("log", "⚠ Длительность отличается от расчётной больше чем на 2 с."))
                results.append(out)
            q.put(("done", results))
        except Cancelled:
            q.put(("cancelled",))
        except Exception as e:
            q.put(("error", friendly_error(e)))

    def finish(text):
        busy["mode"] = None
        status_var.set(text)
        gen_all_btn.configure(state="normal")
        export_btn.configure(state="normal")
        preview_btn.configure(state="normal")
        cancel_btn.configure(state="disabled")
        refresh_list()

    def unlock_controls():
        """Возвращает кнопки в рабочее состояние после фоновой операции."""
        busy["mode"] = None
        cancel_btn.configure(state="disabled")
        gen_all_btn.configure(state="normal")
        gen_sel_btn.configure(state="normal" if tree.selection() else "disabled")
        export_btn.configure(state="normal")
        preview_btn.configure(state="normal")
        primary_btn.configure(state="normal")
        try:
            summary_btn.configure(state="normal")
        except tk.TclError:
            pass
        update_primary_button()

    def poll():
        try:
            while True:
                m = q.get_nowait()
                if m[0] == "progress":
                    bar["maximum"], bar["value"] = m[2], m[1]
                    status_var.set(m[3])
                elif m[0] == "log":
                    log_line(m[1])
                elif m[0] == "log_err":
                    log_line(m[1], "err")
                elif m[0] == "player_done":
                    done, total, base_dir = m[1], m[2], m[3]
                    was_cancelled = len(m) > 4 and m[4]
                    busy["mode"] = None
                    cancel_btn.configure(state="disabled")
                    gen_all_btn.configure(state="normal")
                    gen_sel_btn.configure(state="normal" if tree.selection() else "disabled")
                    export_btn.configure(state="normal")
                    preview_btn.configure(state="normal")
                    if was_cancelled:
                        status_var.set(f"Экспорт уроков остановлен: готово {done} из {total}")
                    else:
                        status_var.set(f"Уроки для плеера готовы: {done} из {total}")
                    if done == 0 and not was_cancelled:
                        warn("Не удалось собрать ни одного урока.\n"
                             "Подробности — в журнале внизу окна.")
                    elif done and open_var.get():
                        try:
                            if os.name == "nt":
                                os.startfile(base_dir)
                            else:
                                subprocess.Popen(["open" if sys.platform == "darwin"
                                                  else "xdg-open", base_dir])
                        except Exception as e:
                            log_line(f"Не удалось открыть папку: {e}", "err")
                elif m[0] == "lesson_done":
                    done, total, repo, folder = m[1], m[2], m[3], m[4]
                    was_cancelled = len(m) > 5 and m[5]
                    skipped = m[6] if len(m) > 6 else 0
                    busy["mode"] = None
                    cancel_btn.configure(state="disabled")
                    gen_all_btn.configure(state="normal")
                    gen_sel_btn.configure(state="normal" if tree.selection() else "disabled")
                    export_btn.configure(state="normal")
                    preview_btn.configure(state="normal")
                    # Сводка — в статус-строке, без модального окна
                    if was_cancelled:
                        status_var.set(f"Выгрузка остановлена: {done} из {total}")
                    else:
                        tail = f" · без изменений: {skipped}" if skipped else ""
                        status_var.set(f"Выгружено в GitHub: {done} из {total}{tail}")
                        log_line(f"☁ Готово: {done} из {total}{tail}. "
                                 f"Плеер: https://{repo.split('/')[0].lower()}.github.io/"
                                 f"{repo.split('/')[-1]}/player.html")
                    refresh_list()
                elif m[0] == "lesson_error":
                    busy["mode"] = None
                    cancel_btn.configure(state="disabled")
                    gen_all_btn.configure(state="normal")
                    gen_sel_btn.configure(state="normal" if tree.selection() else "disabled")
                    export_btn.configure(state="normal")
                    preview_btn.configure(state="normal")
                    status_var.set("Выгрузка уроков формата 2 не удалась")
                    err(f"Не удалось выгрузить уроки формата 2:\n{m[1]}")
                elif m[0] == "quiz_done":
                    done, total, failed = m[1], m[2], m[3]
                    was_cancelled = len(m) > 4 and m[4]
                    unlock_controls()
                    if was_cancelled:
                        status_var.set(f"Подготовка вопросов остановлена: {done} из {total}")
                    else:
                        tail = f" · ошибок: {failed}" if failed else ""
                        status_var.set(f"Вопросы Practice готовы: {done} из {total}{tail}")
                        log_line(f"🧠 Practice: готово {done} из {total}{tail}")
                elif m[0] == "summary_done":
                    done_n, total_n, failed_n = m[1], m[2], m[3]
                    was_cancelled = len(m) > 4 and m[4]
                    unlock_controls()
                    if was_cancelled:
                        status_var.set(f"Описания остановлены: готово {done_n} из {total_n}")
                    else:
                        tail = f" · ошибок: {failed_n}" if failed_n else ""
                        status_var.set(f"Описания готовы: {done_n} из {total_n}{tail}")
                        log_line(f"✎ Описания: готово {done_n} из {total_n}{tail}")
                elif m[0] == "pipeline_done":
                    done_n, total_n, failed_n = m[1], m[2], m[3]
                    was_cancelled = len(m) > 4 and m[4]
                    failures = m[5] if len(m) > 5 else []
                    unlock_controls()
                    all_btn.configure(state="normal")
                    if was_cancelled:
                        status_var.set(f"Остановлено: готово {done_n} из {total_n}")
                    else:
                        tail = f" · ошибок: {failed_n}" if failed_n else ""
                        head = "Готово с ошибками" if failed_n else "Всё готово"
                        status_var.set(f"{head}: {done_n} из {total_n}{tail}")
                        log_line(f"⚡ {head}: {done_n} из {total_n}{tail}")
                    # Что именно не выполнено и на каком этапе — красным
                    if failures:
                        log_line(f"Не выполнено ({len(failures)}):", "err")
                        for line in failures:
                            log_line("· " + line, "err")
                    refresh_list()
                elif m[0] == "pipeline_error":
                    unlock_controls()
                    all_btn.configure(state="normal")
                    status_var.set("Конвейер не завершился")
                    err(f"Не удалось выполнить всё сразу:\n{m[1]}")
                elif m[0] == "vlc_done":
                    done, total, base_dir = m[1], m[2], m[3]
                    was_cancelled = len(m) > 4 and m[4]
                    busy["mode"] = None
                    cancel_btn.configure(state="disabled")
                    gen_all_btn.configure(state="normal")
                    gen_sel_btn.configure(state="normal" if tree.selection() else "disabled")
                    export_btn.configure(state="normal")
                    preview_btn.configure(state="normal")
                    if was_cancelled:
                        status_var.set(f"Экспорт остановлен: готово {done} из {total}")
                    else:
                        status_var.set(f"Для VLC готово: {done} из {total}")
                    if done == 0 and not was_cancelled:
                        warn("Не удалось экспортировать ни одного урока.\n"
                             "Подробности — в журнале внизу окна.")
                    elif done and open_var.get():
                        try:
                            if os.name == "nt":
                                os.startfile(base_dir)
                            else:
                                subprocess.Popen(["open" if sys.platform == "darwin"
                                                  else "xdg-open", base_dir])
                        except Exception as e:
                            log_line(f"Не удалось открыть папку: {e}", "err")
                elif m[0] == "lesson_export_done":
                    done, total, base_dir = m[1], m[2], m[3]
                    was_cancelled = len(m) > 4 and m[4]
                    failures = m[5] if len(m) > 5 else []
                    busy["mode"] = None
                    cancel_btn.configure(state="disabled")
                    lesson_btn.configure(state="normal")
                    export_btn.configure(state="normal")
                    primary_btn.configure(state="normal")
                    update_primary_button()
                    if was_cancelled:
                        status_var.set(f"Экспорт .lesson остановлен: {done} из {total}")
                    else:
                        status_var.set(f"Экспорт .lesson: {done} из {total}")
                    if failures:
                        log_line(f"Не выполнено ({len(failures)}):", "err")
                        for line in failures:
                            log_line("· " + line, "err")
                    if done == 0 and not was_cancelled:
                        warn("Не удалось экспортировать ни одного урока.\n"
                             "Подробности — в журнале внизу окна.")
                    elif done and open_var.get():
                        try:
                            if os.name == "nt":
                                os.startfile(base_dir)
                            else:
                                subprocess.Popen(["open" if sys.platform == "darwin"
                                                  else "xdg-open", base_dir])
                        except Exception as e:
                            log_line(f"Не удалось открыть папку: {e}", "err")
                elif m[0] == "gh_check":
                    for w in root.winfo_children():
                        cb = getattr(w, "_gh_check", None)
                        if cb:
                            try:
                                cb(m[1], m[2])
                            except tk.TclError:
                                pass
                elif m[0] == "ui_call":
                    # Выполнить функцию в главном потоке (результаты фоновых проверок)
                    try:
                        m[1]()
                    except Exception:
                        pass
                elif m[0] == "player_update_done":
                    busy["mode"] = None
                    export_btn.configure(state="normal")
                    preview_btn.configure(state="normal")
                    status_var.set("Плеер обновлён" if m[1] else "Плеер уже актуален")
                    log_line(("✔ " if m[1] else "· ") + m[2].replace("\n\n", " "))
                    msg(m[2], "Плеер")
                elif m[0] == "player_update_error":
                    busy["mode"] = None
                    export_btn.configure(state="normal")
                    preview_btn.configure(state="normal")
                    status_var.set("Не удалось обновить плеер")
                    err(f"Не удалось обновить плеер на GitHub:\n{m[1]}")
                elif m[0] == "player_auto_done":
                    # Автообновление при запуске: тихо, только журнал и статус
                    if m[1]:
                        log_line("☁ Плеер обновлён при запуске: " + m[2].split("\n")[0])
                        status_var.set("Плеер обновлён на GitHub")
                    else:
                        log_line("· Плеер на GitHub актуален")
                elif m[0] == "player_auto_error":
                    log_line("⚠ Плеер при запуске не обновлён: " + m[1])
                elif m[0] == "uploaded_map":
                    uploaded.update(m[1])
                    refresh_list()
                elif m[0] == "preview_done":
                    unlock_controls()
                    status_var.set("Предпросмотр открыт в браузере")
                    log_line("✔ Предпросмотр открыт: " + m[1])
                    try:
                        if os.name == "nt":
                            os.startfile(m[1])
                        else:
                            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", m[1]])
                    except Exception as e:
                        err(f"Не удалось открыть браузер:\n{e}\n\nОткройте вручную:\n{m[1]}")
                elif m[0] == "preview_error":
                    unlock_controls()
                    status_var.set("Предпросмотр не удался")
                    log_err("✖ Предпросмотр: " + m[1])
                    err(f"Не удалось открыть предпросмотр:\n{m[1]}")
                elif m[0] == "gh_player_done":
                    for w in root.winfo_children():
                        cb = getattr(w, "_gh_player_done", None)
                        if cb:
                            try:
                                cb()
                            except tk.TclError:
                                pass
                elif m[0] == "done":
                    finish(f"Готово! Файлов создано: {len(m[1])}")
                    bar["value"] = bar["maximum"]
                    refresh_list()
                    if m[1] and open_var.get():
                        try: reveal(m[1][-1])
                        except Exception as e: log_line(f"Не удалось открыть папку: {e}", "err")
                elif m[0] == "cancelled":
                    finish("Остановлено")
                    log_line("■ Остановлено пользователем")
                elif m[0] == "error":
                    finish("Ошибка")
                    for line in str(m[1]).splitlines():
                        log_line("✖ " + line, "err")
                    err(m[1], to_log=False)
        except queue.Empty:
            pass
        root.after(100, poll)

    def collect_settings():
        _apply_rate_entry()
        engine = engine_var.get()
        if engine == "ElevenLabs": settings.update(eleven_voice=voice_var.get().strip())
        elif engine == "Kokoro (локально)": settings.update(kokoro_voice=voice_var.get().strip())
        else: settings.update(voice=voice_var.get().strip())
        try:
            _kk_mix_pct = int(round(float(kk_mix_pct_var.get())))
        except (TypeError, ValueError, tk.TclError):
            _kk_mix_pct = 50
        settings.update(kokoro_mix_on=bool(kk_mix_var.get()),
                        kokoro_mix_voice=kk_mix_voice_var.get().strip(),
                        kokoro_mix_pct=max(5, min(95, _kk_mix_pct)))
        settings.update(theme=state["theme"], engine=engine, out=out_var.get(),
                        open_after=bool(open_var.get()), overwrite=bool(over_var.get()),
                        add_player=bool(player_var.get()),
                        eleven_emotions=bool(emotions_var.get()),
                        eleven_model=model_id_from_label(model_var.get()),
                        eleven_models_cache=dict(eleven_models),
                        fav_voices=sorted(fav_voices),
                        eleven_voices_cache=dict(eleven_map),
                        eleven_previews=dict(eleven_previews),
                        hidden_input_files=sorted(hidden_input))
        try:
            settings.update(rate=int(rate_var.get()), repeats=int(rep_var.get()),
                            pause=int(pause_var.get()))
        except (tk.TclError, ValueError): pass
        # Список уроков, фильтр и геометрия окна: после перезапуска всё
        # остаётся на месте, уже сделанное не нужно добавлять и искать заново
        try:
            settings.update(win_geometry=root.winfo_geometry(),
                            win_zoomed=(root.state() == "zoomed"))
        except tk.TclError:
            pass
        settings.update(input_files=[str(x) for x in files],
                        filter_mode=filter_var.get(),
                        search_query=search_var.get(),
                        uploaded_map=dict(uploaded))

    def read_cfg():
        _apply_rate_entry()
        engine_name = engine_var.get()
        engine = ENGINES.get(engine_name, "edge")
        kk_mix = None
        if engine == "kokoro" and bool(kk_mix_var.get()):
            try:
                pct = int(round(float(kk_mix_pct_var.get())))
            except (TypeError, ValueError, tk.TclError):
                pct = 50
            pct = max(5, min(95, pct))
            v1 = kokoro_tts.voice_id(voice_var.get())
            v2 = kokoro_tts.voice_id(kk_mix_voice_var.get())
            if v2 != v1:
                kk_mix = (v2, pct)
        try:
            cfg = SimpleNamespace(
                engine=engine, voice=voice_var.get().strip() or VOICES[0],
                kokoro_voice=(kokoro_tts.voice_id(voice_var.get())
                              if engine == "kokoro" else None),
                kokoro_mix=kk_mix,
                eleven_voice=voice_var.get().strip() if engine == "eleven" else None,
                eleven_voice_id=eleven_map.get(voice_var.get().strip()) if engine == "eleven" else None,
                eleven_key=eleven_key, rate=int(rate_var.get()),
                emotions=bool(emotions_var.get()) and engine == "eleven",
                eleven_model=model_id_from_label(model_var.get()),
                eleven_speed_ok=_speed_supported(),
                repeats=max(1, int(rep_var.get())), pause=max(0.0, float(pause_var.get())),
                dry=False,
            )
        except (tk.TclError, ValueError):
            warn("Проверьте числа в настройках.")
            return None
        if cfg.engine == "eleven":
            if not cfg.eleven_voice_id:
                warn("Выберите голос ElevenLabs.")
                return None
            if not cfg.eleven_key:
                warn("Для ElevenLabs нужен API-ключ.")
                return None
        if cfg.engine == "kokoro" and not kokoro_tts.installed():
            warn("Kokoro не установлен. Нажмите «Установить…» в настройках рядом с движком "
                 "«Kokoro (локально)» (интернет нужен один раз, около 380 МБ).")
            return None
        return cfg

    def make_jobs(cfg, indices, outdir):
        jobs, total = [], 0
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            name = Path(f).name
            target = outdir / (Path(f).stem + ".mp3")
            try:
                fresh = target.exists() and target.stat().st_mtime >= Path(f).stat().st_mtime
            except OSError:
                fresh = False
            if fresh and not over_var.get():
                log_line(f"Пропускаю (уже готово): {target.name}")
                continue
            try:
                chunks, extras, tts_hints = prepare_job(f)
            except Exception as e:
                log_err(f"✖ Не удалось прочитать {name}: {e}")
                continue
            empty = [str(k).zfill(2) for k, c in enumerate(chunks, 1) if not str(c).strip()]
            if empty:
                log_line(f"⚠ {name}: пустой текст в сегментах {', '.join(empty)} — файл пропущен")
                continue
            log_line(f"≡ {name}: {tp.describe(chunks)}")
            total += len(chunks) + 1
            jobs.append((f, str(target), chunks, extras, tts_hints))
        return jobs, total

    def start(indices=None):
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        if indices is None:
            indices = list(range(len(files)))
        else:
            indices = sorted(set(indices))
            if not indices:
                warn("Выберите файл в списке.")
                return
        cfg = read_cfg()
        if cfg is None: return
        out_dir = ensure_out_dir()
        if out_dir is None:
            return
        collect_settings()
        save_settings(settings)
        if not find_ffmpeg():
            err("Не найден ffmpeg.")
            return
        jobs, total = make_jobs(cfg, indices, out_dir)
        if not jobs:
            status_var.set("Нечего делать: все файлы уже готовы или не читаются")
            return
        cancel.clear()
        busy["mode"] = "gen"
        bar["value"], bar["maximum"] = 0, total
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Начинаю…")
        threading.Thread(target=work, args=(jobs, cfg, total), daemon=True).start()

    def preview_like_phone():
        """Предпросмотр урока так, как его увидит телефон: чистый звук + плеер.

        Сборка идёт в фоне (на длинном уроке это десятки секунд), затем
        открывается браузер с локального сервера. Через file:// браузер
        блокирует fetch() и плеер не смог бы прочитать lessons.json.
        """
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        sel = [int(i) for i in tree.selection()]
        if not sel:
            warn("Выберите урок в списке.")
            return
        i = sel[0]
        if not 0 <= i < len(files):
            return
        f = files[i]
        mp3 = mp3_for(f)
        tl = sp.load_timeline(str(mp3))
        if not mp3.exists() or tl is None:
            warn("Сначала создайте аудио для этого файла.")
            return
        busy["mode"] = "preview"
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        cancel_btn.configure(state="disabled")
        status_var.set("Собираю предпросмотр…")
        log_line(f"👁 Предпросмотр: {Path(mp3).stem}")

        def worker():
            try:
                base = Path(tempfile.mkdtemp(prefix="ss_preview_"))
                _PREVIEW_DIRS.append(base)
                atomic_write_text(base / "player.html", build_player_html("Lessons"))
                write_player_files(base)
                build_lesson_file(mp3, tl, base / f"{Path(mp3).stem}.lesson")
                # lessons.json — чтобы плеер сразу открыл урок, без «Добавить»
                preview_entry = {
                    "key": Path(mp3).stem, "title": Path(mp3).stem,
                    "file": f"{Path(mp3).stem}.lesson", "stamp": "preview"}
                preview_summary = lesson_summary_text(tl.get("summary"))
                if preview_summary:
                    preview_entry["summary"] = preview_summary
                manifest = {"version": 1, "lessons": [preview_entry]}
                atomic_write_text(base / "lessons.json",
                                  json.dumps(manifest, ensure_ascii=False))
                port = start_preview_server(base)
                q.put(("preview_done", f"http://127.0.0.1:{port}/player.html"))
            except Exception as e:
                q.put(("preview_error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def export_for_vlc():
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        sel = [int(i) for i in tree.selection()]
        indices = sel or list(range(len(files)))
        ready = []
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            mp3 = mp3_for(f)
            tl = sp.load_timeline(str(mp3))
            if not mp3.exists():
                log_err(f"✖ {Path(f).name}: экспорт не выполнен — аудио не создано")
                continue
            if tl is None:
                log_err(f"✖ {Path(f).name}: экспорт не выполнен — нет таймингов")
                continue
            ready.append((Path(f).name, mp3, tl))
        if not ready:
            status_var.set("Нечего экспортировать для VLC")
            return
        initial = settings.get("vlc_out") or out_var.get()
        picked = pick_folder("Куда сохранить уроки для телефона", initial,
                             [settings.get("vlc_out"), out_var.get()])
        if not picked:
            return
        base = Path(picked)
        settings["vlc_out"] = str(base)
        save_settings(settings)
        cancel.clear()
        busy["mode"] = "vlc"
        bar["value"], bar["maximum"] = 0, len(ready)
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Экспорт для VLC…")

        def worker():
            done = 0
            for k, (name, mp3, tl) in enumerate(ready, 1):
                if cancel.is_set():
                    break
                try:
                    folder = base / Path(mp3).stem
                    q.put(("log", f"⤓ {name}: папка {folder.name}…"))
                    srts, mp4 = export_vlc(mp3, tl, folder)
                    names = ", ".join(p.name for p in srts)
                    q.put(("log", f"✔ {mp4.name} (дорожек: {len(srts)}) + srt/: {names}"))
                    if player_var.get():
                        lesson = folder / f"{Path(mp3).stem}.lesson"
                        build_lesson_file(mp3, tl, lesson)
                        q.put(("log", f"✔ {lesson.name} — урок для плеера"))
                    done += 1
                except Exception as e:
                    q.put(("log_err", f"✖ {name}: экспорт не выполнен — {e}"))
                q.put(("progress", k, len(ready),
                       f"Экспорт: {name} ({k} из {len(ready)})"))
            q.put(("vlc_done", done, len(ready), str(base), cancel.is_set()))

        threading.Thread(target=worker, daemon=True).start()

    def export_lesson_files():
        """Экспорт .lesson на компьютер.

        В выбранной папке создаётся папка с названием урока: внутри сам
        <название>.lesson (как для GitHub) и его содержимое в распакованном
        виде — lesson.json, audio.mp3, background.ogg, preview.ogg.
        Practice (вопросы и эталоны ответов) лежит на GitHub отдельно —
        скачиваем его в подпапку quiz/, чтобы папка повторяла GitHub.
        Так урок можно открыть вручную в плеере или залить на GitHub.
        """
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        sel = [int(i) for i in tree.selection()]
        indices = sel or list(range(len(files)))
        ready = []
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            mp3 = mp3_for(f)
            tl = sp.load_timeline(str(mp3))
            if not mp3.exists():
                log_err(f"✖ {Path(f).name}: экспорт не выполнен — аудио не создано")
                continue
            if tl is None:
                log_err(f"✖ {Path(f).name}: экспорт не выполнен — нет таймингов, "
                        f"соберите аудио заново")
                continue
            ready.append((Path(f).name, mp3, tl))
        if not ready:
            status_var.set("Нечего экспортировать")
            warn("Нет готовых уроков: сначала соберите аудио.\n"
                 "Подробности — в журнале внизу окна.")
            return
        initial = (settings.get("lesson_out") or settings.get("player_out")
                   or out_var.get())
        picked = pick_folder("Куда экспортировать .lesson", initial,
                             [settings.get("lesson_out"), settings.get("player_out"),
                              out_var.get()])
        if not picked:
            return
        base = Path(picked)
        settings["lesson_out"] = str(base)
        save_settings(settings)
        # Practice (вопросы и эталоны ответов) лежит на GitHub, а не в .lesson:
        # скачиваем его в подпапку quiz/, чтобы папка урока повторяла GitHub
        token = load_github_key()
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        gh_folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")
        cancel.clear()
        busy["mode"] = "lesson_export"
        total_steps = len(ready) * 3
        bar["value"], bar["maximum"] = 0, total_steps
        lesson_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        primary_btn.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Экспорт .lesson на компьютер…")

        def fetch_quiz(key, folder):
            """Скачивает вопросы и озвучку Practice в <папка урока>/quiz/.

            Возвращает (сколько файлов, сообщение об ошибке или "").
            """
            if not token:
                return 0, "нет токена GitHub — Practice не скачан"
            slug = quiz_slug(key)
            quiz_path = f"{gh_folder}/quiz/{slug}.json" if gh_folder else f"quiz/{slug}.json"
            try:
                quiz = github_get_json(token, repo, branch, quiz_path)
            except Exception as e:
                return 0, f"Practice не скачан — {e}"
            if not isinstance(quiz, dict):
                return 0, ""
            qdir = folder / "quiz"
            qdir.mkdir(parents=True, exist_ok=True)
            atomic_write_text(qdir / f"{slug}.json",
                              json.dumps(quiz, ensure_ascii=False, indent=1))
            count = 1
            for name in quiz_file_names(quiz):
                path = (f"{gh_folder}/quiz/{slug}/{name}" if gh_folder
                        else f"quiz/{slug}/{name}")
                try:
                    blob = github_get_file(token, repo, branch, path)
                except Exception as e:
                    return count, f"Practice: {name} не скачан — {e}"
                if blob is None:
                    return count, f"Practice: {name} нет на GitHub"
                (qdir / name).write_bytes(blob)
                count += 1
            return count, ""

        def worker():
            done = 0
            failures = []
            for k, (name, mp3, tl) in enumerate(ready, 1):
                if cancel.is_set():
                    break
                # Имя папки — как у файла урока в GitHub, но без запрещённых
                # в Windows символов
                title = re.sub(r'[<>:"/\\|?*]+', "_", Path(mp3).stem).strip(" .")
                title = title or "lesson"
                folder = base / title
                step = (k - 1) * 3
                try:
                    q.put(("progress", step, total_steps,
                           f"Этап 1 из 3: .lesson · файл {k} из {len(ready)} — {name}"))
                    folder.mkdir(parents=True, exist_ok=True)
                    target = folder / f"{title}.lesson"
                    build_lesson_file(mp3, tl, target)
                    # Рядом — то же содержимое в распакованном виде
                    q.put(("progress", step + 1, total_steps,
                           f"Этап 2 из 3: файлы урока · {k} из {len(ready)} — {name}"))
                    with zipfile.ZipFile(target) as z:
                        z.extractall(folder)
                    size = target.stat().st_size / 1024 / 1024
                    q.put(("log", f"✔ {title}: {size:.1f} МБ, .lesson + файлы"))
                    # Practice: вопросы, эталоны ответов и их озвучка
                    q.put(("progress", step + 2, total_steps,
                           f"Этап 3 из 3: Practice · {k} из {len(ready)} — {name}"))
                    files, problem = fetch_quiz(Path(mp3).stem, folder)
                    if problem:
                        failures.append(f"{name}: {problem}")
                        q.put(("log_err", f"✖ {name}: {problem}"))
                    elif files:
                        q.put(("log", f"✔ {title}: Practice — {files} файл(ов) в quiz/"))
                    else:
                        q.put(("log", f"· {title}: вопросов Practice нет"))
                    done += 1
                except Exception as e:
                    failures.append(f"{name}: {e}")
                    q.put(("log_err", f"✖ {name}: экспорт не выполнен — {e}"))
                q.put(("progress", k * 3, total_steps,
                       f"Готово: {name} ({k} из {len(ready)})"))
            q.put(("lesson_export_done", done, len(ready), str(base),
                   cancel.is_set(), failures))

        threading.Thread(target=worker, daemon=True).start()

    def export_player():
        """Экспорт уроков для плеера: <название>.lesson (фразы + звук в одном файле).

        Плеер player.html собирается один раз и лежит рядом; уроки добавляются в него
        кнопкой «Добавить» на телефоне.
        """
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        sel = [int(i) for i in tree.selection()]
        indices = sel or list(range(len(files)))
        ready = []
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            mp3 = mp3_for(f)
            tl = sp.load_timeline(str(mp3))
            if not mp3.exists():
                log_err(f"✖ {Path(f).name}: экспорт не выполнен — аудио не создано")
                continue
            if tl is None:
                log_err(f"✖ {Path(f).name}: экспорт не выполнен — нет таймингов")
                continue
            ready.append((Path(f).name, mp3, tl))
        if not ready:
            status_var.set("Нечего экспортировать в плеер")
            return
        initial = settings.get("player_out") or settings.get("vlc_out") or out_var.get()
        picked = pick_folder("Куда сохранить уроки для плеера", initial,
                             [settings.get("player_out"), settings.get("vlc_out"), out_var.get()])
        if not picked:
            return
        base = Path(picked)
        settings["player_out"] = str(base)
        save_settings(settings)
        cancel.clear()
        busy["mode"] = "player"
        # Этапы: плеер и офлайн-файлы, затем уроки
        bar["value"], bar["maximum"] = 0, len(ready) + 1
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Сборка уроков для плеера…")

        def worker():
            done = 0
            try:
                q.put(("progress", 0, len(ready) + 1,
                       "Этап 1 из 2: плеер и офлайн-файлы"))
                player = base / "player.html"
                # Всегда перезаписываем: иначе в папке остаётся старая версия плеера
                atomic_write_text(player, build_player_html("Lessons"))
                q.put(("log", f"✔ {player.name} — плеер (открывается на телефоне)"))
                write_player_files(base)
                q.put(("log", "✔ sw.js, manifest.webmanifest — офлайн-запуск"))
            except Exception as e:
                q.put(("log_err", f"✖ player.html: не собран — {e}"))
            q.put(("progress", 1, len(ready) + 1,
                   "Этап 1 из 2: плеер и офлайн-файлы готовы"))
            for k, (name, mp3, tl) in enumerate(ready, 1):
                if cancel.is_set():
                    break
                try:
                    target = base / f"{Path(mp3).stem}.lesson"
                    q.put(("log", f"⤓ {name}: собираю урок…"))
                    build_lesson_file(mp3, tl, target)
                    size = target.stat().st_size / 1024 / 1024
                    q.put(("log", f"✔ {target.name} ({size:.1f} МБ)"))
                    done += 1
                except Exception as e:
                    q.put(("log_err", f"✖ {name}: урок не собран — {e}"))
                q.put(("progress", k + 1, len(ready) + 1,
                       f"Этап 2 из 2: урок {k} из {len(ready)} — {name}"))
            q.put(("player_done", done, len(ready), str(base), cancel.is_set()))

        threading.Thread(target=worker, daemon=True).start()

    def update_player_click():
        """Обновляет плеер на GitHub, не трогая уроки.

        Сравнивает player.html, sw.js и manifest.webmanifest в репозитории
        с тем, что встроено в приложение, и заливает только отличающиеся файлы.
        """
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        token = load_github_key()
        if not token:
            github_settings_dialog()
            warn("Вставьте токен GitHub и нажмите «Сохранить», затем повторите.")
            return
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")
        busy["mode"] = "player_update"
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        status_var.set("Проверяю плеер на GitHub…")

        def worker():
            try:
                changed, text = update_player_on_github(token, repo, branch, folder)
                q.put(("player_update_done", changed, text))
            except Exception as e:
                q.put(("player_update_error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def auto_update_player():
        """Тихо обновляет плеер на GitHub при запуске приложения.

        Работает в фоне и ничего не блокирует. Если токена нет или нет связи —
        просто пишет строку в журнал. Уроки не трогаются.
        """
        token = load_github_key()
        if not token:
            return
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")

        def worker():
            try:
                changed, text = update_player_on_github(token, repo, branch, folder)
                q.put(("player_auto_done", changed, text))
            except Exception as e:
                q.put(("player_auto_error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def refresh_uploaded_async():
        """Подтягивает даты выгрузки из lessons.json, чтобы этапы были честными."""
        token = load_github_key()
        if not token:
            return
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")

        def worker():
            try:
                manifest = github_get_json(token, repo, branch, f"{folder}/lessons.json") or {}
            except Exception:
                return
            entries = manifest.get("lessons") if isinstance(manifest, dict) else None
            out = {}
            if isinstance(entries, list):
                for e in entries:
                    if not isinstance(e, dict) or not e.get("key") or not e.get("uploaded"):
                        continue
                    try:
                        out[str(e["key"])] = float(e["uploaded"])
                    except (TypeError, ValueError):
                        continue
            if out:
                q.put(("uploaded_map", out))

        threading.Thread(target=worker, daemon=True).start()

    def export_lesson_v2():
        """Собирает уроки формата 2 и сразу выгружает их в GitHub для синхронизации.

        В звуке нет ни повторов, ни пауз — их добавляет плеер из своих настроек.
        Поэтому пауза не попадает в список фраз и не повторяется как фраза.
        """
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        sel = [int(i) for i in tree.selection()]
        indices = sel or list(range(len(files)))
        ready = []
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            mp3 = mp3_for(f)
            tl = sp.load_timeline(str(mp3))
            if not mp3.exists():
                log_err(f"✖ {Path(f).name}: урок не собран — аудио не создано")
                continue
            if tl is None:
                log_err(f"✖ {Path(f).name}: урок не собран — нет таймингов")
                continue
            ready.append((Path(f).name, mp3, tl))
        if not ready:
            status_var.set("Нечего собирать в формат 2")
            return
        token = load_github_key()
        if not token:
            github_settings_dialog()
            warn("Вставьте токен GitHub и нажмите «Сохранить», затем повторите выгрузку.")
            return
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")
        cancel.clear()
        busy["mode"] = "lesson"
        bar["value"], bar["maximum"] = 0, len(ready) + 2
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Сборка и выгрузка уроков формата 2…")

        def worker():
            done = 0
            skipped = 0
            try:
                q.put(("log", f"☁ {repo} / {folder} ({branch}) — формат 2"))
                # 1. Плеер и манифест: заливаем только то, что изменилось,
                # иначе каждый экспорт создаёт лишние коммиты.
                q.put(("progress", 0, len(ready) + 2,
                       "Этап 1 из 3: плеер и служебные файлы"))
                player_files = (
                    ("player.html", build_player_html("Lessons").encode("utf-8"),
                     "Плеер: обновление"),
                    ("sw.js", PLAYER_SW.encode("utf-8"), "Плеер: офлайн-режим"),
                    ("manifest.webmanifest",
                     json.dumps(PLAYER_MANIFEST, ensure_ascii=False, indent=1).encode("utf-8"),
                     "Плеер: установка на телефон"),
                )
                for fname, content, message in player_files:
                    old_bytes = github_get_file(token, repo, branch, f"{folder}/{fname}")
                    if old_bytes == content:
                        q.put(("log", f"· {fname}: без изменений"))
                        continue
                    github_put_file(token, repo, branch, f"{folder}/{fname}", content, message)
                    q.put(("log", f"✔ {fname}"))
                manifest = {"version": 1, "lessons": []}
                try:
                    code, info = github_api(
                        token, "GET",
                        f"https://api.github.com/repos/{repo}/contents/"
                        f"{urllib.parse.quote(folder + '/lessons.json')}?ref={urllib.parse.quote(branch)}")
                    if code == 200 and isinstance(info, dict) and info.get("content"):
                        old = json.loads(base64.b64decode(info["content"]).decode("utf-8"))
                        if isinstance(old.get("lessons"), list):
                            manifest["lessons"] = old["lessons"]
                except GitHubError as e:
                    if not str(e).startswith("404"):
                        raise
                by_key = {x.get("key"): x for x in manifest["lessons"] if isinstance(x, dict)}
                tl_summary_keys = set()   # у этих уроков summary свой, из .ss/таймингов
                # Время выгрузки для колонки «Выгружен»: берём из манифеста
                for k, e in by_key.items():
                    if isinstance(e, dict) and e.get("uploaded"):
                        uploaded[k] = float(e["uploaded"])
                manifest["repo"] = repo
                manifest["branch"] = branch
                manifest["dir"] = folder
                # Общие пометки: телефон пишет их в marks.json. Читаем один раз
                # и переносим в lesson.json при пересборке, чтобы не потерять.
                marks_side = {}
                try:
                    side = github_get_json(token, repo, branch, f"{folder}/marks.json")
                    if isinstance(side, dict) and isinstance(side.get("lessons"), dict):
                        marks_side = side["lessons"]
                except GitHubError:
                    marks_side = {}
                # 2. Сами уроки — в формате 2.
                for k, (name, mp3, tl) in enumerate(ready, 1):
                    if cancel.is_set():
                        break
                    try:
                        q.put(("log", f"⤓ {name}: собираю урок формата 2…"))
                        key = Path(mp3).stem
                        fname = re.sub(r"[^\w\-. ]+", "_", key).strip() or "lesson"
                        fname = f"{fname}.lesson"
                        # Пометки «избранное» и закладки фраз ставит плеер на
                        # телефоне — сохраняем их при пересборке урока
                        fav = None
                        marks = None
                        old = by_key.get(key) or {}
                        if old.get("file") == fname:
                            prev = github_get_json(token, repo, branch, f"{folder}/{fname}")
                            if isinstance(prev, dict):
                                if isinstance(prev.get("favorite"), bool):
                                    fav = prev["favorite"]
                                if isinstance(prev.get("marks"), list):
                                    marks = prev["marks"]
                        # Закладки, поставленные на телефоне, могли ещё не уйти
                        # в файл — берём их из манифеста, чтобы не потерять
                        if marks is None and isinstance(old.get("marks"), list):
                            marks = old["marks"]
                        # marks.json — самый свежий источник (его пишет телефон)
                        side = marks_side.get(key) if isinstance(marks_side.get(key), dict) else {}
                        if isinstance(side.get("favorite"), bool):
                            fav = side["favorite"]
                        if isinstance(side.get("marks"), list):
                            try:
                                fits = (side.get("n") is None
                                        or int(side.get("n")) == len(tl.get("texts") or []))
                            except (TypeError, ValueError):
                                fits = False
                            if fits:
                                marks = side["marks"]
                        blob = build_lesson_bytes(mp3, tl, fav, marks)
                        stamp = hashlib.sha1(blob).hexdigest()[:16]
                        # Урок не изменился — не тратим трафик и не плодим коммиты
                        if old.get("file") == fname and old.get("stamp") == stamp:
                            skipped += 1
                            q.put(("log", f"· {fname}: без изменений"))
                            q.put(("progress", k + 1, len(ready) + 2,
                                   f"Этап 2 из 3: урок {k} из {len(ready)} — {name}"))
                            continue
                        github_put_file(token, repo, branch, f"{folder}/{fname}", blob,
                                        f"Урок v2: {key}")
                        entry = {"key": key, "title": key, "file": fname,
                                 "stamp": stamp, "uploaded": time.time()}
                        # Краткое описание: из .ss/таймингов, иначе сохраняем прежнее
                        own_summary = lesson_summary_text(tl.get("summary"))
                        if own_summary:
                            tl_summary_keys.add(key)
                        summary = own_summary or lesson_summary_text(old.get("summary"))
                        if summary:
                            entry["summary"] = summary
                        # Флаги Practice не теряем при пересборке урока
                        if isinstance(old.get("quiz"), bool):
                            entry["quiz"] = old["quiz"]
                        if old.get("quiz_stamp"):
                            entry["quiz_stamp"] = old["quiz_stamp"]
                        uploaded[key] = entry["uploaded"]
                        if fav is not None:
                            entry["favorite"] = fav
                        if marks is not None:
                            entry["marks"] = [bool(x) for x in marks]
                        by_key[key] = entry
                        q.put(("log", f"✔ {fname} ({len(blob) / 1024 / 1024:.1f} МБ, формат 2)"))
                        done += 1
                    except Exception as e:
                        q.put(("log_err", f"✖ {name}: урок не собран — {e}"))
                    q.put(("progress", k + 1, len(ready) + 2,
                           f"Этап 2 из 3: урок {k} из {len(ready)} — {name}"))
                # 3. Уроки, удалённые с телефона (череп в корзине плеера).
                for key, entry in list(by_key.items()):
                    if not isinstance(entry, dict) or not entry.get("deleted"):
                        continue
                    fname = entry.get("file")
                    try:
                        if fname:
                            github_delete_file(token, repo, branch, f"{folder}/{fname}",
                                               f"Удалён урок: {key}")
                        by_key.pop(key, None)
                        q.put(("log", f"🗑 {key}: удалён из GitHub"))
                    except Exception as e:
                        q.put(("log_err", f"✖ {key}: не удалось удалить урок — {e}"))
                # 4. Манифест — последним, чтобы плеер не увидел урок без файла.
                q.put(("progress", len(ready) + 1, len(ready) + 2,
                       "Этап 3 из 3: список уроков"))
                manifest["lessons"] = sorted(by_key.values(), key=lambda x: str(x.get("title") or ""))
                # Пока шла выгрузка, телефон мог обновить summary — подхватываем
                manifest = merge_manifest_fresh(token, repo, branch, f"{folder}/lessons.json",
                                                manifest, tl_summary_keys)
                github_put_file(token, repo, branch, f"{folder}/lessons.json",
                                json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"),
                                "Уроки: список обновлён")
                q.put(("log", "✔ lessons.json"))
                q.put(("progress", len(ready) + 2, len(ready) + 2, "Готово"))
                q.put(("lesson_done", done, len(ready), repo, folder, cancel.is_set(), skipped))
            except Exception as e:
                q.put(("lesson_error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def github_settings_dialog():
        """Токен и репозиторий для выгрузки уроков в плеер на телефоне."""
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Выгрузка в плеер")
        dlg.configure(bg=p["app"])
        dlg.resizable(False, False)
        dlg.transient(root)
        tk.Label(dlg, text="Уроки выгружаются в репозиторий GitHub, откуда их забирает плеер на телефоне.",
                 bg=p["app"], fg=p["text"], font=F_UI, anchor="w", justify="left",
                 wraplength=520).pack(fill="x", padx=18, pady=(16, 10))
        form = tk.Frame(dlg, bg=p["app"])
        form.pack(fill="x", padx=18)
        form.columnconfigure(1, weight=1)
        token_var = tk.StringVar(value=load_github_key())
        repo_var = tk.StringVar(value=settings.get("github_repo") or GITHUB_DEFAULT_REPO)
        branch_var = tk.StringVar(value=settings.get("github_branch") or GITHUB_DEFAULT_BRANCH)
        dir_var = tk.StringVar(value=settings.get("github_dir") or GITHUB_DEFAULT_DIR)
        rows = (("Токен", token_var, True), ("Репозиторий", repo_var, False),
                ("Ветка", branch_var, False), ("Папка", dir_var, False))
        for r, (name, var, secret) in enumerate(rows):
            tk.Label(form, text=name, bg=p["app"], fg=p["muted"], font=F_UI, anchor="w").grid(
                row=r, column=0, sticky="w", pady=4)
            ent = ttk.Entry(form, textvariable=var, show="•" if secret else "")
            ent.grid(row=r, column=1, sticky="ew", padx=(10, 0), pady=4)
        tk.Label(dlg, text="Токен: github.com/settings/tokens → Fine-grained token, доступ только к этому\n"
                           "репозиторию и разрешение Contents: Read and write. Классический токен с галочкой repo\n"
                           "даёт доступ ко всем репозиториям — так лучше не делать.\n"
                           "Он хранится в защищённом хранилище Windows (Credential Manager), а не в папке проекта.",
                 bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w", justify="left").pack(
            fill="x", padx=18, pady=(10, 0))
        status = tk.StringVar(value=f"Версия плеера в приложении: {player_build()}")
        tk.Label(dlg, textvariable=status, bg=p["app"], fg=p["muted"], font=F_SMALL,
                 anchor="w", justify="left", wraplength=520).pack(fill="x", padx=18, pady=(8, 0))

        def collect():
            settings["github_repo"] = repo_var.get().strip() or GITHUB_DEFAULT_REPO
            settings["github_branch"] = branch_var.get().strip() or GITHUB_DEFAULT_BRANCH
            settings["github_dir"] = (dir_var.get().strip() or GITHUB_DEFAULT_DIR).strip("/")
            save_settings(settings)
            save_github_key(token_var.get().strip())
            rebuild_local_vault(settings)   # если мастер-пароль уже задан
            try:
                gh_btn.configure(text=("GitHub: настроен" if load_github_key()
                                       else "GitHub: не настроен"))
            except tk.TclError:
                pass

        def check():
            collect()
            status.set("Проверяю…")

            def run():
                try:
                    login = github_check(load_github_key(), settings["github_repo"])
                    q.put(("gh_check", True, f"Готово: доступ к {settings['github_repo']} есть (пользователь {login})."))
                except Exception as e:
                    q.put(("gh_check", False, f"Не получилось: {e}"))

            threading.Thread(target=run, daemon=True).start()

        def on_check(ok, text):
            try:
                if dlg.winfo_exists():
                    status.set(text)
            except tk.TclError:
                pass

        dlg._gh_check = on_check

        def update_player():
            collect()
            token = load_github_key()
            if not token:
                status.set("Сначала вставьте токен GitHub.")
                return
            status.set("Проверяю плеер в репозитории…")
            update_btn.configure(state="disabled")

            def run():
                try:
                    changed, text = update_player_on_github(
                        token, settings["github_repo"], settings["github_branch"],
                        settings["github_dir"])
                    q.put(("gh_check", True, text))
                except Exception as e:
                    q.put(("gh_check", False, f"Не получилось: {e}"))
                finally:
                    q.put(("gh_player_done",))

            threading.Thread(target=run, daemon=True).start()

        def on_player_done():
            try:
                if dlg.winfo_exists():
                    update_btn.configure(state="normal")
            except tk.TclError:
                pass

        dlg._gh_player_done = on_player_done

        row_btns = tk.Frame(dlg, bg=p["app"])
        row_btns.pack(fill="x", padx=18, pady=(12, 16))
        ttk.Button(row_btns, text="Закрыть", command=dlg.destroy).pack(side="right")
        ttk.Button(row_btns, text="Проверить", command=check).pack(side="right", padx=8)
        update_btn = ttk.Button(row_btns, text="Обновить плеер", command=update_player)
        update_btn.pack(side="right", padx=8)
        ttk.Button(row_btns, text="Сохранить", style="Accent.TButton",
                   command=lambda: (collect(), dlg.destroy())).pack(side="right")
        dlg.update_idletasks()
        try:
            x = root.winfo_rootx() + (root.winfo_width() - dlg.winfo_reqwidth()) // 2
            y = root.winfo_rooty() + (root.winfo_height() - dlg.winfo_reqheight()) // 3
            dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

    def practice_settings_dialog():
        """Ключ DeepSeek и промты оценки. Промты уходят в docs/prompts.json."""
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Practice: ключ и промты")
        dlg.configure(bg=p["app"])
        dlg.transient(root)
        tk.Label(dlg, text="Ключ DeepSeek нужен только на компьютере — для генерации вопросов.\n"
                           "Все ключи для плеера (GitHub, DeepSeek, Groq) удобнее задать в одном месте —\n"
                           "кнопка «Токены» вверху окна; тогда на телефоне спросят только мастер-пароль.",
                 bg=p["app"], fg=p["text"], font=F_UI, anchor="w", justify="left",
                 wraplength=680).pack(fill="x", padx=18, pady=(16, 8))
        key_row = tk.Frame(dlg, bg=p["app"])
        key_row.pack(fill="x", padx=18)
        key_row.columnconfigure(1, weight=1)
        key_var = tk.StringVar(value=load_deepseek_key())
        tk.Label(key_row, text="Ключ DeepSeek", bg=p["app"], fg=p["muted"],
                 font=F_UI, anchor="w").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(key_row, textvariable=key_var, show="•").grid(
            row=0, column=1, sticky="ew", padx=(10, 0), pady=4)

        saved = settings.get("practice_prompts") or {}
        soft0 = saved.get("soft") or DEFAULT_EVAL_PROMPTS["soft"]
        strict0 = saved.get("strict") or DEFAULT_EVAL_PROMPTS["strict"]

        def prompt_box(title, value, row):
            tk.Label(dlg, text=title, bg=p["app"], fg=p["muted"], font=F_UI,
                     anchor="w").pack(fill="x", padx=18, pady=(10, 0))
            wrap = tk.Frame(dlg, bg=p["app"])
            wrap.pack(fill="both", expand=True, padx=18)
            txt = tk.Text(wrap, height=7, width=78, wrap="word", bd=0, relief="flat",
                          font=("Segoe UI", 9), padx=8, pady=6,
                          bg=p["logbg"], fg=p["text"], insertbackground=p["text"],
                          highlightthickness=1, highlightbackground=p["border"],
                          selectbackground=p["sel"])
            sb = ttk.Scrollbar(wrap, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            txt.pack(side="left", fill="both", expand=True)
            txt.insert("1.0", value)
            return txt

        soft_text = prompt_box("Промт мягкой оценки (по умолчанию)", soft0, 1)
        strict_text = prompt_box("Промт строгой оценки", strict0, 2)
        tk.Label(dlg, text="Плеер сам добавляет к промту жёсткую схему JSON-ответа, "
                           "поэтому менять только текст оценки безопасно.",
                 bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w", justify="left",
                 wraplength=680).pack(fill="x", padx=18, pady=(8, 0))
        status = tk.StringVar(value="Промты сохраняются на этом компьютере и выгружаются в плеер.")
        tk.Label(dlg, textvariable=status, bg=p["app"], fg=p["muted"], font=F_SMALL,
                 anchor="w", justify="left", wraplength=680).pack(fill="x", padx=18, pady=(8, 0))

        def collect():
            settings["practice_prompts"] = {
                "soft": soft_text.get("1.0", "end").strip() or DEFAULT_EVAL_PROMPTS["soft"],
                "strict": strict_text.get("1.0", "end").strip() or DEFAULT_EVAL_PROMPTS["strict"],
            }
            save_settings(settings)
            save_deepseek_key(key_var.get().strip())
            rebuild_local_vault(settings)   # если мастер-пароль уже задан

        def restore():
            soft_text.delete("1.0", "end")
            soft_text.insert("1.0", DEFAULT_EVAL_PROMPTS["soft"])
            strict_text.delete("1.0", "end")
            strict_text.insert("1.0", DEFAULT_EVAL_PROMPTS["strict"])
            status.set("Вернул промты по умолчанию. Нажмите «Сохранить», чтобы применить.")

        def save():
            collect()
            token = load_github_key()
            if not token:
                status.set("Сохранено на этом компьютере. Чтобы телефон получил промты, "
                           "нужен токен GitHub (Экспорт → настройки выгрузки).")
                return
            status.set("Выгружаю промты…")

            def run():
                try:
                    upload_practice_prompts(
                        token, settings["github_repo"], settings["github_branch"],
                        settings["github_dir"], settings["practice_prompts"])
                    q.put(("gh_check", True, "Промты выгружены: телефон получит их при открытии Practice."))
                except Exception as e:
                    q.put(("gh_check", False, f"Не удалось выгрузить промты: {e}"))

            threading.Thread(target=run, daemon=True).start()

        def on_check(ok, text):
            try:
                if dlg.winfo_exists():
                    status.set(text)
            except tk.TclError:
                pass

        dlg._gh_check = on_check
        row_btns = tk.Frame(dlg, bg=p["app"])
        row_btns.pack(fill="x", padx=18, pady=(12, 16))
        ttk.Button(row_btns, text="Закрыть", command=dlg.destroy).pack(side="right")
        ttk.Button(row_btns, text="По умолчанию", command=restore).pack(side="right", padx=8)
        ttk.Button(row_btns, text="Сохранить", style="Accent.TButton",
                   command=save).pack(side="right", padx=8)
        dlg.update_idletasks()
        try:
            x = root.winfo_rootx() + (root.winfo_width() - dlg.winfo_reqwidth()) // 2
            y = root.winfo_rooty() + (root.winfo_height() - dlg.winfo_reqheight()) // 3
            dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

    def tokens_dialog():
        """Все токены в одном месте + мастер-пароль для зашифрованного vault.json."""
        import secrets as _secrets
        p = P()
        dlg = tk.Toplevel(root)
        dlg.title("Токены и ключи")
        dlg.configure(bg=p["app"])
        dlg.resizable(False, False)
        dlg.transient(root)
        tk.Label(dlg, text="Все ключи — в одном месте. Они хранятся на этом компьютере, а в GitHub\n"
                           "уезжает зашифрованный мастер-паролем vault.json. Плеер на телефоне при\n"
                           "первом запуске спросит только мастер-пароль — ключи подставятся сами.",
                 bg=p["app"], fg=p["text"], font=F_UI, anchor="w", justify="left",
                 wraplength=560).pack(fill="x", padx=18, pady=(16, 10))
        form = tk.Frame(dlg, bg=p["app"])
        form.pack(fill="x", padx=18)
        form.columnconfigure(1, weight=1)
        gh_var = tk.StringVar(value=load_github_key())
        repo_var = tk.StringVar(value=settings.get("github_repo") or GITHUB_DEFAULT_REPO)
        branch_var = tk.StringVar(value=settings.get("github_branch") or GITHUB_DEFAULT_BRANCH)
        dir_var = tk.StringVar(value=settings.get("github_dir") or GITHUB_DEFAULT_DIR)
        ds_var = tk.StringVar(value=load_deepseek_key())
        groq_var = tk.StringVar(value=load_groq_key())
        el_var = tk.StringVar(value=load_eleven_key())
        pass_var = tk.StringVar(value=load_vault_pass())
        def gen_pass():
            pass_var.set(_secrets.token_urlsafe(9))

        def toggle_secret(ent, btn):
            """Глазик: показать/скрыть содержимое поля."""
            hidden = bool(ent.cget("show"))
            ent.configure(show="" if hidden else "•")
            btn.configure(style="Eye.TButton" if hidden else "EyeOn.TButton")

        field_row = {"r": 0}
        check_btns = {}
        check_labels = {}

        def fail_color():
            return "#e05c5c" if state["theme"] == "dark" else "#c0392b"

        def add_field(text, var, secret=False, check=None, buttons=()):
            r = field_row["r"]
            tk.Label(form, text=text, bg=p["app"], fg=p["muted"], font=F_UI,
                     anchor="w").grid(row=r, column=0, sticky="w", pady=3)
            ent = ttk.Entry(form, textvariable=var, show="•" if secret else "")
            ent.grid(row=r, column=1, sticky="ew", padx=(10, 0), pady=3)
            col = 2
            if secret:
                eye = ttk.Button(form, text="👁", width=3, style="Eye.TButton")
                eye.grid(row=r, column=col, padx=(6, 0), pady=3)
                eye.configure(command=lambda e=ent, b=eye: toggle_secret(e, b))
                col += 1
            for btn_text, cmd in buttons:
                ttk.Button(form, text=btn_text, command=cmd).grid(
                    row=r, column=col, padx=(6, 0), pady=3)
                col += 1
            if check:
                btn = ttk.Button(form, text="Проверить",
                                 command=lambda n=check: run_check(n))
                btn.grid(row=r, column=col, padx=(6, 0), pady=3)
                check_btns[check] = btn
            r += 1
            if check:
                var_s = tk.StringVar(value="")
                lbl = tk.Label(form, textvariable=var_s, bg=p["app"], fg=p["muted"],
                               font=F_SMALL, anchor="w", justify="left", wraplength=460)
                lbl.grid(row=r, column=1, columnspan=5, sticky="w", padx=(10, 0))
                check_labels[check] = {"var": var_s, "lbl": lbl}
                r += 1
            field_row["r"] = r
            return ent

        check_fns = {
            "github": check_github_key,
            "deepseek": check_deepseek_key,
            "groq": check_groq_key,
            "eleven": check_eleven_key,
            "masterpass": verify_master_pass,
        }

        def check_args(name):
            # Значения полей читаем в главном потоке: StringVar из фонового потока
            # читать нельзя (Tkinter ругается «main thread is not in main loop»)
            if name == "github":
                return (gh_var.get().strip(),
                        repo_var.get().strip() or GITHUB_DEFAULT_REPO)
            if name == "deepseek":
                return (ds_var.get().strip(),)
            if name == "groq":
                return (groq_var.get().strip(),)
            if name == "eleven":
                return (el_var.get().strip(),)
            return (pass_var.get().strip(),)
        check_names = ("github", "deepseek", "groq", "eleven", "masterpass")
        check_titles = {"github": "GitHub", "deepseek": "DeepSeek", "groq": "Groq",
                        "eleven": "ElevenLabs", "masterpass": "Мастер-пароль"}
        check_busy = {n: False for n in check_names}

        def show_result(name, ok, text):
            info = check_labels.get(name)
            if not info:
                return
            try:
                if not dlg.winfo_exists():
                    return
                info["var"].set(("✓ " if ok else "✗ ") + text)
                info["lbl"].configure(fg=(p["text"] if ok else fail_color()))
            except tk.TclError:
                pass

        def run_check(name, after=None):
            if check_busy[name]:
                return
            check_busy[name] = True
            btn = check_btns.get(name)
            info = check_labels.get(name)
            if info:
                try:
                    info["var"].set("Проверяю…")
                    info["lbl"].configure(fg=p["muted"])
                except tk.TclError:
                    pass
            if btn:
                try:
                    btn.configure(state="disabled")
                except tk.TclError:
                    pass

            args = check_args(name)
            fn = check_fns[name]

            def worker():
                try:
                    ok, text = fn(*args)
                except Exception as e:
                    ok, text = False, str(e)

                def done():
                    check_busy[name] = False
                    try:
                        if btn and dlg.winfo_exists():
                            btn.configure(state="normal")
                    except tk.TclError:
                        pass
                    show_result(name, ok, text)
                    if after:
                        after(name, ok, text)

                q.put(("ui_call", done))

            threading.Thread(target=worker, daemon=True).start()

        all_state = {"busy": False}

        def check_all():
            if all_state["busy"]:
                return
            all_state["busy"] = True
            try:
                all_btn.configure(state="disabled")
            except tk.TclError:
                pass
            status.set("Проверяю все ключи…")
            results = {}

            def on_one(name, ok, text):
                results[name] = "OK" if ok else "ошибка"
                if len(results) < len(check_names):
                    return
                all_state["busy"] = False
                try:
                    if dlg.winfo_exists():
                        all_btn.configure(state="normal")
                except tk.TclError:
                    pass
                ok_n = sum(1 for n in check_names if results.get(n) == "OK")
                parts = " · ".join(
                    f"{check_titles[n]}: {results.get(n, '—')}" for n in check_names)
                status.set(f"Проверено {ok_n} из {len(check_names)} — {parts}")

            for n in check_names:
                run_check(n, after=on_one)

        add_field("GitHub-токен", gh_var, True, "github")
        add_field("Репозиторий", repo_var)
        add_field("Ветка", branch_var)
        add_field("Папка", dir_var)
        add_field("DeepSeek", ds_var, True, "deepseek")
        add_field("Groq", groq_var, True, "groq")
        add_field("ElevenLabs", el_var, True, "eleven")
        add_field("Мастер-пароль", pass_var, True, "masterpass",
                  buttons=(("Сгенерировать", gen_pass),))
        tk.Label(dlg, text="Мастер-пароль хранится в Windows Credential Manager; в плеере его нужно один раз\n"
                           "ввести на каждом устройстве. Если забыть пароль, vault.json не расшифровать —\n"
                           "придётся выпустить новый (или ввести ключи в плеере вручную).",
                 bg=p["app"], fg=p["muted"], font=F_SMALL, anchor="w", justify="left").pack(
            fill="x", padx=18, pady=(10, 0))
        status = tk.StringVar(value="")
        tk.Label(dlg, textvariable=status, bg=p["app"], fg=p["muted"], font=F_SMALL,
                 anchor="w", justify="left", wraplength=560).pack(fill="x", padx=18, pady=(8, 0))

        def collect():
            settings["github_repo"] = repo_var.get().strip() or GITHUB_DEFAULT_REPO
            settings["github_branch"] = branch_var.get().strip() or GITHUB_DEFAULT_BRANCH
            settings["github_dir"] = (dir_var.get().strip() or GITHUB_DEFAULT_DIR).strip("/")
            save_settings(settings)
            save_github_key(gh_var.get().strip())
            save_deepseek_key(ds_var.get().strip())
            save_groq_key(groq_var.get().strip())
            save_eleven_key(el_var.get().strip())
            save_vault_pass(pass_var.get().strip())
            try:
                gh_btn.configure(text=("GitHub: настроен" if load_github_key()
                                       else "GitHub: не настроен"))
            except tk.TclError:
                pass

        def save_tokens():
            passphrase = pass_var.get().strip()
            if not passphrase:
                status.set("Укажите мастер-пароль (можно нажать «Сгенерировать»).")
                return
            collect()
            try:
                data = build_cloud_vault(passphrase, settings)
                save_local_vault(data)
            except Exception as e:
                status.set(f"Не удалось собрать vault.json: {e}")
                return
            token = load_github_key()
            if not token:
                status.set("Ключи сохранены, vault.json собран на компьютере. Для выгрузки в GitHub "
                           "нужен GitHub-токен.")
                return
            status.set("Ключи сохранены. Выгружаю vault.json в GitHub…")

            def run():
                try:
                    changed, text = upload_vault_on_github(
                        token, settings["github_repo"], settings["github_branch"],
                        settings["github_dir"], data)
                    q.put(("gh_check", True, text + " В плеере на телефоне введите мастер-пароль."))
                except Exception as e:
                    q.put(("gh_check", False, f"vault.json собран локально, но не выгружен: {e}"))

            threading.Thread(target=run, daemon=True).start()

        def on_check(ok, text):
            try:
                if dlg.winfo_exists():
                    status.set(text)
            except tk.TclError:
                pass

        dlg._gh_check = on_check
        row_btns = tk.Frame(dlg, bg=p["app"])
        row_btns.pack(fill="x", padx=18, pady=(12, 16))
        all_btn = ttk.Button(row_btns, text="Проверить все", command=check_all)
        all_btn.pack(side="left")
        ttk.Button(row_btns, text="Закрыть", command=dlg.destroy).pack(side="right")
        ttk.Button(row_btns, text="Сохранить", style="Accent.TButton",
                   command=save_tokens).pack(side="right", padx=8)
        dlg.update_idletasks()
        try:
            x = root.winfo_rootx() + (root.winfo_width() - dlg.winfo_reqwidth()) // 2
            y = root.winfo_rooty() + (root.winfo_height() - dlg.winfo_reqheight()) // 3
            dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

    def run_all_pipeline():
        """Одна кнопка: IPA → аудио урока → .lesson → GitHub → вопросы и эталоны."""
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        sel = [int(i) for i in tree.selection()]
        indices = sorted(set(sel)) if sel else list(range(len(files)))
        if not indices:
            warn("Выберите файл в списке.")
            return
        cfg = read_cfg()
        if cfg is None:
            return
        out_dir = ensure_out_dir()
        if out_dir is None:
            return
        collect_settings()
        save_settings(settings)
        if not find_ffmpeg():
            err("Не найден ffmpeg.")
            return
        api_key = load_deepseek_key()
        if not api_key:
            practice_settings_dialog()
            warn("Вставьте ключ DeepSeek в окне Practice и повторите.")
            return
        token = load_github_key()
        if not token:
            github_settings_dialog()
            warn("Вставьте токен GitHub и нажмите «Сохранить», затем повторите.")
            return
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")
        eleven_key = load_eleven_key()
        force = bool(force_reset.get())
        cancel.clear()
        busy["mode"] = "pipeline"
        # Этапы: подготовка, IPA, аудио, урок .lesson, вопросы Practice,
        # список уроков. Полоса идёт по всем этапам всех файлов.
        total_steps = 2 + len(indices) * 4
        bar["value"], bar["maximum"] = 0, total_steps
        for b in (gen_all_btn, gen_sel_btn, all_btn, export_btn, preview_btn,
                  primary_btn):
            b.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Всё сразу: готовлю уроки…")

        def ensure_ipa(path):
            """Достраивает Wiktionary IPA. Возвращает (добавлено, не удалось)."""
            try:
                data = json.loads(Path(path).read_text("utf-8"))
            except Exception:
                return 0, 0
            added = failed = 0
            for seg in data.get("segments", []) or []:
                text = str(seg.get("text") or "").strip()
                if not text or normalize_wipa(seg.get("wiktionary_ipa")):
                    continue
                ipa = ""
                for _ in range(2):
                    try:
                        ipa = generate_wiktionary_ipa(text)
                    except Exception:
                        ipa = ""
                    if normalize_wipa(ipa):
                        break
                if normalize_wipa(ipa):
                    seg["wiktionary_ipa"] = ipa
                    added += 1
                else:
                    failed += 1
            if added:
                atomic_write_text(Path(path),
                                  json.dumps(data, ensure_ascii=False, indent=2),
                                  backup=True)
            return added, failed

        def worker():
            done = failed = 0
            failures = []
            stage = "подготовка"
            try:
                q.put(("log", f"⚡ Всё сразу: {repo} / {folder} ({branch})"))
                q.put(("progress", 0, total_steps,
                       "Этап 1 из 6: подготовка — плеер и служебные файлы"))
                # Манифест и общие пометки — один раз на весь запуск
                manifest = {"version": 1, "lessons": []}
                try:
                    code, info = github_api(
                        token, "GET",
                        f"https://api.github.com/repos/{repo}/contents/"
                        f"{urllib.parse.quote(folder + '/lessons.json')}"
                        f"?ref={urllib.parse.quote(branch)}")
                    if code == 200 and isinstance(info, dict) and info.get("content"):
                        old = json.loads(base64.b64decode(info["content"]).decode("utf-8"))
                        if isinstance(old.get("lessons"), list):
                            manifest["lessons"] = old["lessons"]
                except GitHubError as e:
                    if not str(e).startswith("404"):
                        raise
                by_key = {x.get("key"): x for x in manifest["lessons"]
                          if isinstance(x, dict)}
                tl_summary_keys = set()   # у этих уроков summary свой, из .ss/таймингов
                for k, e in by_key.items():
                    if isinstance(e, dict) and e.get("uploaded"):
                        uploaded[k] = float(e["uploaded"])
                manifest["repo"] = repo
                manifest["branch"] = branch
                manifest["dir"] = folder
                marks_side = {}
                try:
                    side = github_get_json(token, repo, branch, f"{folder}/marks.json")
                    if isinstance(side, dict) and isinstance(side.get("lessons"), dict):
                        marks_side = side["lessons"]
                except Exception:
                    marks_side = {}
                # Плеер и служебные файлы — только если изменились
                player_files = (
                    ("player.html", build_player_html("Lessons").encode("utf-8"),
                     "Плеер: обновление"),
                    ("sw.js", PLAYER_SW.encode("utf-8"), "Плеер: офлайн-режим"),
                    ("manifest.webmanifest",
                     json.dumps(PLAYER_MANIFEST, ensure_ascii=False, indent=1).encode("utf-8"),
                     "Плеер: установка на телефон"),
                )
                for fname, content, message in player_files:
                    old_bytes = github_get_file(token, repo, branch, f"{folder}/{fname}")
                    if old_bytes == content:
                        continue
                    github_put_file(token, repo, branch, f"{folder}/{fname}",
                                    content, message)
                    q.put(("log", f"✔ {fname}"))

                q.put(("progress", 1, total_steps,
                       "Этап 1 из 6: подготовка — плеер и служебные файлы готовы"))
                for k, idx in enumerate(indices, 1):
                    if cancel.is_set():
                        break
                    f = files[idx]
                    name = Path(f).name
                    base_step = 1 + (k - 1) * 4
                    try:
                        # 1. Транскрипция IPA
                        stage = "IPA"
                        q.put(("progress", base_step, total_steps,
                               f"Этап 2 из 6: IPA · файл {k} из {len(indices)}"))
                        added, bad = ensure_ipa(f)
                        if added:
                            q.put(("log", f"🔤 {name}: IPA добавлена ({added})"))
                        if bad:
                            q.put(("log", f"⚠ {name}: IPA не удалась для {bad} сегм."))
                        # 2. Аудио урока
                        stage = "аудио"
                        q.put(("progress", base_step + 1, total_steps,
                               f"Этап 3 из 6: аудио · файл {k} из {len(indices)}"))
                        mp3 = mp3_for(f)
                        tl = sp.load_timeline(str(mp3))
                        stale = (not mp3.exists()
                                 or mp3.stat().st_mtime < Path(f).stat().st_mtime
                                 or tl is None)
                        if force or stale:
                            q.put(("log", f"🔊 {name}: озвучиваю урок…"))
                            chunks, extras, hints = prepare_job(f)
                            empty = [str(x).zfill(2) for x, c in enumerate(chunks, 1)
                                     if not str(c).strip()]
                            if empty:
                                raise RuntimeError("пустой текст в сегментах "
                                                   + ", ".join(empty))
                            build_file(chunks, extras, hints, str(mp3), cfg,
                                       lambda *a: None, cancel)
                            tl = sp.load_timeline(str(mp3))
                            if tl is None:
                                raise RuntimeError("нет таймингов после озвучки")
                            q.put(("log", f"✔ {name}: аудио готово"))
                        else:
                            q.put(("log", f"· {name}: аудио без изменений"))
                        # 3. Урок и выгрузка
                        stage = "урок .lesson"
                        q.put(("progress", base_step + 2, total_steps,
                               f"Этап 4 из 6: урок .lesson · файл {k} из {len(indices)}"))
                        key = Path(mp3).stem
                        fname = quiz_slug(key) + ".lesson"
                        old = by_key.get(key) or {}
                        fav = None
                        marks = None
                        if old.get("file") == fname:
                            prev = github_get_json(token, repo, branch,
                                                   f"{folder}/{fname}")
                            if isinstance(prev, dict):
                                if isinstance(prev.get("favorite"), bool):
                                    fav = prev["favorite"]
                                if isinstance(prev.get("marks"), list):
                                    marks = prev["marks"]
                        if marks is None and isinstance(old.get("marks"), list):
                            marks = old["marks"]
                        side = marks_side.get(key) if isinstance(
                            marks_side.get(key), dict) else {}
                        if isinstance(side.get("favorite"), bool):
                            fav = side["favorite"]
                        if isinstance(side.get("marks"), list):
                            try:
                                fits = (side.get("n") is None
                                        or int(side.get("n")) == len(tl.get("texts") or []))
                            except (TypeError, ValueError):
                                fits = False
                            if fits:
                                marks = side["marks"]
                        blob = build_lesson_bytes(mp3, tl, fav, marks)
                        stamp = hashlib.sha1(blob).hexdigest()[:16]
                        if old.get("file") == fname and old.get("stamp") == stamp:
                            q.put(("log", f"· {fname}: без изменений"))
                        else:
                            github_put_file(token, repo, branch, f"{folder}/{fname}",
                                            blob, f"Урок v2: {key}")
                            q.put(("log", f"✔ {fname}"))
                        entry = {"key": key, "title": key, "file": fname,
                                 "stamp": stamp, "uploaded": time.time()}
                        own_summary = lesson_summary_text(tl.get("summary"))
                        if own_summary:
                            tl_summary_keys.add(key)
                        summary = own_summary or lesson_summary_text(old.get("summary"))
                        if summary:
                            entry["summary"] = summary
                        if fav is not None:
                            entry["favorite"] = fav
                        if marks is not None:
                            entry["marks"] = [bool(x) for x in marks]
                        by_key[key] = entry
                        uploaded[key] = entry["uploaded"]
                        # 4. Вопросы и эталоны
                        stage = "вопросы Practice"
                        q.put(("progress", base_step + 3, total_steps,
                               f"Этап 5 из 6: вопросы Practice · файл {k} из {len(indices)}"))
                        quiz_path = f"{folder}/quiz/{quiz_slug(key)}.json"
                        old_quiz = github_get_json(token, repo, branch, quiz_path)
                        try:
                            quiz_ver = int(old_quiz.get("version") or 1) \
                                if isinstance(old_quiz, dict) else 0
                        except (TypeError, ValueError):
                            quiz_ver = 0
                        fresh_quiz = quiz_ver >= QUIZ_VERSION
                        if force or stale or not fresh_quiz:
                            q.put(("log", f"🧠 {key}: вопросы и эталоны…"))
                            questions = generate_quiz_questions(
                                api_key, key, tl.get("texts") or [])
                            with tempfile.TemporaryDirectory(prefix="ss_quiz_") as tmp:
                                audio = []
                                answers = []
                                for i, item in enumerate(questions, 1):
                                    path = Path(tmp) / f"q{i}.mp3"
                                    synth_quiz_audio(item["text"],
                                                     tl.get("engine") or "edge",
                                                     tl.get("voice") or "",
                                                     path, eleven_key)
                                    audio.append(path)
                                    if item.get("model"):
                                        apath = Path(tmp) / f"a{i}.mp3"
                                        synth_quiz_audio(item["model"],
                                                         tl.get("engine") or "edge",
                                                         tl.get("voice") or "",
                                                         apath, eleven_key)
                                        answers.append(apath)
                                quiz = build_quiz_payload(key, tl, questions)
                                upload_quiz(token, repo, branch, folder, quiz_slug(key),
                                            quiz, audio, answers)
                            entry["quiz"] = True
                            entry["quiz_stamp"] = str(quiz.get("stamp"))
                            q.put(("log", f"✔ {key}: {len(questions)} вопросов, "
                                          f"эталонов {len(answers)}"))
                        else:
                            entry["quiz"] = True
                            entry["quiz_stamp"] = str(old_quiz.get("stamp") or "")
                            q.put(("log", f"· {key}: вопросы без изменений"))
                        done += 1
                    except Cancelled:
                        break
                    except Exception as e:
                        failed += 1
                        failures.append(f"{name} — этап «{stage}»: {e}")
                        q.put(("log_err",
                               f"✖ {name}: не выполнено на этапе «{stage}» — {e}"))
                    q.put(("progress", base_step + 4, total_steps,
                           f"Файл {k} из {len(indices)}: {name}"))
                # Уроки, удалённые с телефона (череп в корзине плеера)
                stage = "список уроков"
                q.put(("progress", 1 + len(indices) * 4, total_steps,
                       "Этап 6 из 6: список уроков"))
                for key, entry in list(by_key.items()):
                    if not isinstance(entry, dict) or not entry.get("deleted"):
                        continue
                    fname = entry.get("file")
                    try:
                        if fname:
                            github_delete_file(token, repo, branch,
                                               f"{folder}/{fname}",
                                               f"Удалён урок: {key}")
                        by_key.pop(key, None)
                        q.put(("log", f"🗑 {key}: удалён из GitHub"))
                    except Exception as e:
                        q.put(("log_err", f"✖ {key}: не удалось удалить урок — {e}"))
                manifest["lessons"] = sorted(by_key.values(),
                                             key=lambda x: str(x.get("title") or ""))
                # Пока шла выгрузка, телефон мог обновить summary — подхватываем
                manifest = merge_manifest_fresh(token, repo, branch, f"{folder}/lessons.json",
                                                manifest, tl_summary_keys)
                github_put_file(token, repo, branch, f"{folder}/lessons.json",
                                json.dumps(manifest, ensure_ascii=False,
                                           indent=1).encode("utf-8"),
                                "Уроки: список обновлён")
                q.put(("log", "✔ lessons.json"))
                q.put(("progress", total_steps, total_steps, "Готово: все этапы"))
                q.put(("pipeline_done", done, len(indices), failed,
                       cancel.is_set(), failures))
            except Cancelled:
                # Остановка: кнопку «Всё сразу» тоже нужно вернуть в строй
                q.put(("pipeline_done", done, len(indices), 0, True))
            except Exception as e:
                q.put(("pipeline_error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def generate_quizzes():
        """Готовит вопросы Practice по урокам, у которых есть аудио и тайминги."""
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        sel = [int(i) for i in tree.selection()]
        indices = sel or list(range(len(files)))
        ready = []
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            mp3 = mp3_for(f)
            tl = sp.load_timeline(str(mp3))
            if not mp3.exists():
                log_err(f"✖ {Path(f).name}: вопросы не подготовлены — аудио не создано")
                continue
            if tl is None:
                log_err(f"✖ {Path(f).name}: вопросы не подготовлены — нет таймингов")
                continue
            ready.append((Path(f).name, mp3, tl))
        if not ready:
            status_var.set("Нечего готовить для Practice")
            return
        api_key = load_deepseek_key()
        if not api_key:
            practice_settings_dialog()
            warn("Вставьте ключ DeepSeek в окне Practice и повторите.")
            return
        token = load_github_key()
        if not token:
            github_settings_dialog()
            warn("Вставьте токен GitHub и нажмите «Сохранить», затем повторите.")
            return
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")
        eleven_key = load_eleven_key()
        # Уроки, которые уже есть в манифесте плеера. Если урока там нет,
        # вопросы выгрузятся, но на телефоне практика не появится —
        # предупредим об этом в журнале.
        published = set()
        try:
            manifest = github_get_json(token, repo, branch, f"{folder}/lessons.json")
            if isinstance(manifest, dict) and isinstance(manifest.get("lessons"), list):
                published = {x.get("key") for x in manifest["lessons"] if isinstance(x, dict)}
        except Exception:
            published = set()
        cancel.clear()
        busy["mode"] = "quiz"
        bar["value"], bar["maximum"] = 0, len(ready)
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        cancel_btn.configure(state="normal")
        status_var.set("Готовлю вопросы Practice…")

        def worker():
            done = failed = 0
            for k, (name, mp3, tl) in enumerate(ready, 1):
                if cancel.is_set():
                    break
                key = Path(mp3).stem
                try:
                    q.put(("log", f"🧠 {key}: придумываю вопросы…"))
                    questions = generate_quiz_questions(api_key, key, tl.get("texts") or [])
                    with tempfile.TemporaryDirectory(prefix="ss_quiz_") as tmp:
                        audio = []
                        answers = []
                        for i, item in enumerate(questions, 1):
                            path = Path(tmp) / f"q{i}.mp3"
                            synth_quiz_audio(item["text"], tl.get("engine") or "edge",
                                             tl.get("voice") or "", path, eleven_key)
                            audio.append(path)
                            if item.get("model"):
                                apath = Path(tmp) / f"a{i}.mp3"
                                synth_quiz_audio(item["model"], tl.get("engine") or "edge",
                                                 tl.get("voice") or "", apath, eleven_key)
                                answers.append(apath)
                        quiz = build_quiz_payload(key, tl, questions)
                        upload_quiz(token, repo, branch, folder, quiz_slug(key), quiz,
                                    audio, answers)
                    done += 1
                    q.put(("log", f"✔ {key}: {len(questions)} вопросов, "
                                  f"эталонов {len(answers)}"))
                    if key in published:
                        set_manifest_quiz(token, repo, branch, folder, key,
                                          quiz.get("stamp"))
                    else:
                        q.put(("log", f"⚠ {key}: урока ещё нет в плеере — выгрузите его "
                                      f"через «В плеер (GitHub)», иначе Practice не появится"))
                except Exception as e:
                    failed += 1
                    q.put(("log_err", f"✖ {key}: вопросы не подготовлены — {e}"))
                q.put(("progress", k, len(ready),
                       f"Вопросы Practice: {name} ({k} из {len(ready)})"))
            q.put(("quiz_done", done, len(ready), failed, cancel.is_set()))

        threading.Thread(target=worker, daemon=True).start()

    def generate_summaries(indices=None):
        """Краткие описания уроков (summary): из .ss или через DeepSeek.

        Если в metadata.summary описания нет — просим DeepSeek по фразам урока,
        пишем его в .ss и в тайминги, а уже выгруженным урокам — в lessons.json,
        чтобы описание сразу появилось в плеере. indices=None — выбранные или все.
        """
        if busy["mode"]:
            warn("Дождитесь завершения текущей операции.")
            return
        if not files:
            warn("Сначала добавьте файлы .ss.")
            return
        if indices is None:
            sel = [int(i) for i in tree.selection()]
            indices = sel or list(range(len(files)))
        ready = []
        for i in indices:
            if not 0 <= i < len(files):
                continue
            f = files[i]
            title, summary, texts = ss_summary_info(f)
            ready.append((Path(f).name, f, title, summary, texts))
        if not ready:
            status_var.set("Нечего описывать")
            return
        todo = [r for r in ready if not r[3]]
        api_key = load_deepseek_key()
        if todo and not api_key:
            practice_settings_dialog()
            warn("Вставьте ключ DeepSeek в окне Practice и повторите.")
            return
        token = load_github_key()
        repo = settings.get("github_repo") or GITHUB_DEFAULT_REPO
        branch = settings.get("github_branch") or GITHUB_DEFAULT_BRANCH
        folder = (settings.get("github_dir") or GITHUB_DEFAULT_DIR).strip("/")
        cancel.clear()
        busy["mode"] = "summary"
        bar["value"], bar["maximum"] = 0, len(ready)
        gen_all_btn.configure(state="disabled")
        gen_sel_btn.configure(state="disabled")
        export_btn.configure(state="disabled")
        preview_btn.configure(state="disabled")
        try:
            summary_btn.configure(state="disabled")
        except tk.TclError:
            pass
        cancel_btn.configure(state="normal")
        status_var.set("Готовлю краткие описания…")

        def worker():
            done = failed = 0
            summaries = {}
            for k, (name, f, title, existing, texts) in enumerate(ready, 1):
                if cancel.is_set():
                    break
                key = Path(f).stem
                if existing:
                    summaries[key] = existing
                    q.put(("log", f"· {name}: описание уже есть"))
                else:
                    try:
                        q.put(("log", f"✎ {name}: генерирую описание…"))
                        summary = generate_lesson_summary(api_key, title, texts)
                        set_ss_summary(f, summary)
                        set_timeline_summary(mp3_for(f), summary)
                        summaries[key] = summary
                        done += 1
                        q.put(("log", f"✔ {name}: описание сохранено"))
                    except Exception as e:
                        failed += 1
                        q.put(("log_err", f"✖ {name}: описание не готово — {e}"))
                q.put(("progress", k, len(ready),
                       f"Описания: {name} ({k} из {len(ready)})"))
            if summaries and token:
                try:
                    changed = set_manifest_summaries(token, repo, branch, folder, summaries)
                    if changed:
                        q.put(("log", f"✔ lessons.json: описаний обновлено {changed}"))
                    else:
                        q.put(("log", "· lessons.json: изменения не нужны"))
                except Exception as e:
                    q.put(("log_err", f"✖ lessons.json: описания не выгружены — {e}"))
            elif summaries:
                q.put(("log", "· Токен GitHub не задан — описания сохранены в .ss "
                              "и уйдут в плеер при выгрузке уроков"))
            q.put(("summary_done", done, len(ready), failed, cancel.is_set()))

        threading.Thread(target=worker, daemon=True).start()

    def stop():
        cancel.set()
        status_var.set("Останавливаю выгрузку…" if busy["mode"] == "upload"
                       else "Останавливаю экспорт…" if busy["mode"] in ("vlc", "lesson") else "Останавливаю…")

    def on_close():
        try: preview_player.stop()
        except Exception: pass
        try: voice_picker._close()
        except Exception: pass
        cleanup_previews_runtime()   # серверы и папки предпросмотра
        collect_settings()
        save_settings(settings)
        root.destroy()

    cancel_btn.configure(command=stop)
    root.protocol("WM_DELETE_WINDOW", on_close)

    inp = BASE / "input"
    if inp.is_dir():
        for p in sorted(inp.iterdir()):
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXT and p.name not in hidden_input:
                files.append(str(p))
    # Файлы, добавленные в прошлый раз (в т.ч. из других папок): возвращаем
    # в список, чтобы после перезапуска не собирать уроки заново
    known = {str(Path(f)) for f in files}
    for raw in settings.get("input_files") or []:
        try:
            p = Path(str(raw))
            hidden = p.parent == inp and p.name in hidden_input
            if (p.is_file() and p.suffix.lower() in SUPPORTED_EXT
                    and not hidden and str(p) not in known):
                files.append(str(p))
                known.add(str(p))
        except OSError:
            continue
    # Даты выгрузки из прошлого запуска: этап «В GitHub» виден сразу,
    # даже если сейчас нет связи — фоновое обновление потом уточнит
    for key, ts in (settings.get("uploaded_map") or {}).items():
        try:
            uploaded[str(key)] = float(ts)
        except (TypeError, ValueError):
            continue
    refresh_list()
    update_engine_ui()
    update_rate_range()
    poll_kokoro()
    apply_theme()
    for pr in problems: log_line("⚠ " + pr)
    if not dnd: log_line("ℹ Перетаскивание файлов недоступно.")
    poll()
    poll_voices()
    poll_previews()
    poll_ipa()
    # Плеер на GitHub обновляется сам при запуске — в фоне, без окон
    auto_update_player()
    refresh_uploaded_async()

    # Размер окна — по содержимому, чтобы все элементы помещались сразу.
    # Если окно уже открывали, возвращаем его прежний размер и позицию.
    root.update_idletasks()
    need_w = max(1040, root.winfo_reqwidth())
    need_h = max(640, root.winfo_reqheight())
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    saved_geo = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)",
                             str(settings.get("win_geometry") or "").strip())
    if saved_geo:
        win_w = min(max(int(saved_geo.group(1)), 900), screen_w - 40)
        win_h = min(max(int(saved_geo.group(2)), 600), screen_h - 90)
        x, y = int(saved_geo.group(3)), int(saved_geo.group(4))
        if x < -40 or y < -40 or x > screen_w - 160 or y > screen_h - 120:
            x = max(0, (screen_w - win_w) // 2)
            y = max(0, (screen_h - win_h) // 2 - 20)
        root.geometry(f"{win_w}x{win_h}+{x}+{y}")
    else:
        win_w = min(need_w, screen_w - 40)
        win_h = min(need_h, screen_h - 90)
        root.geometry(f"{win_w}x{win_h}+{max(0, (screen_w - win_w) // 2)}+{max(0, (screen_h - win_h) // 2 - 20)}")
    if settings.get("win_zoomed"):
        try:
            root.state("zoomed")
        except tk.TclError:
            pass

    root.mainloop()


def main():
    migrate_legacy_files()
    rotate_error_log()
    cleanup_previews()
    problems = prepare()
    if not find_ffmpeg():
        problems.append("ffmpeg не найден — создание аудио не заработает.")
    dnd = None
    try:
        from tkinterdnd2 import DND_FILES, TkinterDnD
        dnd = (TkinterDnD, DND_FILES)
    except Exception:
        pass
    run_gui(problems, dnd)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        fatal(traceback.format_exc())
        raise