"""DevRoom Team — LAN-based collaborative development layer for DevRoom."""

from team.authentication import AuthManager, InviteTicket
from team.client import TeamClientError, TeamClientLink
from team.discovery import (
    DiscoveredHost,
    LanDiscoveryBeacon,
    LanDiscoveryScanner,
    NetworkAdapterInfo,
    list_local_adapters,
)
from team.host import TeamHostServer
from team.manager import TeamManager, get_team_manager
from team.permissions import Action, PermissionPolicy, Role
from team.protocol import MessageEnvelope, MessageType, create_message, parse_message
from team.session import (
    SessionInfo,
    TeamConnectionMode,
    TeamMemberProfile,
    TeamSessionState,
)
from team.storage.db import TeamStorage

__all__ = [
    "Action",
    "AuthManager",
    "DiscoveredHost",
    "InviteTicket",
    "LanDiscoveryBeacon",
    "LanDiscoveryScanner",
    "MessageEnvelope",
    "MessageType",
    "NetworkAdapterInfo",
    "PermissionPolicy",
    "Role",
    "SessionInfo",
    "TeamClientError",
    "TeamClientLink",
    "TeamConnectionMode",
    "TeamHostServer",
    "TeamManager",
    "TeamMemberProfile",
    "TeamSessionState",
    "TeamStorage",
    "create_message",
    "get_team_manager",
    "list_local_adapters",
    "parse_message",
]
