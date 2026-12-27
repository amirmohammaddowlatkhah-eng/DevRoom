"""Secret storage for API keys / tokens.

Priority:
1. Environment override ``DEVROOM_SECRET_<UPPER_NAME>``.
2. Optional ``keyring`` (Windows Credential Manager) when installed.
3. Windows DPAPI-encrypted local file (per-user encryption via CryptProtectData).
4. Obfuscated fallback file on non-Windows (documented as non-cryptographic).

Secrets are never written to config.json, logs, diagnostics bundles or audit
logs.  ``migrate_plaintext_secret`` moves an old plaintext config value into
secure storage.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

from app.constants import USER_DATA_ROOT

logger = logging.getLogger(__name__)
_SERVICE = "DevRoom"


def secrets_file() -> Path:
    return USER_DATA_ROOT / "secrets.json"


def _env_name(name: str) -> str:
    clean = "".join(ch if ch.isalnum() else "_" for ch in str(name)).upper()
    return f"DEVROOM_SECRET_{clean}"


def _keyring():
    """Return the optional ``keyring`` module, unless disabled by env var."""
    if os.environ.get("DEVROOM_NO_KEYRING"):
        return None
    try:
        import keyring  # type: ignore

        return keyring
    except Exception:  # noqa: BLE001 — keyring is optional
        return None


def _dpapi_protect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(raw: bytes) -> tuple[DATA_BLOB, Any]:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _in_buf = _blob(data)
    out_blob = DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    )
    if not ok:
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    in_blob = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    )
    if not ok:
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _encode(value: str) -> str:
    raw = value.encode("utf-8")
    if os.name == "nt":
        try:
            return "dpapi:" + base64.b64encode(_dpapi_protect(raw)).decode("ascii")
        except Exception:  # noqa: BLE001
            logger.warning("DPAPI unavailable; falling back to local obfuscation")
    return "b64:" + base64.b64encode(raw).decode("ascii")


def _decode(token: str) -> Optional[str]:
    token = str(token or "")
    try:
        if token.startswith("dpapi:"):
            return _dpapi_unprotect(base64.b64decode(token[6:])).decode("utf-8")
        if token.startswith("b64:"):
            return base64.b64decode(token[4:]).decode("utf-8")
    except Exception:  # noqa: BLE001
        logger.debug("Could not decode stored secret", exc_info=True)
    return None


def _load_store() -> dict[str, str]:
    path = secrets_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError):
        pass
    return {}


def _save_store(data: dict[str, str]) -> None:
    path = secrets_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def set_secret(name: str, value: str) -> bool:
    name = str(name or "").strip()
    if not name:
        return False
    try:
        keyring = _keyring()
        if keyring is not None:
            try:
                keyring.set_password(_SERVICE, name, str(value or ""))
                return True
            except Exception:  # noqa: BLE001 — keyring optional/unavailable
                pass
        store = _load_store()
        if value:
            store[name] = _encode(str(value))
        else:
            store.pop(name, None)
        _save_store(store)
        return True
    except Exception:  # noqa: BLE001
        logger.exception("Could not store secret %s", name)
        return False


def get_secret(name: str, default: str = "") -> str:
    name = str(name or "").strip()
    if not name:
        return default
    env_value = os.environ.get(_env_name(name))
    if env_value is not None:
        return env_value
    try:
        keyring = _keyring()
        if keyring is not None:
            try:
                value = keyring.get_password(_SERVICE, name)
                if value is not None:
                    return value
            except Exception:  # noqa: BLE001
                pass
        token = _load_store().get(name)
        if token:
            decoded = _decode(token)
            if decoded is not None:
                return decoded
    except Exception:  # noqa: BLE001
        logger.debug("Could not read secret %s", name, exc_info=True)
    return default


def delete_secret(name: str) -> bool:
    name = str(name or "").strip()
    if not name:
        return False
    removed = False
    try:
        keyring = _keyring()
        if keyring is not None:
            try:
                keyring.delete_password(_SERVICE, name)
                removed = True
            except Exception:  # noqa: BLE001
                pass
        store = _load_store()
        if name in store:
            store.pop(name, None)
            _save_store(store)
            removed = True
    except Exception:  # noqa: BLE001
        pass
    return removed


def list_secret_names() -> list[str]:
    names = set(_load_store())
    try:
        keyring = _keyring()
        if keyring is not None:
            backend = keyring.get_keyring()
            if hasattr(backend, "get_credentials"):
                names.update(
                    cred.username for cred in backend.get_credentials(_SERVICE) if cred.username
                )
    except Exception:  # noqa: BLE001
        pass
    return sorted(names)


def migrate_plaintext_secret(config: Any, config_key: str, secret_name: str) -> bool:
    """Move a plaintext value in config to secret storage and clear it there."""
    try:
        value = str(config.get(config_key) or "")
    except Exception:  # noqa: BLE001
        return False
    if not value:
        return False
    if set_secret(secret_name, value):
        try:
            config.set(config_key, "")
        except Exception:  # noqa: BLE001
            pass
        return True
    return False
