# DevRoom — app/updater/minisign.py
# Copyright (c) DevRoom Contributors · GPL-3.0-or-later
"""Minimal, dependency-free minisign signature verification (Ed25519).

The updater trusts ``checksums.txt`` only after its detached minisign
signature (``checksums.txt.minisig``) verifies against the public key that is
hardcoded in :mod:`app.version`.  Only the classic Ed25519 minisign format
(``Ed`` legacy / ``ED`` prehashed with BLAKE2b-512) is accepted.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
from pathlib import Path

# ── Ed25519 (RFC 8032 reference math, extended coordinates) ──────────────
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = x * _I % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_BX = _xrecover(_BY)
_BASE = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY = (0, 1, 1, 0)


def _point_add(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    d = z1 * 2 * z2 % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _scalarmult(point: tuple[int, int, int, int], scalar: int):
    result = _IDENTITY
    addend = point
    while scalar > 0:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        scalar >>= 1
    return result


def _encode_point(point: tuple[int, int, int, int]) -> bytes:
    x, y, z, _t = point
    zinv = pow(z, _P - 2, _P)
    x = (x * zinv) % _P
    y = (y * zinv) % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode_point(raw: bytes):
    if len(raw) != 32:
        raise ValueError("point must be 32 bytes")
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    if y >= _P:
        raise ValueError("y out of range")
    sign = raw[31] >> 7
    x = _xrecover(y)
    if (x & 1) != sign:
        x = _P - x
    if (-x * x + y * y - 1 - _D * x * x * y * y) % _P != 0:
        raise ValueError("point is not on the curve")
    return (x, y, 1, (x * y) % _P)


def ed25519_public_key(seed: bytes) -> bytes:
    """Derive the 32-byte public key from a 32-byte private seed."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return _encode_point(_scalarmult(_BASE, scalar))


def ed25519_sign(message: bytes, seed: bytes) -> bytes:
    """Sign *message* with a 32-byte Ed25519 seed (used by release tooling/tests)."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    prefix = digest[32:]
    public_key = _encode_point(_scalarmult(_BASE, scalar))
    nonce = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_bytes = _encode_point(_scalarmult(_BASE, nonce))
    challenge = (
        int.from_bytes(hashlib.sha512(r_bytes + public_key + message).digest(), "little") % _L
    )
    s = (nonce + challenge * scalar) % _L
    return r_bytes + s.to_bytes(32, "little")


def ed25519_verify(signature: bytes, message: bytes, public_key: bytes) -> bool:
    """Return True when *signature* is valid for *message* under *public_key*."""
    if len(signature) != 64 or len(public_key) != 32:
        return False
    try:
        r_point = _decode_point(signature[:32])
        a_point = _decode_point(public_key)
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(
        hashlib.sha512(signature[:32] + public_key + message).digest(), "little"
    ) % _L
    lhs = _scalarmult(_BASE, s)
    rhs = _point_add(r_point, _scalarmult(a_point, h))
    # Projective coordinates are not unique; compare the canonical encoding.
    return _encode_point(lhs) == _encode_point(rhs)


# ── minisign format ──────────────────────────────────────────────────────
class MinisignError(ValueError):
    """Raised when a minisign key or signature is malformed or invalid."""


def _b64decode(text: str, what: str) -> bytes:
    try:
        return base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MinisignError(f"invalid base64 in {what}") from exc


def parse_public_key(text: str) -> tuple[bytes, bytes]:
    """Parse a minisign public key → ``(key_id, ed25519_public_key)``."""
    lines = [
        line.strip()
        for line in str(text or "").splitlines()
        if line.strip() and not line.strip().startswith("untrusted comment:")
    ]
    if not lines:
        raise MinisignError("no minisign public key configured")
    raw = _b64decode(lines[0], "public key")
    if len(raw) != 42:
        raise MinisignError("invalid minisign public key length")
    alg, key_id, pub = raw[:2], raw[2:10], raw[10:42]
    if alg != b"Ed":
        raise MinisignError("unsupported minisign public key algorithm")
    return key_id, pub


def encode_public_key(key_id: bytes, public_key: bytes) -> str:
    """Build a one-line minisign public key (base64) from raw parts."""
    if len(key_id) != 8 or len(public_key) != 32:
        raise ValueError("key id must be 8 bytes and public key 32 bytes")
    return base64.b64encode(b"Ed" + key_id + public_key).decode("ascii")


def parse_signature(text: str) -> tuple[str, bytes, bytes, str, bytes]:
    """Parse a minisign signature file.

    Returns ``(alg, key_id, signature, trusted_line, global_signature)`` where
    *trusted_line* is the complete ``trusted comment: ...`` line that the
    global signature covers.
    """
    lines = [line.rstrip("\r") for line in str(text or "").splitlines() if line.strip()]
    if len(lines) < 4:
        raise MinisignError("incomplete minisign signature file")
    if lines[0].startswith("untrusted comment:"):
        sig_line = lines[1]
        trusted_line = lines[2]
        global_line = lines[3]
    else:
        sig_line = lines[0]
        trusted_line = lines[1]
        global_line = lines[2]
    if not trusted_line.startswith("trusted comment:"):
        raise MinisignError("missing trusted comment in minisign signature")
    blob = _b64decode(sig_line, "signature")
    if len(blob) != 74:
        raise MinisignError("invalid minisign signature length")
    alg = blob[:2].decode("ascii", "replace")
    if alg not in ("Ed", "ED"):
        raise MinisignError(f"unsupported minisign signature algorithm: {alg!r}")
    key_id, signature = blob[2:10], blob[10:74]
    global_sig = _b64decode(global_line, "global signature")
    if len(global_sig) != 64:
        raise MinisignError("invalid minisign global signature length")
    return alg, key_id, signature, trusted_line, global_sig


def verify_minisign_data(data: bytes, signature_text: str, public_key_text: str) -> str:
    """Verify *data* against a minisign signature file.

    Returns the trusted comment on success and raises :class:`MinisignError`
    otherwise.  The global signature over the trusted comment is checked too.
    """
    key_id, public_key = parse_public_key(public_key_text)
    alg, sig_key_id, signature, trusted_line, global_sig = parse_signature(signature_text)
    if sig_key_id != key_id:
        raise MinisignError("signature was made with a different minisign key")
    message = hashlib.blake2b(data, digest_size=64).digest() if alg == "ED" else data
    if not ed25519_verify(signature, message, public_key):
        raise MinisignError("minisign signature does not match the data")
    # The global signature covers the 64-byte signature followed by the
    # trusted comment text (the part after the "trusted comment: " prefix).
    prefix = "trusted comment: "
    comment_text = (
        trusted_line[len(prefix):]
        if trusted_line.startswith(prefix)
        else trusted_line[len("trusted comment:"):]
    )
    global_message = signature + comment_text.encode("utf-8")
    if not ed25519_verify(global_sig, global_message, public_key):
        raise MinisignError("minisign trusted comment signature is invalid")
    return comment_text


def verify_minisign_file(
    path: Path | str, signature_text: str, public_key_text: str
) -> str:
    """Verify a file on disk against a minisign signature file."""
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise MinisignError(f"cannot read signed file: {exc}") from exc
    return verify_minisign_data(data, signature_text, public_key_text)


def sign_minisign_data(
    data: bytes,
    *,
    seed: bytes,
    key_id: bytes,
    trusted_comment: str = "timestamp:0\tfile:test",
    prehashed: bool = True,
    untrusted_comment: str = "untrusted comment: signature from minisign secret key",
) -> str:
    """Create a minisign signature file (release tooling/tests only)."""
    public_key = ed25519_public_key(seed)
    alg = "ED" if prehashed else "Ed"
    message = hashlib.blake2b(data, digest_size=64).digest() if prehashed else data
    signature = ed25519_sign(message, seed)
    blob = alg.encode("ascii") + key_id + signature
    trusted_line = f"trusted comment: {trusted_comment}"
    # Same layout as minisign: global signature = sig64 || trusted comment text.
    global_sig = ed25519_sign(signature + trusted_comment.encode("utf-8"), seed)
    return "{}\n{}\n{}\n{}\n".format(
        untrusted_comment,
        base64.b64encode(blob).decode("ascii"),
        trusted_line,
        base64.b64encode(global_sig).decode("ascii"),
    )


def public_key_for_seed(seed: bytes, key_id: bytes) -> str:
    """Minisign public key (base64 line + comment) for a test/secret seed."""
    pub = ed25519_public_key(seed)
    comment = f"untrusted comment: minisign public key {key_id.hex().upper()}"
    return f"{comment}\n{encode_public_key(key_id, pub)}\n"
