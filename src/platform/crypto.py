"""见 docs/INTERFACE_LINUX.md §1.7 与 §3.3。"""

from __future__ import annotations

import os
import stat
import threading
import uuid
from contextlib import suppress
from pathlib import Path

from src.platform import IS_WINDOWS
from src.platform.config import SECRET_KEY_REL_PATH

_MAGIC = b"OKAP1"
_KEY_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16
_KEY_LOCK = threading.Lock()


def _resolve_key_path(key_path: Path | None) -> Path:
    if key_path is not None:
        return Path(key_path)
    env_override = os.environ.get("OK_AP_SECRET_KEY_PATH", "").strip()
    rel_or_abs = env_override or SECRET_KEY_REL_PATH
    return Path.home() / ".config" / rel_or_abs


def _load_or_create_key(path: Path, *, create: bool) -> bytes:
    with _KEY_LOCK:
        if path.exists():
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode != 0o600:
                os.chmod(path, 0o600)
            key = path.read_bytes()
            if len(key) != _KEY_BYTES:
                raise ValueError("Invalid secret key length")
            return key

        if not create:
            raise ValueError("Secret key not found")

        path.parent.mkdir(parents=True, exist_ok=True)
        key = os.urandom(_KEY_BYTES)
        tmp_path = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(fd, 0o600)
            os.write(fd, key)
            os.fsync(fd)
        except Exception:
            os.close(fd)
            with suppress(OSError):
                tmp_path.unlink()
            raise
        os.close(fd)
        try:
            os.replace(tmp_path, path)
            os.chmod(path, 0o600)
        except Exception:
            with suppress(OSError):
                tmp_path.unlink()
            raise
        return key


def protect_secret(
    plaintext: bytes,
    entropy: bytes,
    *,
    description: str = "OK-AP",
    key_path: Path | None = None,
) -> bytes:
    """见 docs/INTERFACE_LINUX.md §1.7。"""
    if not isinstance(plaintext, (bytes, bytearray)):
        raise TypeError("plaintext must be bytes")
    if not isinstance(entropy, (bytes, bytearray)):
        raise TypeError("entropy must be bytes")

    raw_plain = bytes(plaintext)
    raw_entropy = bytes(entropy)

    if IS_WINDOWS:
        import win32crypt  # type: ignore[import-not-found]

        return bytes(win32crypt.CryptProtectData(raw_plain, description, raw_entropy, None, None, 1))

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    resolved = _resolve_key_path(key_path)
    key = _load_or_create_key(resolved, create=True)
    nonce = os.urandom(_NONCE_BYTES)
    encrypted = AESGCM(key).encrypt(nonce, raw_plain, raw_entropy)
    return _MAGIC + nonce + encrypted


def unprotect_secret(
    ciphertext: bytes,
    entropy: bytes,
    *,
    key_path: Path | None = None,
) -> bytes:
    """见 docs/INTERFACE_LINUX.md §1.7。"""
    if not isinstance(ciphertext, (bytes, bytearray)):
        raise ValueError("ciphertext must be bytes")
    if not isinstance(entropy, (bytes, bytearray)):
        raise ValueError("entropy must be bytes")

    raw_ct = bytes(ciphertext)
    raw_entropy = bytes(entropy)

    if IS_WINDOWS:
        import win32crypt  # type: ignore[import-not-found]

        try:
            return bytes(win32crypt.CryptUnprotectData(raw_ct, raw_entropy, None, None, 1)[1])
        except Exception as exc:
            raise ValueError("Failed to unprotect secret") from exc

    if len(raw_ct) < len(_MAGIC) + _NONCE_BYTES + _TAG_BYTES or not raw_ct.startswith(_MAGIC):
        raise ValueError("Invalid ciphertext header or length")

    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    resolved = _resolve_key_path(key_path)
    key = _load_or_create_key(resolved, create=False)
    nonce = raw_ct[len(_MAGIC) : len(_MAGIC) + _NONCE_BYTES]
    payload = raw_ct[len(_MAGIC) + _NONCE_BYTES :]
    try:
        return AESGCM(key).decrypt(nonce, payload, raw_entropy)
    except InvalidTag:
        raise ValueError("Failed to decrypt secret: entropy mismatch or tampered ciphertext") from None


__all__ = ["protect_secret", "unprotect_secret"]
