"""Autenticação em dois fatores (TOTP, RFC 6238) — só stdlib.

O segredo tem 160 bits (base32, sem padding) e o código tem 6 dígitos, passo de
30 segundos, HMAC-SHA1. A verificação aceita a janela do passo atual ±1 e usa
comparação em tempo constante. Os códigos de recuperação são 8 códigos de uso
único no formato XXXX-XXXX; o armazenamento (hash) é responsabilidade do
chamador, que reutiliza o helper de hash de senha do app.
"""

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
CODE_DIGITS = 6
WINDOW_STEPS = 1
SECRET_BYTES = 20
RECOVERY_CODE_COUNT = 8


def generate_secret():
    """Segredo novo de 160 bits, em base32 sem padding."""
    return (
        base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")
    )


def _decode_secret(secret):
    cleaned = re.sub(r"\s+", "", secret or "").upper()
    padding = "=" * (-len(cleaned) % 8)
    try:
        raw = base64.b32decode(cleaned + padding)
    except Exception as exc:
        raise ValueError("Segredo inválido.") from exc
    if len(raw) < 10:
        raise ValueError("Segredo inválido.")
    return raw


def counter(now=None):
    moment = time.time() if now is None else now
    return int(moment // STEP_SECONDS)


def code_at(secret, step_counter):
    """Código de 6 dígitos para um contador (passo de 30s)."""
    key = _decode_secret(secret)
    message = struct.pack(">Q", step_counter)
    digest = hmac.new(key, message, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10**CODE_DIGITS:0{CODE_DIGITS}d}"


def verify(secret, code, now=None, window=WINDOW_STEPS):
    """Devolve o contador correspondente ao código, ou None se inválido."""
    if not re.fullmatch(r"[0-9]{6}", code or ""):
        return None
    current = counter(now)
    for offset in range(-window, window + 1):
        if hmac.compare_digest(code_at(secret, current + offset), code):
            return current + offset
    return None


def otpauth_url(secret, account, issuer="NewTech"):
    """URL otpauth:// para cadastro manual no aplicativo autenticador."""
    return (
        f"otpauth://totp/{quote(issuer)}:{quote(account)}"
        f"?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"
    )


def generate_recovery_codes(count=RECOVERY_CODE_COUNT):
    """Códigos de recuperação de uso único, no formato XXXX-XXXX."""
    codes = []
    for _ in range(count):
        raw = f"{secrets.randbelow(10**8):08d}"
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def normalize_recovery_code(code):
    """Só os dígitos de um código de recuperação (ignora traços e espaços)."""
    return re.sub(r"[^0-9]", "", code or "")
