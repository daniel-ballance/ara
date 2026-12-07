"""HTTP API routes for Ara Users, Bot Profiles, SOUL.md, Routines, Peers, and Slack Bridges."""

from __future__ import annotations

import secrets
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel
from pydantic_ai_harness.peers import PeerDelivery, PeerInfo, PeerMessage
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ara.core.bots.hub_service import BotHubService
from ara.core.bots.models import (
    BotKind,
    BotSlackConfig,
    BotWakePolicy,
    ResolvedIdentity,
    UiPreset,
    UserRole,
    list_bot_templates,
)
from ara.core.http.common import ApiError, ServerContext, api_endpoint, map_errors, parse_json_body
from ara.core.slack.manifest import generate_slack_manifest

_PEER_INFO_LIST = TypeAdapter(list[PeerInfo])
_PEER_MSG_LIST = TypeAdapter(list[PeerMessage])
_PEER_DELIVERY = TypeAdapter(PeerDelivery)


class _ReqModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class UpsertUserRequest(_ReqModel):
    id: str
    display_name: str
    tailscale_login: str | None = None
    slack_user_id: str | None = None
    ui_preset: UiPreset = "consumer"
    role: UserRole = "member"


class CreateBotRequest(_ReqModel):
    handle: str
    display_name: str | None = None
    kind: BotKind | None = None
    template: str | None = None
    owner_user_id: str | None = None
    member_user_ids: list[str] | None = None
    agent: str = "bot"
    model: str | None = None
    reasoning_effort: str | None = None
    color: str | None = None
    avatar: str | None = None
    description: str | None = None
    default_board_id: str | None = None
    soul_markdown: str | None = None
    wake_policy: BotWakePolicy | None = None
    slack: BotSlackConfig | None = None
    peer_handles: list[str] | None = None


class PatchBotRequest(_ReqModel):
    display_name: str | None = None
    owner_user_id: str | None = None
    member_user_ids: list[str] | None = None
    agent: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    color: str | None = None
    avatar: str | None = None
    description: str | None = None
    default_board_id: str | None = None
    wake_policy: BotWakePolicy | None = None
    peer_handles: list[str] | None = None


class PutSoulRequest(_ReqModel):
    markdown: str = ""


class CreateRoutineRequest(_ReqModel):
    name: str
    prompt: str
    cron: str | None = None
    interval_seconds: int | None = Field(default=None, ge=60)
    timezone: str = "UTC"
    enabled: bool = True
    target_thread_id: str = "home"
    post_to_slack_channel: str | None = None


class PatchRoutineRequest(_ReqModel):
    name: str | None = None
    prompt: str | None = None
    cron: str | None = None
    interval_seconds: int | None = Field(default=None, ge=60)
    timezone: str | None = None
    enabled: bool | None = None
    target_thread_id: str | None = None
    post_to_slack_channel: str | None = None


class PeerSendRequest(_ReqModel):
    recipient: str
    text: str
    reply_to: str | None = None
    key: str | None = None


class InternalPeerSendRequest(_ReqModel):
    sender: str
    recipient: str
    text: str
    key: str
    reply_to: str | None = None


class InternalRunIdRequest(_ReqModel):
    run_id: str


class InternalAckRequest(_ReqModel):
    message_id: str


class ConfigureSlackRequest(_ReqModel):
    enabled: bool | None = None
    bot_token: str | None = None
    app_token: str | None = None
    clear_bot_token: bool = False
    clear_app_token: bool = False
    channel_ids: list[str] | None = None
    allowed_slack_user_ids: list[str] | None = None
    dm_enabled: bool | None = None
    flat_dm_timeline: bool | None = None
    allow_channels: bool | None = None
    require_mention_in_channels: bool | None = None
    persona_username: str | None = None
    persona_icon_emoji: str | None = None


def resolve_http_identity(request: Request, service: BotHubService) -> ResolvedIdentity:
    client_host = request.client.host if request.client else None
    return service.users.resolve_request_identity(
        headers=dict(request.headers.items()),
        client_host=client_host,
        trust_tailscale_headers=service.trust_tailscale_headers,
        allow_dev_header=service.allow_dev_user_header,
    )


def _require_admin(identity: ResolvedIdentity) -> None:
    if not identity.is_admin:
        raise ApiError.detail(403, "Admin role is required for this action.")


def _require_bot(request: Request, service: BotHubService) -> tuple[ResolvedIdentity, Any]:
    identity = resolve_http_identity(request, service)
    bot = service.bots.get(request.path_params["bot_id"])
    if bot is None:
        raise ApiError.detail(404, "Bot not found.")
    if not service.bots.can_user_access(identity, bot):
        raise ApiError.detail(403, "You do not have access to this bot.")
    return identity, bot


def _verify_internal_peer_token(request: Request, expected: str) -> None:
    got = request.headers.get("x-ara-hub-peer-token") or ""
    if not got or not secrets.compare_digest(got.encode("utf-8"), expected.encode("utf-8")):
        raise ApiError.detail(401, "Invalid internal peer token.")


def _serialize_bot(bot: Any, service: BotHubService) -> dict[str, Any]:
    data = bot.model_dump(mode="json", by_alias=True)
    data["baseUrl"] = f"/p/{bot.project_id}"
    data["projectId"] = bot.project_id
    data["routineCount"] = len(service.routines.list(bot))
    return data


def _build_internal_peer_routes(service: BotHubService) -> list[Route]:
    @api_endpoint
    async def internal_list(request: Request) -> JSONResponse:
        _verify_internal_peer_token(request, service.internal_peer_token)
        sender = (request.query_params.get("sender") or "").strip()
        peers = await service.peer_bus.list_peers(sender)
        return JSONResponse({"peers": _PEER_INFO_LIST.dump_python(peers, mode="json")})

    @api_endpoint
    async def internal_send(request: Request) -> JSONResponse:
        _verify_internal_peer_token(request, service.internal_peer_token)
        req = await parse_json_body(request, InternalPeerSendRequest)
        with map_errors((LookupError, 404), (ValueError, 400)):
            delivery = await service.peer_bus.send(
                sender_handle_or_id=req.sender,
                recipient_handle_or_id=req.recipient,
                text=req.text,
                key=req.key,
                reply_to=req.reply_to,
            )
        return JSONResponse(_PEER_DELIVERY.dump_python(delivery, mode="json"))

    @api_endpoint
    async def internal_take(request: Request) -> JSONResponse:
        _verify_internal_peer_token(request, service.internal_peer_token)
        req = await parse_json_body(request, InternalRunIdRequest)
        msgs = await service.peer_bus.take_inbox(request.path_params["handle"], run_id=req.run_id)
        return JSONResponse({"messages": _PEER_MSG_LIST.dump_python(msgs, mode="json")})

    @api_endpoint
    async def internal_ack(request: Request) -> JSONResponse:
        _verify_internal_peer_token(request, service.internal_peer_token)
        req = await parse_json_body(request, InternalAckRequest)
        await service.peer_bus.acknowledge_inbox(request.path_params["handle"], message_id=req.message_id)
        return JSONResponse({"ok": True})

    @api_endpoint
    async def internal_release(request: Request) -> JSONResponse:
        _verify_internal_peer_token(request, service.internal_peer_token)
        req = await parse_json_body(request, InternalRunIdRequest)
        await service.peer_bus.release_inbox(request.path_params["handle"], run_id=req.run_id)
        return JSONResponse({"ok": True})

    return [
        Route("/_internal/peers/list", internal_list, methods=["GET"]),
        Route("/_internal/peers/send", internal_send, methods=["POST"]),
        Route("/_internal/peers/inbox/{handle}/take", internal_take, methods=["POST"]),
        Route("/_internal/peers/inbox/{handle}/ack", internal_ack, methods=["POST"]),
        Route("/_internal/peers/inbox/{handle}/release", internal_release, methods=["POST"]),
    ]


def _build_user_and_bot_routes(ctx: ServerContext, service: BotHubService) -> list[Route]:
    @api_endpoint
    async def me_endpoint(request: Request) -> JSONResponse:
        identity = resolve_http_identity(request, service)
        return JSONResponse(
            {
                "identity": identity.model_dump(mode="json", by_alias=True),
                "publicBaseUrl": service.public_base_url,
                "botCount": len(service.bots.visible_bots(identity)),
            }
        )

    @api_endpoint
    async def list_users(request: Request) -> JSONResponse:
        _require_admin(resolve_http_identity(request, service))
        return JSONResponse(
            {"users": [u.model_dump(mode="json", by_alias=True) for u in service.users.list()]}
        )

    @api_endpoint
    async def upsert_user(request: Request) -> JSONResponse:
        _require_admin(resolve_http_identity(request, service))
        req = await parse_json_body(request, UpsertUserRequest)
        with map_errors():
            user = service.users.upsert(
                user_id=req.id, display_name=req.display_name, tailscale_login=req.tailscale_login,
                slack_user_id=req.slack_user_id, ui_preset=req.ui_preset, role=req.role,
            )
        return JSONResponse({"user": user.model_dump(mode="json", by_alias=True)}, status_code=201)

    @api_endpoint
    async def delete_user(request: Request) -> JSONResponse:
        _require_admin(resolve_http_identity(request, service))
        if not service.users.remove(request.path_params["user_id"]):
            raise ApiError.detail(404, "User not found.")
        return JSONResponse({"deleted": True})

    @api_endpoint
    async def templates_endpoint(_request: Request) -> JSONResponse:
        return JSONResponse(
            {"templates": [t.model_dump(mode="json", by_alias=True) for t in list_bot_templates()]}
        )

    @api_endpoint
    async def list_bots(request: Request) -> JSONResponse:
        identity = resolve_http_identity(request, service)
        bots = service.bots.visible_bots(identity)
        return JSONResponse(
            {
                "identity": identity.model_dump(mode="json", by_alias=True),
                "bots": [_serialize_bot(b, service) for b in bots],
            }
        )

    @api_endpoint
    async def create_bot(request: Request) -> JSONResponse:
        _require_admin(resolve_http_identity(request, service))
        req = await parse_json_body(request, CreateBotRequest)
        with map_errors():
            bot = service.bots.create(**req.model_dump())
        return JSONResponse({"bot": _serialize_bot(bot, service)}, status_code=201)

    @api_endpoint
    async def get_bot(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        return JSONResponse(
            {
                "bot": _serialize_bot(bot, service),
                "soul": service.bots.read_soul(bot),
                "routines": [r.model_dump(mode="json", by_alias=True) for r in service.routines.list(bot)],
                "peers": [p.handle for p in service.bots.allowed_peers(bot)],
            }
        )

    @api_endpoint
    async def patch_bot(request: Request) -> JSONResponse:
        identity, bot = _require_bot(request, service)
        _require_admin(identity)
        req = await parse_json_body(request, PatchBotRequest)
        with map_errors():
            updated = service.bots.update(bot.id, **req.model_dump(exclude_none=True))
        return JSONResponse({"bot": _serialize_bot(updated, service)})

    @api_endpoint
    async def delete_bot(request: Request) -> JSONResponse:
        identity, bot = _require_bot(request, service)
        _require_admin(identity)
        service.bots.remove(bot.id)
        if ctx.hub is not None:
            await ctx.hub.stop_worker(bot.project_id)
        return JSONResponse({"deleted": True, "botId": bot.id})

    @api_endpoint
    async def get_soul(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        return JSONResponse({"botId": bot.id, "markdown": service.bots.read_soul(bot)})

    @api_endpoint
    async def put_soul(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        req = await parse_json_body(request, PutSoulRequest)
        service.bots.write_soul(bot, req.markdown)
        return JSONResponse({"ok": True, "botId": bot.id, "markdown": req.markdown})

    return [
        Route("/me", me_endpoint, methods=["GET"]),
        Route("/users", list_users, methods=["GET"]),
        Route("/users", upsert_user, methods=["POST"]),
        Route("/users/{user_id}", delete_user, methods=["DELETE"]),
        Route("/bots/templates", templates_endpoint, methods=["GET"]),
        Route("/bots", list_bots, methods=["GET"]),
        Route("/bots", create_bot, methods=["POST"]),
        Route("/bots/{bot_id}", get_bot, methods=["GET"]),
        Route("/bots/{bot_id}", patch_bot, methods=["PATCH"]),
        Route("/bots/{bot_id}", delete_bot, methods=["DELETE"]),
        Route("/bots/{bot_id}/soul", get_soul, methods=["GET"]),
        Route("/bots/{bot_id}/soul", put_soul, methods=["PUT"]),
    ]


def _build_routine_and_peer_routes(service: BotHubService) -> list[Route]:
    @api_endpoint
    async def list_routines(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        return JSONResponse(
            {"routines": [r.model_dump(mode="json", by_alias=True) for r in service.routines.list(bot)]}
        )

    @api_endpoint
    async def add_routine(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        req = await parse_json_body(request, CreateRoutineRequest)
        with map_errors():
            spec = service.routines.add(bot, **req.model_dump())
        return JSONResponse({"routine": spec.model_dump(mode="json", by_alias=True)}, status_code=201)

    @api_endpoint
    async def patch_routine(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        req = await parse_json_body(request, PatchRoutineRequest)
        with map_errors():
            spec = service.routines.update(
                bot, request.path_params["routine_id"], **req.model_dump(exclude_none=True)
            )
        return JSONResponse({"routine": spec.model_dump(mode="json", by_alias=True)})

    @api_endpoint
    async def delete_routine(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        if not service.routines.remove(bot, request.path_params["routine_id"]):
            raise ApiError.detail(404, "Routine not found.")
        return JSONResponse({"deleted": True})

    @api_endpoint
    async def run_routine(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        with map_errors():
            summary = await service.scheduler.run_now(bot, request.path_params["routine_id"])
        return JSONResponse({"ok": True, "summary": summary})

    @api_endpoint
    async def send_peer(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        req = await parse_json_body(request, PeerSendRequest)
        with map_errors((LookupError, 404), (ValueError, 400)):
            delivery = await service.peer_bus.send(
                sender_handle_or_id=bot.handle,
                recipient_handle_or_id=req.recipient,
                text=req.text,
                key=req.key or f"http-{secrets.token_hex(6)}",
                reply_to=req.reply_to,
            )
        return JSONResponse(_PEER_DELIVERY.dump_python(delivery, mode="json"))

    @api_endpoint
    async def peer_activity(request: Request) -> JSONResponse:
        identity = resolve_http_identity(request, service)
        visible_handles = {b.handle for b in service.bots.visible_bots(identity)}
        raw_limit = int(request.query_params.get("limit", "50"))
        items = [
            a.model_dump(mode="json", by_alias=True)
            for a in service.peer_bus.recent_activity(limit=raw_limit)
            if identity.is_admin or (a.sender_handle in visible_handles and a.recipient_handle in visible_handles)
        ]
        return JSONResponse({"activity": items})

    return [
        Route("/bots/{bot_id}/routines", list_routines, methods=["GET"]),
        Route("/bots/{bot_id}/routines", add_routine, methods=["POST"]),
        Route("/bots/{bot_id}/routines/{routine_id}", patch_routine, methods=["PATCH"]),
        Route("/bots/{bot_id}/routines/{routine_id}", delete_routine, methods=["DELETE"]),
        Route("/bots/{bot_id}/routines/{routine_id}/run", run_routine, methods=["POST"]),
        Route("/bots/{bot_id}/peers/send", send_peer, methods=["POST"]),
        Route("/peers/activity", peer_activity, methods=["GET"]),
    ]


def _build_slack_routes(service: BotHubService) -> list[Route]:
    @api_endpoint
    async def configure_slack(request: Request) -> JSONResponse:
        identity, bot = _require_bot(request, service)
        _require_admin(identity)
        req = await parse_json_body(request, ConfigureSlackRequest)
        if any((req.bot_token, req.app_token, req.clear_bot_token, req.clear_app_token)):
            service.bots.write_slack_secrets(
                bot,
                bot_token=req.bot_token,
                app_token=req.app_token,
                clear_bot_token=req.clear_bot_token,
                clear_app_token=req.clear_app_token,
            )
        slack_patch = req.model_dump(
            exclude={"bot_token", "app_token", "clear_bot_token", "clear_app_token"},
            exclude_none=True,
        )
        updated = service.bots.update(bot.id, slack=bot.slack.model_copy(update=slack_patch))
        return JSONResponse({"bot": _serialize_bot(updated, service)})

    @api_endpoint
    async def slack_manifest(request: Request) -> JSONResponse:
        _identity, bot = _require_bot(request, service)
        return JSONResponse({"manifest": generate_slack_manifest(bot)})

    @api_endpoint
    async def slack_reconnect(request: Request) -> JSONResponse:
        identity, bot = _require_bot(request, service)
        _require_admin(identity)
        with map_errors():
            result = await service.slack.reconnect_bot(bot.id)
        return JSONResponse(result)

    @api_endpoint
    async def slack_status(request: Request) -> JSONResponse:
        identity = resolve_http_identity(request, service)
        visible_ids = {b.id for b in service.bots.visible_bots(identity)}
        rows = [r for r in service.slack.status_snapshot() if identity.is_admin or r["botId"] in visible_ids]
        return JSONResponse({"bridges": rows})

    return [
        Route("/bots/{bot_id}/slack", configure_slack, methods=["PUT"]),
        Route("/bots/{bot_id}/slack/manifest", slack_manifest, methods=["GET"]),
        Route("/bots/{bot_id}/slack/reconnect", slack_reconnect, methods=["POST"]),
        Route("/slack/status", slack_status, methods=["GET"]),
    ]


def build_bot_routes(ctx: ServerContext) -> list[Route]:
    """Return user identity, Bot profile, routine, peer, and Slack management routes."""
    service: BotHubService | None = ctx.bot_service
    if service is None:
        return []
    return [
        *_build_user_and_bot_routes(ctx, service),
        *_build_routine_and_peer_routes(service),
        *_build_slack_routes(service),
        *_build_internal_peer_routes(service),
    ]
