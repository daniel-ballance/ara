"""Hub-backed `pydantic_ai_harness.peers` transport with ACLs and bounded auto-wake."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter
from pydantic_ai_harness.peers import (
    LocalPeerInbox,
    PeerConnection,
    PeerDelivery,
    PeerInbox,
    PeerInfo,
    PeerMessage,
    PeerSender,
)

from ara.core.bots.models import BotProfile, PeerWakeAudit
from ara.core.bots.registry import BotRegistry
from ara.providers._http import create_async_http_client

logger = logging.getLogger("ara.core.bots.peers")

_PEER_INFO_LIST = TypeAdapter(list[PeerInfo])
_PEER_MSG_LIST = TypeAdapter(list[PeerMessage])
_PEER_DELIVERY = TypeAdapter(PeerDelivery)

WakeRunner = Callable[[BotProfile, PeerMessage, int], Awaitable[None]]
AuditListener = Callable[[PeerWakeAudit], Awaitable[None] | None]


class HubPeerBus:
    """Authoritative per-bot inbox registry, ACL router, and guarded auto-wake coordinator."""

    def __init__(
        self,
        registry: BotRegistry,
        *,
        wake_runner: WakeRunner | None = None,
        audit_listener: AuditListener | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._registry = registry
        self._wake_runner = wake_runner
        self._audit_listener = audit_listener
        self._clock = clock or time.monotonic
        self._inboxes: dict[str, LocalPeerInbox] = {}
        self._hop_counts: dict[str, int] = {}
        self._hop_order: deque[str] = deque()
        self._wake_windows: dict[tuple[str, str], deque[float]] = {}
        self._audit: deque[PeerWakeAudit] = deque(maxlen=200)
        self._wake_tasks: set[asyncio.Task[None]] = set()
        self._waking_bots: set[str] = set()
        self._pending_rewake: dict[str, tuple[str, PeerMessage, int]] = {}
        self._closed = False

    def set_wake_runner(self, runner: WakeRunner | None) -> None:
        self._wake_runner = runner

    def inbox_for(self, bot: BotProfile) -> LocalPeerInbox:
        inbox = self._inboxes.get(bot.id)
        if inbox is None:
            accepting = bot.wake_policy.mode != "disabled"
            inbox = LocalPeerInbox(path=self._registry.inbox_path(bot), accepting=accepting)
            self._inboxes[bot.id] = inbox
        else:
            inbox.accepting = bot.wake_policy.mode != "disabled"
        return inbox

    def recent_activity(self, *, limit: int = 50) -> list[PeerWakeAudit]:
        items = list(self._audit)
        return items[-max(1, min(limit, 200)) :]

    def connection_for(self, sender_handle_or_id: str) -> PeerConnection:
        """Return an in-process `PeerConnection` bound to one bot handle."""
        return _LocalBusConnection(self, sender_handle_or_id)

    async def list_peers(self, sender_handle_or_id: str) -> list[PeerInfo]:
        sender = self._registry.get(sender_handle_or_id)
        if sender is None:
            return []
        peers: list[PeerInfo] = []
        for candidate in self._registry.allowed_peers(sender):
            inbox = self.inbox_for(candidate)
            pending = len(await inbox.pending())
            peers.append(
                PeerInfo(
                    id=candidate.id,
                    handle=candidate.handle,
                    title=candidate.description or candidate.display_name,
                    workspace=candidate.path,
                    status="running" if (inbox.running or candidate.id in self._waking_bots) else "idle",
                    pending=pending,
                    accepts_messages=inbox.accepting,
                )
            )
        return peers

    def _record_hop(self, message_id: str, hop: int) -> None:
        self._hop_counts[message_id] = hop
        self._hop_order.append(message_id)
        while len(self._hop_order) > 1000:
            oldest = self._hop_order.popleft()
            self._hop_counts.pop(oldest, None)

    def _check_rate_limit(self, sender_id: str, recipient: BotProfile) -> bool:
        now = self._clock()
        key = (sender_id, recipient.id)
        bucket = self._wake_windows.setdefault(key, deque())
        cutoff = now - recipient.wake_policy.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= recipient.wake_policy.max_wakes_per_window:
            return False
        bucket.append(now)
        return True

    async def send(
        self,
        *,
        sender_handle_or_id: str,
        recipient_handle_or_id: str,
        text: str,
        key: str,
        reply_to: str | None = None,
    ) -> PeerDelivery:
        sender = self._registry.get(sender_handle_or_id)
        if sender is None:
            raise LookupError(f"Unknown sender bot: {sender_handle_or_id!r}")
        allowed = self._registry.allowed_peers(sender)
        recipient = next(
            (
                b
                for b in allowed
                if b.id == recipient_handle_or_id or b.handle == recipient_handle_or_id
            ),
            None,
        )
        if recipient is None:
            raise LookupError(f"No reachable peer {recipient_handle_or_id!r} for {sender.handle!r}.")

        msg_id = uuid5(NAMESPACE_URL, f"{sender.id}/{key}").hex
        hop_count = (self._hop_counts.get(reply_to, 0) + 1) if reply_to else 0
        self._record_hop(msg_id, hop_count)

        message = PeerMessage(
            id=msg_id,
            sender=PeerSender(id=sender.id, handle=sender.handle, workspace=sender.path),
            recipient=recipient.id,
            text=text,
            sent_at=datetime.now(UTC),
            reply_to=reply_to,
        )
        inbox = self.inbox_for(recipient)
        delivery = await inbox.receive(message)

        woke, decision = self._evaluate_and_schedule_wake(
            sender=sender,
            recipient=recipient,
            message=message,
            delivery=delivery,
            inbox=inbox,
            hop_count=hop_count,
        )
        audit = PeerWakeAudit(
            id=msg_id,
            sender_handle=sender.handle,
            recipient_handle=recipient.handle,
            delivery_status=delivery.status,
            hop_count=hop_count,
            woke_recipient=woke,
            wake_decision=decision,
            reply_to=reply_to,
            preview=text[:140],
        )
        self._audit.append(audit)
        if self._audit_listener is not None:
            maybe = self._audit_listener(audit)
            if maybe is not None:
                await maybe
        return delivery

    def _evaluate_and_schedule_wake(
        self,
        *,
        sender: BotProfile,
        recipient: BotProfile,
        message: PeerMessage,
        delivery: PeerDelivery,
        inbox: LocalPeerInbox,
        hop_count: int,
    ) -> tuple[bool, Any]:
        if delivery.status == "refused":
            return False, "refused"
        policy = recipient.wake_policy
        if policy.mode == "disabled":
            return False, "disabled_policy"
        if policy.mode == "manual":
            return False, "manual_policy"
        if hop_count >= policy.max_hops:
            return False, "hop_limit"
        if self._wake_runner is None or self._closed:
            return False, "no_runner"
        if inbox.running or recipient.id in self._waking_bots:
            # Record a pending re-wake so a message arriving after take_inbox() cannot be stranded.
            self._pending_rewake[recipient.id] = (sender.id, message, hop_count)
            return False, "already_running"
        if not self._check_rate_limit(sender.id, recipient):
            return False, "rate_limited"

        self._spawn_wake_task(recipient, message, hop_count)
        return True, "woke"

    def _spawn_wake_task(self, recipient: BotProfile, message: PeerMessage, hop_count: int) -> None:
        self._waking_bots.add(recipient.id)
        task = asyncio.create_task(
            self._run_wake(recipient, message, hop_count),
            name=f"ara-peer-wake-{recipient.handle}-{message.id[:8]}",
        )
        self._wake_tasks.add(task)
        task.add_done_callback(self._wake_tasks.discard)

    async def _run_wake(self, recipient: BotProfile, message: PeerMessage, hop_count: int) -> None:
        runner = self._wake_runner
        try:
            if runner is not None:
                await runner(recipient, message, hop_count)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Auto-wake turn failed for peer bot %s", recipient.handle)
        finally:
            self._waking_bots.discard(recipient.id)
            pending = self._pending_rewake.pop(recipient.id, None)
            if pending is not None and not self._closed and self._wake_runner is not None:
                sender_id, next_msg, next_hop = pending
                fresh = self._registry.get(recipient.id)
                if fresh is not None and fresh.wake_policy.mode == "auto" and next_hop < fresh.wake_policy.max_hops:
                    try:
                        has_unread = bool(await self.inbox_for(fresh).pending())
                    except Exception:
                        has_unread = False
                    if has_unread and self._check_rate_limit(sender_id, fresh):
                        self._spawn_wake_task(fresh, next_msg, next_hop)

    async def take_inbox(self, handle_or_id: str, *, run_id: str) -> list[PeerMessage]:
        bot = self._registry.get(handle_or_id)
        if bot is None:
            return []
        return await self.inbox_for(bot).take(run_id)

    async def acknowledge_inbox(self, handle_or_id: str, *, message_id: str) -> None:
        bot = self._registry.get(handle_or_id)
        if bot is None:
            return
        await self.inbox_for(bot).acknowledge(message_id)

    async def release_inbox(self, handle_or_id: str, *, run_id: str) -> None:
        bot = self._registry.get(handle_or_id)
        if bot is None:
            return
        await self.inbox_for(bot).release(run_id)

    async def wait_for_wakes(self) -> None:
        """Await any currently running background wake tasks (primarily for tests & clean drain)."""
        while self._wake_tasks:
            await asyncio.gather(*list(self._wake_tasks), return_exceptions=True)

    async def close(self) -> None:
        self._closed = True
        self._pending_rewake.clear()
        if self._wake_tasks:
            for task in list(self._wake_tasks):
                task.cancel()
            await asyncio.gather(*list(self._wake_tasks), return_exceptions=True)
            self._wake_tasks.clear()


class _LocalBusConnection(PeerConnection):
    def __init__(self, bus: HubPeerBus, sender: str) -> None:
        self._bus = bus
        self._sender = sender

    async def peers(self) -> Sequence[PeerInfo]:
        return await self._bus.list_peers(self._sender)

    async def send(
        self, recipient: str, text: str, *, key: str, reply_to: str | None = None
    ) -> PeerDelivery:
        return await self._bus.send(
            sender_handle_or_id=self._sender,
            recipient_handle_or_id=recipient,
            text=text,
            key=key,
            reply_to=reply_to,
        )


class RemoteHubPeerClient:
    """Loopback HTTP client (`httpx2`) connecting a child bot worker to the Hub's `HubPeerBus`."""

    def __init__(
        self,
        *,
        base_url: str,
        sender_handle: str,
        peer_token: str,
        auth_token: str | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._sender = sender_handle
        self._headers = {"X-Ara-Hub-Peer-Token": peer_token}
        if auth_token:
            self._headers["Authorization"] = f"Bearer {auth_token}"

    async def _request(self, method: str, path: str, *, json: Any | None = None) -> Any:
        async with create_async_http_client(timeout=15.0) as client:
            resp = await client.request(
                method,
                f"{self._base_url}{path}",
                headers=self._headers,
                json=json,
            )
            if resp.status_code == 404:
                raise LookupError(resp.text or "Peer not found")
            resp.raise_for_status()
            return resp.json() if resp.content else None

    async def peers(self) -> list[PeerInfo]:
        data = await self._request("GET", f"/list?sender={self._sender}")
        return _PEER_INFO_LIST.validate_python(data.get("peers", []))

    async def send(
        self, recipient: str, text: str, *, key: str, reply_to: str | None = None
    ) -> PeerDelivery:
        data = await self._request(
            "POST",
            "/send",
            json={
                "sender": self._sender,
                "recipient": recipient,
                "text": text,
                "key": key,
                "replyTo": reply_to,
            },
        )
        return _PEER_DELIVERY.validate_python(data)

    async def take(self, run_id: str) -> list[PeerMessage]:
        data = await self._request(
            "POST", f"/inbox/{self._sender}/take", json={"runId": run_id}
        )
        return _PEER_MSG_LIST.validate_python(data.get("messages", []))

    async def acknowledge(self, message_id: str) -> None:
        await self._request(
            "POST", f"/inbox/{self._sender}/ack", json={"messageId": message_id}
        )

    async def release(self, run_id: str) -> None:
        await self._request(
            "POST", f"/inbox/{self._sender}/release", json={"runId": run_id}
        )


class RemoteHubPeerConnection(PeerConnection):
    """`PeerConnection` backed by `RemoteHubPeerClient` inside child bot worker processes."""

    def __init__(self, client: RemoteHubPeerClient) -> None:
        self._client = client

    async def peers(self) -> Sequence[PeerInfo]:
        return await self._client.peers()

    async def send(
        self, recipient: str, text: str, *, key: str, reply_to: str | None = None
    ) -> PeerDelivery:
        return await self._client.send(recipient, text, key=key, reply_to=reply_to)


class RemoteHubPeerInbox(PeerInbox):
    """`PeerInbox` backed by `RemoteHubPeerClient` inside child bot worker processes."""

    def __init__(self, client: RemoteHubPeerClient) -> None:
        self._client = client

    async def take(self, run_id: str) -> Sequence[PeerMessage]:
        return await self._client.take(run_id)

    async def acknowledge(self, message_id: str) -> None:
        await self._client.acknowledge(message_id)

    async def release(self, run_id: str) -> None:
        await self._client.release(run_id)
