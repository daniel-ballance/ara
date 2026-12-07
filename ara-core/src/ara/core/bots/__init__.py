"""Ara Bot Profiles, multi-user identity, Hub peer bus with auto-wake, and scheduled routines."""

from ara.core.bots.capability import BotPersonaCapability, build_bot_worker_capabilities
from ara.core.bots.models import (
    BOT_TEMPLATES,
    BotKind,
    BotProfile,
    BotSlackConfig,
    BotTemplate,
    BotWakePolicy,
    PeerWakeAudit,
    ResolvedIdentity,
    RoutineSpec,
    UiPreset,
    UserProfile,
    UserRole,
    WakeMode,
    list_bot_templates,
    normalize_handle,
)
from ara.core.bots.peers import (
    HubPeerBus,
    RemoteHubPeerClient,
    RemoteHubPeerConnection,
    RemoteHubPeerInbox,
)
from ara.core.bots.registry import BotRegistry, SlackSecretBundle, UserRegistry
from ara.core.bots.routines import CronSchedule, RoutineScheduler, RoutineStore, compute_next_run

__all__ = [
    "BOT_TEMPLATES",
    "BotKind",
    "BotPersonaCapability",
    "BotProfile",
    "BotRegistry",
    "BotSlackConfig",
    "BotTemplate",
    "BotWakePolicy",
    "CronSchedule",
    "HubPeerBus",
    "PeerWakeAudit",
    "RemoteHubPeerClient",
    "RemoteHubPeerConnection",
    "RemoteHubPeerInbox",
    "ResolvedIdentity",
    "RoutineScheduler",
    "RoutineSpec",
    "RoutineStore",
    "SlackSecretBundle",
    "UiPreset",
    "UserProfile",
    "UserRole",
    "UserRegistry",
    "WakeMode",
    "build_bot_worker_capabilities",
    "compute_next_run",
    "list_bot_templates",
    "normalize_handle",
]
