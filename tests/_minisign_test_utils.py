"""Deterministic test-only minisign key + signature helper (never for release)."""
from __future__ import annotations

from app.updater import minisign

TEST_SEED = bytes(range(32))
TEST_KEY_ID = b"DRTEST01"
TEST_PUBLIC_KEY = minisign.public_key_for_seed(TEST_SEED, TEST_KEY_ID)


def sign_checksums(text: str, *, trusted_comment: str = "timestamp:1\tfile:checksums.txt") -> str:
    """Return a valid minisign signature file for *text* using the test key."""
    return minisign.sign_minisign_data(
        text.encode("utf-8"),
        seed=TEST_SEED,
        key_id=TEST_KEY_ID,
        trusted_comment=trusted_comment,
        prehashed=True,
    )
