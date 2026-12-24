"""
Authentication, session token issuance, and invitation code validation for DevRoom Team.
Uses standard-library cryptographic primitives (secrets, hmac, hashlib) for LAN security.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class InviteTicket:
    code: str
    created_at: float
    expires_at: float
    max_uses: int = 0  # 0 = unlimited until expiry
    uses: int = 0

    def is_expired(self, now: Optional[float] = None) -> bool:
        ts = time.time() if now is None else now
        return ts >= self.expires_at


class AuthManager:
    """Manages session password verification, invitation codes, and per-member session tokens."""

    def __init__(self, session_password: str = "") -> None:
        self._salt = secrets.token_bytes(16)
        self._password_hash = self._hash_secret(session_password) if session_password else b""
        self._invites: dict[str, InviteTicket] = {}
        self._tokens: dict[str, str] = {}        # token -> member_id
        self._member_tokens: dict[str, str] = {} # member_id -> token
        self._banned_member_ids: set[str] = set()
        self._banned_names: set[str] = set()
        self._banned_ips: set[str] = set()

    def _hash_secret(self, value: str) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), self._salt, 100_000)

    def set_password(self, password: str) -> None:
        self._password_hash = self._hash_secret(password) if password else b""

    @property
    def requires_password(self) -> bool:
        return bool(self._password_hash)

    def verify_password(self, candidate: str) -> bool:
        if not self._password_hash:
            return True
        if not candidate:
            return False
        cand_hash = self._hash_secret(candidate)
        return hmac.compare_digest(self._password_hash, cand_hash)

    def create_invite(self, ttl_seconds: int = 3600, max_uses: int = 0) -> InviteTicket:
        now = time.time()
        raw = secrets.token_hex(4).upper()
        code = f"{raw[:4]}-{raw[4:]}"
        ticket = InviteTicket(
            code=code,
            created_at=now,
            expires_at=now + max(60, int(ttl_seconds)),
            max_uses=max(0, int(max_uses)),
            uses=0,
        )
        self._invites[code] = ticket
        return ticket

    def verify_and_consume_invite(self, code: str) -> tuple[bool, str]:
        normalized = (code or "").strip().upper()
        ticket = self._invites.get(normalized)
        if not ticket:
            return False, "Invalid invitation code."
        if ticket.is_expired():
            self._invites.pop(normalized, None)
            return False, "Invitation code has expired."
        if ticket.max_uses > 0 and ticket.uses >= ticket.max_uses:
            return False, "Invitation code usage limit reached."

        self._invites[normalized] = InviteTicket(
            code=ticket.code,
            created_at=ticket.created_at,
            expires_at=ticket.expires_at,
            max_uses=ticket.max_uses,
            uses=ticket.uses + 1,
        )
        return True, "Invitation accepted."

    def authenticate_join(
        self,
        *,
        password: str = "",
        invite_code: str = "",
    ) -> tuple[bool, str]:
        """
        Validate a joining client using either a valid invite code or session password.
        If neither password nor invites are configured, open LAN join is permitted.
        """
        if invite_code.strip():
            return self.verify_and_consume_invite(invite_code)
        if self.requires_password:
            if self.verify_password(password):
                return True, "Password verified."
            return False, "Invalid session password."
        return True, "Open LAN session."

    def issue_token(self, member_id: str) -> str:
        old = self._member_tokens.pop(member_id, None)
        if old:
            self._tokens.pop(old, None)
        token = secrets.token_urlsafe(24)
        self._tokens[token] = member_id
        self._member_tokens[member_id] = token
        return token

    def validate_token(self, member_id: str, token: str) -> bool:
        if not member_id or not token:
            return False
        expected = self._member_tokens.get(member_id)
        if not expected:
            return False
        return hmac.compare_digest(expected, token)

    def revoke_member(self, member_id: str) -> None:
        tok = self._member_tokens.pop(member_id, None)
        if tok:
            self._tokens.pop(tok, None)

    def ban_member(
        self,
        *,
        member_id: str = "",
        display_name: str = "",
        ip: str = "",
    ) -> None:
        """Block a member from rejoining by member id, display name and/or IP."""
        if member_id.strip():
            self._banned_member_ids.add(member_id.strip())
        name = " ".join(display_name.strip().lower().split())
        if name:
            self._banned_names.add(name)
        addr = ip.strip()
        if addr:
            self._banned_ips.add(addr)
        self.revoke_member(member_id)

    def unban_member(self, *, member_id: str = "", display_name: str = "", ip: str = "") -> None:
        if member_id.strip():
            self._banned_member_ids.discard(member_id.strip())
        name = " ".join(display_name.strip().lower().split())
        if name:
            self._banned_names.discard(name)
        addr = ip.strip()
        if addr:
            self._banned_ips.discard(addr)

    def is_banned(
        self,
        *,
        member_id: str = "",
        display_name: str = "",
        ip: str = "",
    ) -> bool:
        if member_id.strip() and member_id.strip() in self._banned_member_ids:
            return True
        name = " ".join(display_name.strip().lower().split())
        if name and name in self._banned_names:
            return True
        addr = ip.strip()
        return bool(addr and addr in self._banned_ips)
