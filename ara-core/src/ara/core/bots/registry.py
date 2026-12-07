"""Persistent registries for Ara users, bots, `SOUL.md` personas, and `0600` Slack secrets."""

from __future__ import annotations

import ipaddress
import os
import time
from functools import wraps
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from ara.core.bots.models import (
    BOT_TEMPLATES,
    BotKind,
    BotProfile,
    BotSlackConfig,
    BotWakePolicy,
    ResolvedIdentity,
    UiPreset,
    UserProfile,
    UserRole,
    normalize_handle,
)
from ara.core.projects import Project
from ara.fs_utils import atomic_write_text
from ara.settings import user_config_dir

_BOT_COLORS: tuple[str, ...] = (
    "emerald",
    "amber",
    "violet",
    "blue",
    "rose",
    "cyan",
    "orange",
    "indigo",
)


def _serialized(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return locked


def _is_loopback_client(client_host: str | None) -> bool:
    if not client_host:
        return False
    cleaned = client_host.strip().lower()
    if cleaned in ("localhost", "testclient"):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


class _UsersFile(BaseModel):
    version: int = 1
    users: list[UserProfile] = Field(default_factory=list)


class _BotsFile(BaseModel):
    version: int = 1
    bots: list[BotProfile] = Field(default_factory=list)


class SlackSecretBundle(BaseModel):
    """Sensitive Slack tokens persisted at `0600` inside each bot's workspace."""

    bot_token: str | None = Field(default=None, repr=False)
    app_token: str | None = Field(default=None, repr=False)


class UserRegistry:
    """Atomic `0600` JSON store mapping Tailscale/Slack identities to Ara users."""

    def __init__(self, path: Path | None = None) -> None:
        self._lock = RLock()
        self._path = (
            path.expanduser().resolve()
            if path is not None
            else (user_config_dir() / "users.json").resolve()
        )

    @property
    def path(self) -> Path:
        return self._path

    def _read_unlocked(self) -> list[UserProfile]:
        if not self._path.is_file():
            return []
        try:
            parsed = _UsersFile.model_validate_json(self._path.read_text(encoding="utf-8"))
            return list(parsed.users)
        except Exception:
            return []

    def _write_unlocked(self, users: list[UserProfile]) -> None:
        payload = _UsersFile(users=users).model_dump_json(indent=2) + "\n"
        atomic_write_text(self._path, payload, mode=0o600)

    @_serialized
    def list(self) -> list[UserProfile]:
        return self._read_unlocked()

    @_serialized
    def get(self, user_id: str) -> UserProfile | None:
        key = normalize_handle(user_id)
        return next((u for u in self._read_unlocked() if u.id == key), None)

    @_serialized
    def resolve_by_tailscale_login(self, login: str | None) -> UserProfile | None:
        if not login:
            return None
        needle = login.strip().lower()
        return next((u for u in self._read_unlocked() if u.tailscale_login == needle), None)

    @_serialized
    def resolve_by_slack_user_id(self, slack_user_id: str | None) -> UserProfile | None:
        if not slack_user_id:
            return None
        needle = slack_user_id.strip()
        return next((u for u in self._read_unlocked() if u.slack_user_id == needle), None)

    @_serialized
    def upsert(
        self,
        *,
        user_id: str,
        display_name: str,
        tailscale_login: str | None = None,
        slack_user_id: str | None = None,
        ui_preset: UiPreset = "consumer",
        role: UserRole = "member",
    ) -> UserProfile:
        users = self._read_unlocked()
        slug = normalize_handle(user_id)
        existing = next((u for u in users if u.id == slug), None)
        profile = UserProfile(
            id=slug,
            display_name=display_name.strip() or slug,
            tailscale_login=tailscale_login,
            slack_user_id=slack_user_id,
            ui_preset=ui_preset,
            role=role,
            created_at=existing.created_at if existing is not None else time.time(),
        )
        updated = [u for u in users if u.id != slug]
        updated.append(profile)
        self._write_unlocked(updated)
        return profile

    @_serialized
    def remove(self, user_id: str) -> bool:
        slug = normalize_handle(user_id)
        users = self._read_unlocked()
        updated = [u for u in users if u.id != slug]
        if len(updated) == len(users):
            return False
        self._write_unlocked(updated)
        return True

    def resolve_request_identity(
        self,
        *,
        headers: dict[str, str],
        client_host: str | None,
        trust_tailscale_headers: bool = True,
        allow_dev_header: bool = False,
    ) -> ResolvedIdentity:
        """Resolve caller identity from Tailscale headers (loopback proxy only) or fallback."""
        lowered = {k.lower(): v for k, v in headers.items()}
        from_loopback = _is_loopback_client(client_host)

        if trust_tailscale_headers and from_loopback:
            ts_login = (lowered.get("tailscale-user-login") or "").strip().lower()
            ts_name = (lowered.get("tailscale-user-name") or "").strip()
            if ts_login:
                matched = self.resolve_by_tailscale_login(ts_login)
                if matched is not None:
                    return ResolvedIdentity(
                        user_id=matched.id,
                        display_name=matched.display_name,
                        role=matched.role,
                        ui_preset=matched.ui_preset,
                        source="tailscale",
                        tailscale_login=ts_login,
                    )
                # Unknown tailnet peer: map deterministically as consumer member.
                local_slug = normalize_handle(ts_login.split("@", 1)[0] or "member")
                return ResolvedIdentity(
                    user_id=local_slug,
                    display_name=ts_name or local_slug,
                    role="member",
                    ui_preset="consumer",
                    source="tailscale",
                    tailscale_login=ts_login,
                )

        if allow_dev_header and from_loopback:
            raw_user = (lowered.get("x-ara-user") or "").strip()
            if raw_user:
                matched = self.get(raw_user)
                if matched is not None:
                    return ResolvedIdentity(
                        user_id=matched.id,
                        display_name=matched.display_name,
                        role=matched.role,
                        ui_preset=matched.ui_preset,
                        source="header",
                        tailscale_login=matched.tailscale_login,
                    )

        # Single-user / local direct access defaults to admin workbench mode (or first admin).
        users = self.list()
        admin = next((u for u in users if u.role == "admin"), None)
        if admin is not None:
            return ResolvedIdentity(
                user_id=admin.id,
                display_name=admin.display_name,
                role="admin",
                ui_preset=admin.ui_preset,
                source="default",
                tailscale_login=admin.tailscale_login,
            )
        return ResolvedIdentity(
            user_id="local",
            display_name="Local Owner",
            role="admin",
            ui_preset="workbench",
            source="default",
        )


class BotRegistry:
    """Atomic `0600` JSON store for personal and specialist Bot profiles + workspace files."""

    def __init__(
        self,
        *,
        registry_path: Path | None = None,
        bots_root: Path | None = None,
    ) -> None:
        self._lock = RLock()
        base = user_config_dir()
        self._path = (
            registry_path.expanduser().resolve()
            if registry_path is not None
            else (base / "bots.json").resolve()
        )
        self._bots_root = (
            bots_root.expanduser().resolve()
            if bots_root is not None
            else (base / "bots").resolve()
        )

    @property
    def path(self) -> Path:
        return self._path

    @property
    def bots_root(self) -> Path:
        return self._bots_root

    def _read_unlocked(self) -> list[BotProfile]:
        if not self._path.is_file():
            return []
        try:
            parsed = _BotsFile.model_validate_json(self._path.read_text(encoding="utf-8"))
            return [self._annotate_secret_flags(bot) for bot in parsed.bots]
        except Exception:
            return []

    def _write_unlocked(self, bots: list[BotProfile]) -> None:
        cleaned = [
            bot.model_copy(
                update={
                    "slack": bot.slack.model_copy(
                        update={"has_bot_token": False, "has_app_token": False}
                    )
                }
            )
            for bot in bots
        ]
        payload = _BotsFile(bots=cleaned).model_dump_json(indent=2) + "\n"
        atomic_write_text(self._path, payload, mode=0o600)

    def _secrets_path(self, bot: BotProfile) -> Path:
        return Path(bot.path) / "slack.secrets.json"

    def _annotate_secret_flags(self, bot: BotProfile) -> BotProfile:
        secrets = self.read_slack_secrets(bot)
        return bot.model_copy(
            update={
                "slack": bot.slack.model_copy(
                    update={
                        "has_bot_token": bool(secrets.bot_token),
                        "has_app_token": bool(secrets.app_token),
                    }
                )
            }
        )

    def read_slack_secrets(self, bot: BotProfile) -> SlackSecretBundle:
        sec_path = self._secrets_path(bot)
        if not sec_path.is_file():
            return SlackSecretBundle()
        try:
            return SlackSecretBundle.model_validate_json(sec_path.read_text(encoding="utf-8"))
        except Exception:
            return SlackSecretBundle()

    def write_slack_secrets(
        self,
        bot: BotProfile,
        *,
        bot_token: str | None = None,
        app_token: str | None = None,
        clear_bot_token: bool = False,
        clear_app_token: bool = False,
    ) -> SlackSecretBundle:
        current = self.read_slack_secrets(bot)
        next_bot = None if clear_bot_token else (bot_token.strip() if bot_token else current.bot_token)
        next_app = None if clear_app_token else (app_token.strip() if app_token else current.app_token)
        bundle = SlackSecretBundle(bot_token=next_bot or None, app_token=next_app or None)
        sec_path = self._secrets_path(bot)
        if not bundle.bot_token and not bundle.app_token:
            sec_path.unlink(missing_ok=True)
        else:
            atomic_write_text(sec_path, bundle.model_dump_json(indent=2) + "\n", mode=0o600)
        return bundle

    def soul_path(self, bot: BotProfile) -> Path:
        return Path(bot.path) / "SOUL.md"

    def read_soul(self, bot: BotProfile) -> str:
        path = self.soul_path(bot)
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8")

    def write_soul(self, bot: BotProfile, markdown: str) -> None:
        path = self.soul_path(bot)
        atomic_write_text(path, markdown, mode=0o600)

    def inbox_path(self, bot: BotProfile) -> Path:
        return Path(bot.path) / "inbox.json"

    def routines_path(self, bot: BotProfile) -> Path:
        return Path(bot.path) / "routines.json"

    @_serialized
    def list(self) -> list[BotProfile]:
        return self._read_unlocked()

    @_serialized
    def get(self, bot_id_or_handle: str) -> BotProfile | None:
        raw = bot_id_or_handle.strip().lstrip("@").lower()
        if raw.startswith("bot-"):
            raw = raw[4:]
        for bot in self._read_unlocked():
            if bot.id == raw or bot.handle == raw:
                return bot
        return None

    @_serialized
    def get_by_project_id(self, project_id: str) -> BotProfile | None:
        if not project_id.startswith("bot-"):
            return None
        bot_id = project_id[4:]
        return next((b for b in self._read_unlocked() if b.id == bot_id), None)

    def to_hub_project(self, bot: BotProfile) -> Project:
        """Project a `BotProfile` into a `ProjectHub` worker record."""
        return Project(
            id=bot.project_id,
            name=bot.display_name,
            path=bot.path,
            agent=bot.agent or "bot",
            mode="chat",
            is_managed_dir=True,
            is_scratch=False,
            is_primary=False,
            color=bot.color,
            added_at=bot.created_at,
            last_opened_at=bot.updated_at,
        )

    @_serialized
    def create(
        self,
        *,
        handle: str,
        display_name: str | None = None,
        kind: BotKind | None = None,
        template: str | None = None,
        owner_user_id: str | None = None,
        member_user_ids: list[str] | None = None,
        agent: str = "bot",
        model: str | None = None,
        reasoning_effort: str | None = None,
        color: str | None = None,
        avatar: str | None = None,
        description: str | None = None,
        default_board_id: str | None = None,
        soul_markdown: str | None = None,
        wake_policy: BotWakePolicy | None = None,
        slack: BotSlackConfig | None = None,
        peer_handles: list[str] | None = None,
    ) -> BotProfile:
        tpl = BOT_TEMPLATES.get(template) if template else None
        if template and tpl is None:
            raise ValueError(f"Unknown bot template: {template!r}")

        slug = normalize_handle(handle)
        bots = self._read_unlocked()
        if any(b.handle == slug or b.id == slug for b in bots):
            raise ValueError(f"Bot handle already exists: {slug!r}")

        resolved_kind: BotKind = kind or (tpl.kind if tpl else "specialist")
        bot_id = slug or f"bot-{uuid4().hex[:8]}"
        bot_dir = (self._bots_root / bot_id).resolve()
        bot_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(bot_dir, 0o700)
        except OSError:
            pass

        resolved_owner = normalize_handle(owner_user_id) if owner_user_id else None
        resolved_members = sorted(
            {normalize_handle(u) for u in (member_user_ids or []) if u and u.strip()}
        )
        if resolved_owner and resolved_owner not in resolved_members:
            resolved_members.append(resolved_owner)

        now = time.time()
        bot = BotProfile(
            id=bot_id,
            handle=slug,
            display_name=(display_name or (tpl.display_name if tpl else slug.title())).strip(),
            kind=resolved_kind,
            owner_user_id=resolved_owner,
            member_user_ids=resolved_members,
            path=str(bot_dir),
            agent=agent.strip() or "bot",
            model=model.strip() if model else None,
            reasoning_effort=reasoning_effort.strip() if reasoning_effort else None,
            color=color or (tpl.color if tpl else _BOT_COLORS[len(bots) % len(_BOT_COLORS)]),
            avatar=avatar or (tpl.avatar if tpl else "bot"),
            description=(description if description is not None else (tpl.description if tpl else "")).strip(),
            default_board_id=default_board_id or (tpl.default_board_id if tpl else "overview"),
            peer_handles=[normalize_handle(p) for p in peer_handles] if peer_handles is not None else None,
            wake_policy=wake_policy or BotWakePolicy(),
            slack=slack or BotSlackConfig(),
            created_at=now,
            updated_at=now,
        )
        bots.append(bot)
        self._write_unlocked(bots)

        initial_soul = soul_markdown if soul_markdown is not None else (tpl.soul_markdown if tpl else "")
        if initial_soul:
            self.write_soul(bot, initial_soul)

        return self._annotate_secret_flags(bot)

    @_serialized
    def update(self, bot_id_or_handle: str, **updates: Any) -> BotProfile:
        bots = self._read_unlocked()
        target = next(
            (b for b in bots if b.id == bot_id_or_handle or b.handle == bot_id_or_handle),
            None,
        )
        if target is None:
            raise FileNotFoundError(f"Bot not found: {bot_id_or_handle}")

        patch = {k: v for k, v in updates.items() if v is not None}
        if "member_user_ids" in patch:
            patch["member_user_ids"] = sorted({normalize_handle(u) for u in patch["member_user_ids"]})
        if "peer_handles" in patch:
            patch["peer_handles"] = [normalize_handle(p) for p in patch["peer_handles"]]
        patch["updated_at"] = time.time()
        updated_bot = target.model_copy(update=patch)
        next_bots = [updated_bot if b.id == target.id else b for b in bots]
        self._write_unlocked(next_bots)
        return self._annotate_secret_flags(updated_bot)

    @_serialized
    def remove(self, bot_id_or_handle: str) -> BotProfile | None:
        bots = self._read_unlocked()
        target = next(
            (b for b in bots if b.id == bot_id_or_handle or b.handle == bot_id_or_handle),
            None,
        )
        if target is None:
            return None
        self._write_unlocked([b for b in bots if b.id != target.id])
        return target

    def can_user_access(self, identity: ResolvedIdentity, bot: BotProfile) -> bool:
        """Personal bots stay private to their owner; shared specialists allow listed members."""
        if bot.kind == "personal":
            if bot.owner_user_id is None:
                return identity.is_admin
            if identity.source == "default" and identity.is_admin:
                return True
            return identity.user_id == bot.owner_user_id
        # Specialist bot: visible to listed members, or all users when `member_user_ids` is empty.
        if identity.is_admin:
            return True
        if not bot.member_user_ids:
            return True
        return identity.user_id in bot.member_user_ids

    def visible_bots(self, identity: ResolvedIdentity) -> list[BotProfile]:
        return [bot for bot in self.list() if self.can_user_access(identity, bot)]

    def allowed_peers(self, sender: BotProfile) -> list[BotProfile]:
        """Return peer bots that `sender` is permitted to discover and message."""
        all_bots = self.list()
        if sender.peer_handles is not None:
            allowed = set(sender.peer_handles)
            return [b for b in all_bots if b.id != sender.id and b.handle in allowed]

        result: list[BotProfile] = []
        for candidate in all_bots:
            if candidate.id == sender.id:
                continue
            if sender.kind == "personal":
                # Personal bots can talk to other personal bots and shared specialists their owner accesses.
                if (
                    candidate.kind == "personal"
                    or not candidate.member_user_ids
                    or (sender.owner_user_id and sender.owner_user_id in candidate.member_user_ids)
                ):
                    result.append(candidate)
            else:
                # Specialist bots can talk to other specialists and to member personal bots.
                if (
                    candidate.kind == "specialist"
                    or not sender.member_user_ids
                    or (candidate.owner_user_id and candidate.owner_user_id in sender.member_user_ids)
                ):
                    result.append(candidate)
        return result
