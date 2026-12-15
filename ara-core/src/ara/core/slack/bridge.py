"""AG-UI streaming + A2UI Block Kit Slack Socket Mode bridge for Ara Bots."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from ara.core.bots.models import BotProfile, RoutineSpec
from ara.core.bots.registry import BotRegistry, UserRegistry
from ara.core.slack.block_kit import (
    build_app_home_view,
    build_interrupt_blocks,
    compile_a2ui_to_blocks,
    parse_slack_action_id,
)
from ara.core.slack.client import SlackSocketClient, SlackWebClient
from ara.core.slack.relay import SlackStreamRelay, SlackTurnBackend
from ara.fs_utils import atomic_write_text

logger = logging.getLogger("ara.core.slack.bridge")

_MENTION_RE = re.compile(r"<@[A-Za-z0-9_-]+>\s*")


class _ThreadMapFile(BaseModel):
    version: int = 1
    threads: dict[str, str] = Field(default_factory=dict)


class SlackBotBridge:
    """Bridges one Ara `BotProfile` to Slack via Socket Mode + Web API."""

    def __init__(
        self,
        *,
        bot: BotProfile,
        bot_token: str,
        app_token: str,
        users: UserRegistry,
        backend: SlackTurnBackend,
        public_base_url: str | None = None,
        web_client: SlackWebClient | None = None,
    ) -> None:
        self.bot = bot
        self._users = users
        self._backend = backend
        self._public_base_url = public_base_url
        self.web = web_client or SlackWebClient(bot_token)
        self.socket = SlackSocketClient(
            web=self.web, app_token=app_token, on_envelope=self.handle_envelope
        )
        self._threads_path = Path(bot.path) / "slack_threads.json"
        self._thread_map = self._load_threads()
        self._thread_locks: dict[str, asyncio.Lock] = {}
        self._seen_events: set[str] = set()
        self._seen_order: list[str] = []

    def _is_duplicate_event(self, event_id: str) -> bool:
        if not event_id:
            return False
        if event_id in self._seen_events:
            return True
        self._seen_events.add(event_id)
        self._seen_order.append(event_id)
        if len(self._seen_order) > 500:
            oldest = self._seen_order.pop(0)
            self._seen_events.discard(oldest)
        return False

    def _is_slack_user_allowed(self, slack_uid: str) -> bool:
        allowlist = self.bot.slack.allowed_slack_user_ids
        if allowlist:
            return slack_uid in allowlist
        # Personal bots default-deny unauthorized DMs when an owner is bound in UserRegistry.
        if self.bot.kind == "personal" and self.bot.owner_user_id:
            owner = self._users.get(self.bot.owner_user_id)
            if owner is not None and owner.slack_user_id:
                return slack_uid == owner.slack_user_id
            return False
        return True

    async def _save_slack_files(self, files: list[Any]) -> list[str]:
        saved: list[str] = []
        uploads_dir = Path(self.bot.path) / "uploads"
        for item in files[:5]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url_private_download") or item.get("url_private") or "")
            if not url:
                continue
            name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(item.get("name") or "attachment"))[:80]
            try:
                content = await self.web.download_private_file(url)
            except Exception as exc:
                logger.warning("Skipping Slack file %s: %s", name, exc)
                continue
            uploads_dir.mkdir(parents=True, exist_ok=True)
            dest = uploads_dir / f"slack-{uuid4().hex[:8]}-{name}"
            dest.write_bytes(content)
            saved.append(str(dest))
        return saved

    def start(self) -> None:
        self.socket.start()

    async def stop(self) -> None:
        await self.socket.stop()

    def _load_threads(self) -> dict[str, str]:
        if not self._threads_path.is_file():
            return {}
        try:
            return dict(_ThreadMapFile.model_validate_json(self._threads_path.read_text(encoding="utf-8")).threads)
        except Exception:
            return {}

    def _save_threads(self) -> None:
        payload = _ThreadMapFile(threads=self._thread_map).model_dump_json(indent=2) + "\n"
        atomic_write_text(self._threads_path, payload, mode=0o600)

    def resolve_thread_id(self, *, channel: str, thread_ts: str, is_dm: bool) -> str:
        key = f"dm:{channel}" if is_dm and not thread_ts else f"{channel}:{thread_ts}"
        existing = self._thread_map.get(key)
        if existing:
            return existing
        thread_id = self.bot.home_thread_id if (is_dm and not thread_ts) else f"slack-{uuid4().hex[:10]}"
        self._thread_map[key] = thread_id
        self._save_threads()
        return thread_id

    async def handle_envelope(self, envelope: dict[str, Any]) -> None:
        env_type = str(envelope.get("type") or "")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            return
        if env_type == "events_api":
            event_id = str(payload.get("event_id") or "")
            if self._is_duplicate_event(event_id):
                return
            event = payload.get("event")
            if isinstance(event, dict):
                await self.handle_event(event)
        elif env_type == "interactive":
            envelope_id = str(envelope.get("envelope_id") or "")
            await self.handle_interactive(payload, envelope_id=envelope_id)

    async def handle_event(self, event: dict[str, Any]) -> None:
        ev_type = str(event.get("type") or "")
        if ev_type == "app_home_opened":
            user_id = str(event.get("user") or "")
            if user_id and self._is_slack_user_allowed(user_id):
                await self.publish_app_home(user_id)
            return

        if ev_type not in ("app_mention", "message"):
            return
        # Ignore bot messages / edits / self echoes to prevent feedback loops.
        subtype = str(event.get("subtype") or "")
        if event.get("bot_id") or (subtype and subtype != "file_share"):
            return
        slack_uid = str(event.get("user") or "")
        if not slack_uid or (self.socket.status.bot_user_id and slack_uid == self.socket.status.bot_user_id):
            return
        if not self._is_slack_user_allowed(slack_uid):
            return

        channel = str(event.get("channel") or "")
        channel_type = str(event.get("channel_type") or "")
        is_dm = channel_type == "im"
        if is_dm and not self.bot.slack.dm_enabled:
            return
        if not is_dm:
            if not self.bot.slack.allow_channels:
                return
            if ev_type == "message":
                if self.bot.slack.require_mention_in_channels:
                    return
                if self.bot.slack.channel_ids and channel not in self.bot.slack.channel_ids:
                    return

        raw_text = str(event.get("text") or "")
        cleaned_text = _MENTION_RE.sub("", raw_text).strip()
        raw_files = event.get("files") if isinstance(event.get("files"), list) else []
        saved_files = await self._save_slack_files(raw_files) if raw_files else []
        if not cleaned_text and not saved_files:
            return

        user = self._users.resolve_by_slack_user_id(slack_uid)
        author = user.display_name if user else slack_uid
        attachment_note = (
            "\n\n[Attached files saved in workspace uploads: " + ", ".join(saved_files) + "]"
            if saved_files
            else ""
        )
        base_prompt = f"{cleaned_text}{attachment_note}".strip()
        prompt = base_prompt if is_dm else f"[{author} in Slack]: {base_prompt}"

        explicit_thread_ts = str(event.get("thread_ts") or "")
        if is_dm and self.bot.slack.flat_dm_timeline and not explicit_thread_ts:
            reply_ts: str | None = None
            thread_id = self.resolve_thread_id(channel=channel, thread_ts="", is_dm=True)
        else:
            reply_ts = explicit_thread_ts or str(event.get("ts") or "")
            thread_id = self.resolve_thread_id(channel=channel, thread_ts=reply_ts, is_dm=is_dm)

        lock = self._thread_locks.setdefault(thread_id, asyncio.Lock())
        async with lock:
            await self._run_and_relay(
                channel=channel, thread_ts=reply_ts, thread_id=thread_id, prompt=prompt
            )

    async def handle_interactive(self, payload: dict[str, Any], *, envelope_id: str = "") -> None:
        if payload.get("type") != "block_actions":
            return
        slack_uid = str((payload.get("user") or {}).get("id") or "")
        if not slack_uid or not self._is_slack_user_allowed(slack_uid):
            return
        dedup_token = envelope_id or str(payload.get("trigger_id") or "")
        if dedup_token and self._is_duplicate_event(f"interactive:{dedup_token}"):
            return
        channel = str((payload.get("channel") or {}).get("id") or "")
        raw_msg = payload.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
        msg_ts = str(msg.get("ts") or "")
        thread_ts = str(msg.get("thread_ts") or msg_ts)
        user = self._users.resolve_by_slack_user_id(slack_uid)
        actor = user.display_name if user else slack_uid

        for action in payload.get("actions") or ():
            if not isinstance(action, dict):
                continue
            action_id = str(action.get("action_id") or "")
            action_ts = str(action.get("action_ts") or "")
            if not dedup_token and action_ts and self._is_duplicate_event(f"action:{action_id}:{action_ts}"):
                continue
            parsed = parse_slack_action_id(action_id)
            if not parsed:
                continue
            if parsed["kind"] == "interrupt":
                await self._resolve_interrupt_action(
                    parsed=parsed, channel=channel, msg_ts=msg_ts, thread_ts=thread_ts, actor=actor
                )
            elif parsed["kind"] == "a2ui":
                await self._resolve_a2ui_action(
                    parsed=parsed, action=action, channel=channel, msg_ts=msg_ts
                )

    async def _resolve_interrupt_action(
        self,
        *,
        parsed: dict[str, str],
        channel: str,
        msg_ts: str,
        thread_ts: str,
        actor: str,
    ) -> None:
        decision = parsed["decision"]
        thread_id = parsed["thread_id"]
        interrupt_id = parsed["interrupt_id"]
        lock = self._thread_locks.setdefault(thread_id, asyncio.Lock())
        async with lock:
            if channel and msg_ts:
                label = "Approved" if decision == "approve" else ("Denied" if decision == "deny" else f"Selected `{decision}`")
                await self.web.chat_update(
                    channel=channel,
                    ts=msg_ts,
                    text=f"{label} by {actor}",
                    blocks=[{"type": "context", "elements": [{"type": "mrkdwn", "text": f"*{label}* by {actor}"}]}],
                )
            resume_entry = {
                "id": interrupt_id,
                "approved": decision != "deny",
                "decision": decision,
            }
            await self._run_and_relay(
                channel=channel,
                thread_ts=thread_ts,
                thread_id=thread_id,
                prompt="",
                resume=[resume_entry],
            )

    async def _resolve_a2ui_action(
        self,
        *,
        parsed: dict[str, str],
        action: dict[str, Any],
        channel: str,
        msg_ts: str,
    ) -> None:
        extra_payload: dict[str, Any] = {}
        if action.get("type") == "checkboxes":
            selected = [
                json.loads(opt.get("value", "{}"))
                for opt in (action.get("selected_options") or ())
                if isinstance(opt, dict) and opt.get("value")
            ]
            extra_payload["selected"] = selected
        elif isinstance(action.get("value"), str):
            try:
                extra_payload = json.loads(action["value"])
            except Exception:
                extra_payload = {"value": action["value"]}

        await self._backend.dispatch_surface_action(
            self.bot,
            scope_id=parsed["scope_id"],
            surface_id=parsed["surface_id"],
            component_id=parsed["component_id"],
            action_name=parsed["action_name"],
            payload=extra_payload,
        )
        if channel and msg_ts:
            projection = await self._backend.get_surfaces(self.bot, board_id=parsed["scope_id"])
            compiled = compile_a2ui_to_blocks(
                projection,
                bot_id=self.bot.id,
                scope_id=parsed["scope_id"],
                public_base_url=self._public_base_url,
            )
            if compiled.blocks:
                await self.web.chat_update(
                    channel=channel,
                    ts=msg_ts,
                    text=compiled.fallback_text,
                    blocks=compiled.blocks,
                )

    async def _run_and_relay(
        self,
        *,
        channel: str,
        thread_ts: str | None,
        thread_id: str,
        prompt: str,
        resume: list[dict[str, Any]] | None = None,
    ) -> str:
        relay = SlackStreamRelay(self.web, channel=channel, thread_ts=thread_ts)
        has_surface_update = False
        interrupts: list[dict[str, Any]] = []

        async for event in self._backend.stream_turn(
            self.bot, thread_id=thread_id, prompt=prompt, resume=resume
        ):
            ev_type = str(event.get("type") or "")
            if ev_type == "TEXT_MESSAGE_CONTENT":
                await relay.append_text(str(event.get("delta") or ""))
            elif ev_type == "TOOL_CALL_START":
                await relay.append_task(
                    task_id=str(event.get("toolCallId") or uuid4().hex[:8]),
                    title=f"Running {event.get('toolCallName') or 'tool'}",
                    status="in_progress",
                )
            elif ev_type == "TOOL_CALL_END":
                await relay.append_task(
                    task_id=str(event.get("toolCallId") or ""),
                    title="Completed step",
                    status="complete",
                )
            elif ev_type == "CUSTOM":
                name = str(event.get("name") or "")
                if "a2ui" in name.lower() or "surface" in name.lower():
                    has_surface_update = True
            elif ev_type == "RUN_FINISHED" and event.get("outcome") == "interrupt":
                raw_int = event.get("interrupt")
                if isinstance(raw_int, dict):
                    interrupts.append(raw_int)

        compiled_blocks: list[dict[str, Any]] | None = None
        if has_surface_update:
            projection = await self._backend.get_surfaces(self.bot, thread_id=thread_id)
            compiled = compile_a2ui_to_blocks(
                projection,
                bot_id=self.bot.id,
                scope_id=thread_id,
                public_base_url=self._public_base_url,
            )
            if compiled.blocks:
                compiled_blocks = compiled.blocks

        await relay.finish(blocks=compiled_blocks)

        for item in interrupts:
            int_id = str(item.get("id") or uuid4().hex[:8])
            reason = str(item.get("reason") or "Approval required")
            raw_payload = item.get("payload")
            payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
            summary = str(payload.get("summary") or payload.get("question") or reason)
            raw_opts = payload.get("options") if isinstance(payload.get("options"), list) else None
            opts = (
                [(str(o.get("value") or o), str(o.get("label") or o)) for o in raw_opts]
                if raw_opts
                else None
            )
            int_blocks = build_interrupt_blocks(
                bot_id=self.bot.id,
                thread_id=thread_id,
                interrupt_id=int_id,
                title=f"{self.bot.display_name} needs confirmation",
                summary=summary,
                options=opts,
            )
            await self.web.chat_post_message(
                channel=channel, thread_ts=thread_ts, text=summary, blocks=int_blocks
            )
        return relay.full_text

    async def publish_app_home(self, slack_user_id: str) -> None:
        projection = await self._backend.get_surfaces(self.bot, board_id=self.bot.default_board_id)
        routines = await self._backend.list_routines(self.bot)
        view = build_app_home_view(
            bot_id=self.bot.id,
            display_name=self.bot.display_name,
            description=self.bot.description,
            board_id=self.bot.default_board_id,
            projection=projection,
            routines=routines,
            public_base_url=self._public_base_url,
        )
        await self.web.views_publish(user_id=slack_user_id, view=view)

    async def post_routine_update(self, routine: RoutineSpec, text: str) -> None:
        channel = routine.post_to_slack_channel or (
            self.bot.slack.channel_ids[0] if self.bot.slack.channel_ids else None
        )
        if not channel:
            return
        await self.web.chat_post_message(
            channel=channel,
            text=f"*{routine.name}*\n{text}"[:3900],
            username=self.bot.slack.persona_username,
            icon_emoji=self.bot.slack.persona_icon_emoji,
        )


class SlackBridgeManager:
    """Lifecycle manager supervising one `SlackBotBridge` per Slack-enabled bot."""

    def __init__(
        self,
        *,
        bots: BotRegistry,
        users: UserRegistry,
        backend: SlackTurnBackend,
        public_base_url: str | None = None,
    ) -> None:
        self._bots = bots
        self._users = users
        self._backend = backend
        self._public_base_url = public_base_url
        self._bridges: dict[str, SlackBotBridge] = {}

    def start_configured(self) -> list[str]:
        started: list[str] = []
        for bot in self._bots.list():
            if self.ensure_bot_bridge(bot):
                started.append(bot.id)
        return started

    def ensure_bot_bridge(self, bot: BotProfile) -> bool:
        if not bot.slack.enabled:
            return False
        secrets = self._bots.read_slack_secrets(bot)
        if not secrets.bot_token or not secrets.app_token:
            return False
        existing = self._bridges.get(bot.id)
        if existing is not None:
            existing.bot = bot
            return True
        bridge = SlackBotBridge(
            bot=bot,
            bot_token=secrets.bot_token,
            app_token=secrets.app_token,
            users=self._users,
            backend=self._backend,
            public_base_url=self._public_base_url,
        )
        self._bridges[bot.id] = bridge
        bridge.start()
        return True

    async def reconnect_bot(self, bot_id: str) -> dict[str, Any]:
        existing = self._bridges.pop(bot_id, None)
        if existing is not None:
            await existing.stop()
        bot = self._bots.get(bot_id)
        if bot is None:
            raise FileNotFoundError(f"Bot not found: {bot_id}")
        started = self.ensure_bot_bridge(bot)
        return {
            "botId": bot.id,
            "connected": started,
            "status": self._bridges[bot.id].socket.status.to_wire() if started else {"state": "disabled"},
        }

    async def post_routine_update(self, bot: BotProfile, routine: RoutineSpec, text: str) -> None:
        bridge = self._bridges.get(bot.id)
        if bridge is not None:
            await bridge.post_routine_update(routine, text)

    def status_snapshot(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for bot in self._bots.list():
            bridge = self._bridges.get(bot.id)
            rows.append(
                {
                    "botId": bot.id,
                    "handle": bot.handle,
                    "displayName": bot.display_name,
                    "enabled": bot.slack.enabled,
                    "hasTokens": bot.slack.has_bot_token and bot.slack.has_app_token,
                    "channels": list(bot.slack.channel_ids),
                    "socket": bridge.socket.status.to_wire() if bridge else {"state": "disabled"},
                }
            )
        return rows

    async def stop_all(self) -> None:
        bridges = list(self._bridges.values())
        self._bridges.clear()
        for bridge in bridges:
            await bridge.stop()
