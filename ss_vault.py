"""Шифрованный файл с ключами (vault.json) для плеера.

Десктоп складывает сюда все токены (GitHub, DeepSeek, Groq, ElevenLabs),
зашифровав их мастер-паролем. Плеер на телефоне расшифровывает файл через
WebCrypto: PBKDF2-HMAC-SHA256 → AES-256-GCM (без AAD).

Формат vault.json::

    {"version": 1, "kdf": "PBKDF2-SHA256", "iter": 250000,
     "salt": "<base64 16 байт>", "iv": "<base64 12 байт>",
     "data": "<base64 шифртекст + 16 байт тега GCM>", "updated": <мс>}

Шифрование сделано на чистом Python (без сторонних библиотек), чтобы файл
собирался на любой машине: нужен только AES-256 в режиме GCM.
"""
import base64
import hashlib
import hmac
import json
import os
import time

VAULT_VERSION = 1
VAULT_ITER = 250000


# --- AES-256 (только шифрование: нужно для счётчика GCM) -------------------
def _gf_mul8(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return r


def _gf_inv8(a):
    if a == 0:
        return 0
    for b in range(1, 256):
        if _gf_mul8(a, b) == 1:
            return b
    return 0


def _make_sbox():
    out = []
    for i in range(256):
        x = _gf_inv8(i)
        r1 = ((x << 1) | (x >> 7)) & 0xFF
        r2 = ((x << 2) | (x >> 6)) & 0xFF
        r3 = ((x << 3) | (x >> 5)) & 0xFF
        r4 = ((x << 4) | (x >> 4)) & 0xFF
        out.append(x ^ r1 ^ r2 ^ r3 ^ r4 ^ 0x63)
    return out


_SBOX = _make_sbox()


def _xtime(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF


def _expand_key(key):
    nk, nr = 8, 14
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        elif i % nk == 4:
            t = [_SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return w


def _aes_encrypt_block(block, w):
    s = list(block)  # столбцы по 4 байта: s[4*c + r]

    def add_round_key(rnd):
        for c in range(4):
            for r in range(4):
                s[4 * c + r] ^= w[4 * rnd + c][r]

    add_round_key(0)
    for rnd in range(1, 15):
        s = [_SBOX[b] for b in s]
        ns = s[:]
        for r in range(1, 4):
            row = [s[4 * c + r] for c in range(4)]
            row = row[r:] + row[:r]
            for c in range(4):
                ns[4 * c + r] = row[c]
        s = ns
        if rnd < 14:
            for c in range(4):
                a = s[4 * c:4 * c + 4]
                s[4 * c + 0] = _gf_mul8(a[0], 2) ^ _gf_mul8(a[1], 3) ^ a[2] ^ a[3]
                s[4 * c + 1] = a[0] ^ _gf_mul8(a[1], 2) ^ _gf_mul8(a[2], 3) ^ a[3]
                s[4 * c + 2] = a[0] ^ a[1] ^ _gf_mul8(a[2], 2) ^ _gf_mul8(a[3], 3)
                s[4 * c + 3] = _gf_mul8(a[0], 3) ^ a[1] ^ a[2] ^ _gf_mul8(a[3], 2)
        add_round_key(rnd)
    return bytes(s)


# --- GCM (без AAD: плеер использует AES-GCM без дополнительных данных) -----
def _gmul128(x, y):
    z = 0
    v = y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        if v & 1:
            v = (v >> 1) ^ 0xE1000000000000000000000000000000
        else:
            v >>= 1
    return z


def _ghash(h_int, data):
    y = 0
    for i in range(0, len(data), 16):
        y = _gmul128(y ^ int.from_bytes(data[i:i + 16], "big"), h_int)
    return y.to_bytes(16, "big")


def _pad16(b):
    r = len(b) % 16
    return b + b"\x00" * ((16 - r) % 16)


def aes_gcm_encrypt(key, iv, plaintext, aad=b""):
    """AES-256-GCM: возвращает шифртекст с 16-байтным тегом в конце."""
    if len(key) != 32:
        raise ValueError("AES-256 needs a 32-byte key")
    if len(iv) != 12:
        raise ValueError("GCM here expects a 12-byte IV")
    w = _expand_key(key)
    h_int = int.from_bytes(_aes_encrypt_block(b"\x00" * 16, w), "big")
    j0 = iv + b"\x00\x00\x00\x01"
    ctr = j0
    ct = bytearray()
    for i in range(0, len(plaintext), 16):
        n = (int.from_bytes(ctr[12:], "big") + 1) & 0xFFFFFFFF
        ctr = ctr[:12] + n.to_bytes(4, "big")
        ks = _aes_encrypt_block(ctr, w)
        chunk = plaintext[i:i + 16]
        ct += bytes(a ^ b for a, b in zip(chunk, ks))
    ct = bytes(ct)
    lens = (len(aad) * 8).to_bytes(8, "big") + (len(ct) * 8).to_bytes(8, "big")
    s = _ghash(h_int, _pad16(aad) + _pad16(ct) + lens)
    e_j0 = _aes_encrypt_block(j0, w)
    tag = bytes(a ^ b for a, b in zip(e_j0, s))
    return ct + tag


def derive_key(passphrase, salt, iterations=VAULT_ITER):
    return hashlib.pbkdf2_hmac(
        "sha256", str(passphrase).encode("utf-8"), salt, int(iterations), dklen=32)


# Обратное преобразование (нужно только для проверки мастер-пароля в десктопе)
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i


def _aes_decrypt_block(block, w):
    s = list(block)

    def add_round_key(rnd):
        for c in range(4):
            for r in range(4):
                s[4 * c + r] ^= w[4 * rnd + c][r]

    add_round_key(14)
    for rnd in range(13, -1, -1):
        ns = s[:]
        for r in range(1, 4):
            row = [s[4 * c + r] for c in range(4)]
            row = row[-r:] + row[:-r]
            for c in range(4):
                ns[4 * c + r] = row[c]
        s = ns
        s = [_INV_SBOX[b] for b in s]
        add_round_key(rnd)
        if rnd > 0:
            for c in range(4):
                a = s[4 * c:4 * c + 4]
                s[4 * c + 0] = (_gf_mul8(a[0], 14) ^ _gf_mul8(a[1], 11)
                                ^ _gf_mul8(a[2], 13) ^ _gf_mul8(a[3], 9))
                s[4 * c + 1] = (_gf_mul8(a[0], 9) ^ _gf_mul8(a[1], 14)
                                ^ _gf_mul8(a[2], 11) ^ _gf_mul8(a[3], 13))
                s[4 * c + 2] = (_gf_mul8(a[0], 13) ^ _gf_mul8(a[1], 9)
                                ^ _gf_mul8(a[2], 14) ^ _gf_mul8(a[3], 11))
                s[4 * c + 3] = (_gf_mul8(a[0], 11) ^ _gf_mul8(a[1], 13)
                                ^ _gf_mul8(a[2], 9) ^ _gf_mul8(a[3], 14))
    return bytes(s)


def aes_gcm_decrypt(key, iv, blob, aad=b""):
    """AES-256-GCM: проверяет тег и возвращает открытый текст."""
    if len(key) != 32 or len(iv) != 12:
        raise ValueError("bad key or iv")
    if len(blob) < 16:
        raise ValueError("ciphertext too short")
    ct, tag = blob[:-16], blob[-16:]
    w = _expand_key(key)
    h_int = int.from_bytes(_aes_encrypt_block(b"\x00" * 16, w), "big")
    j0 = iv + b"\x00\x00\x00\x01"
    lens = (len(aad) * 8).to_bytes(8, "big") + (len(ct) * 8).to_bytes(8, "big")
    s = _ghash(h_int, _pad16(aad) + _pad16(ct) + lens)
    expect = bytes(a ^ b for a, b in zip(_aes_encrypt_block(j0, w), s))
    if not hmac.compare_digest(expect, tag):
        raise ValueError("wrong passphrase or corrupted vault")
    out = bytearray()
    ctr = j0
    for i in range(0, len(ct), 16):
        n = (int.from_bytes(ctr[12:], "big") + 1) & 0xFFFFFFFF
        ctr = ctr[:12] + n.to_bytes(4, "big")
        ks = _aes_encrypt_block(ctr, w)
        chunk = ct[i:i + 16]
        out += bytes(a ^ b for a, b in zip(chunk, ks))
    return bytes(out)


def decrypt_vault(vault, passphrase):
    """Расшифровывает vault.json мастер-паролем. ValueError — пароль не тот."""
    passphrase = (passphrase or "").strip()
    if not isinstance(vault, dict):
        raise ValueError("not a vault file")
    for field in ("salt", "iv", "data"):
        if not vault.get(field):
            raise ValueError("not a vault file")
    if not passphrase:
        raise ValueError("empty master passphrase")
    salt = base64.b64decode(vault["salt"])
    iv = base64.b64decode(vault["iv"])
    blob = base64.b64decode(vault["data"])
    key = derive_key(passphrase, salt, int(vault.get("iter") or VAULT_ITER))
    return json.loads(aes_gcm_decrypt(key, iv, blob).decode("utf-8"))


def build_vault(keys, passphrase, iterations=VAULT_ITER, salt=None, iv=None,
                updated=None):
    """Собирает vault.json: ключи шифруются мастер-паролем.

    keys — словарь (github, github_repo, github_branch, github_dir, deepseek,
    groq, elevenlabs). Пустой пароль недопустим.
    """
    passphrase = (passphrase or "").strip()
    if not passphrase:
        raise ValueError("empty master passphrase")
    salt = salt if salt is not None else os.urandom(16)
    iv = iv if iv is not None else os.urandom(12)
    updated = int(updated if updated is not None else time.time() * 1000)
    payload = dict(keys or {})
    payload["version"] = VAULT_VERSION
    payload["updated"] = updated
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    key = derive_key(passphrase, salt, iterations)
    blob = aes_gcm_encrypt(key, iv, plain)
    return {
        "version": VAULT_VERSION,
        "kdf": "PBKDF2-SHA256",
        "iter": int(iterations),
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "data": base64.b64encode(blob).decode("ascii"),
        "updated": updated,
    }


def build_vault_bytes(keys, passphrase, **kw):
    vault = build_vault(keys, passphrase, **kw)
    return json.dumps(vault, ensure_ascii=False, indent=1).encode("utf-8")
