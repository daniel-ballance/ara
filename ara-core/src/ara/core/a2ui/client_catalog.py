"""Client-advertised A2UI v1.0 UI component manifests and dynamic core discovery.

Allows connected interfaces (`ara-web`, `ara-app`, `ara-tui`, or custom AG-UI clients)
to advertise which built-in components they implement, optional rendering fidelity notes,
and declarative schemas for client-owned custom visualizers. `ara-core` keeps core and
action-bearing security primitives immutable while dynamically tailoring progressive
component discovery (`search_ui_components`, `describe_ui_components`) and turn
manifests to the connected interface.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ara.core.a2ui.custom_components import (
    COMPONENT_NAME_RE,
    RESERVED_BUILTIN_LOWER,
    RESERVED_PROP_NAMES,
    CustomUIComponentSpec,
    UIComponentCategory,
)
from ara.core.a2ui.negotiation import NegotiatedCatalogs, negotiate
from ara.core.a2ui_docs import ComponentFidelity

ClientKind = Literal["web", "app", "tui", "other"]

MAX_REGISTERED_CLIENTS = 64
MAX_CLIENT_COMPONENTS = 128
MAX_CLIENT_COMPONENT_SPECS = 64
MAX_CLIENT_FUNCTIONS = 64
MAX_CLIENT_FEATURES = 16
MAX_CLIENT_SCHEMA_BYTES = 32_768
MAX_EXAMPLE_BYTES = 4_096
DEFAULT_CLIENT_TTL_SECONDS = 3_600.0

_ACTIVE_CLIENT_UI_CAPABILITIES: contextvars.ContextVar[ClientUICapabilities | None] = (
    contextvars.ContextVar("ara_active_client_ui_capabilities", default=None)
)


def _clean_text(raw: str, *, limit: int) -> str:
    cleaned = " ".join(str(raw).replace("\r", " ").replace("\n", " ").split())
    return cleaned[:limit]


class ClientComponentSpec(BaseModel):
    """Self-describing component entry advertised by a connected UI client.

    For built-in Ara/A2UI components, `props` MUST be omitted (core schemas and
    security-kernel controls are immutable). Clients supply descriptions,
    examples, search metadata and rendering fidelity. For client-owned
    custom components, `props` declares the JSON Schema for validation and LLM
    discovery.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    name: str
    description: str = ""
    category: UIComponentCategory | None = None
    props: dict[str, dict[str, Any]] | None = None
    required: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    notes: str = ""
    example: dict[str, Any] | None = None
    fidelity: ComponentFidelity = "full"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not COMPONENT_NAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Component name {value!r} must be PascalCase (2-64 chars, [A-Z][A-Za-z0-9_]*)."
            )
        return cleaned

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        return _clean_text(value, limit=300)

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str) -> str:
        return _clean_text(value, limit=600)

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: Sequence[str]) -> tuple[str, ...]:
        seen: list[str] = []
        for kw in value:
            norm = _clean_text(str(kw), limit=40).lower()
            if norm and norm not in seen:
                seen.append(norm)
            if len(seen) >= 16:
                break
        return tuple(seen)

    @field_validator("required")
    @classmethod
    def _validate_required(cls, value: Sequence[str]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(str(k).strip() for k in value if str(k).strip()))

    @field_validator("props")
    @classmethod
    def _validate_props(
        cls, value: dict[str, dict[str, Any]] | None,
    ) -> dict[str, dict[str, Any]] | None:
        if value is None:
            return None
        if len(value) > 32:
            raise ValueError("Client A2UI component may declare at most 32 props.")
        for key, schema in value.items():
            if not key or key in RESERVED_PROP_NAMES:
                raise ValueError(f"Client A2UI component prop name {key!r} is reserved or invalid.")
            if not isinstance(schema, Mapping):
                raise ValueError(f"Prop schema for {key!r} must be a JSON Schema mapping.")
        return value

    @field_validator("example")
    @classmethod
    def _validate_example(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_EXAMPLE_BYTES:
            raise ValueError(f"Component example exceeds {MAX_EXAMPLE_BYTES} bytes.")
        return value

    @model_validator(mode="after")
    def _validate_builtin_boundary(self) -> ClientComponentSpec:
        if self.name.lower() in RESERVED_BUILTIN_LOWER and self.props is not None:
            raise ValueError(
                f"Client cannot override schema props of built-in Ara component {self.name!r}."
            )
        return self

    def to_custom_spec(self, *, client_kind: ClientKind) -> CustomUIComponentSpec | None:
        """Convert a non-builtin client component with declared `props` to `CustomUIComponentSpec`."""
        if self.name.lower() in RESERVED_BUILTIN_LOWER or self.props is None:
            return None
        return CustomUIComponentSpec(
            name=self.name,
            props=self.props,
            required=self.required,
            description=self.description,
            category=self.category or "data",
            keywords=self.keywords,
            notes=self.notes,
            example=self.example,
            extension_name=f"client:{client_kind}",
        )


class ClientUICapabilities(BaseModel):
    """UI component manifest advertised by one connected client."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    client_id: str = Field(alias="clientId", min_length=1, max_length=80)
    client_kind: ClientKind = Field(default="other", alias="clientKind")
    catalog_hash: str | None = Field(default=None, alias="catalogHash", max_length=64)
    renderer_capabilities: dict[str, Any] | None = Field(default=None, alias="a2uiRendererCapabilities")
    # Optional renderer-specific subsets of the active catalogs.
    components: tuple[str, ...] | None = None
    component_specs: tuple[ClientComponentSpec, ...] = Field(default=(), alias="componentSpecs")
    functions: tuple[str, ...] | None = None
    features: dict[str, bool | str | int] = Field(default_factory=dict)

    @field_validator("client_id")
    @classmethod
    def _validate_client_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 80:
            raise ValueError("clientId must be 1-80 non-whitespace characters.")
        return cleaned

    @field_validator("components")
    @classmethod
    def _validate_components(cls, value: Sequence[str] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        seen: dict[str, str] = {}
        for item in value:
            cleaned = str(item).strip()
            if not cleaned or len(cleaned) > 64:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen[key] = cleaned
            if len(seen) > MAX_CLIENT_COMPONENTS:
                raise ValueError(f"At most {MAX_CLIENT_COMPONENTS} components may be advertised.")
        return tuple(seen.values())

    @field_validator("component_specs")
    @classmethod
    def _validate_specs(cls, value: Sequence[ClientComponentSpec]) -> tuple[ClientComponentSpec, ...]:
        if len(value) > MAX_CLIENT_COMPONENT_SPECS:
            raise ValueError(f"At most {MAX_CLIENT_COMPONENT_SPECS} componentSpecs may be advertised.")
        by_lower: dict[str, ClientComponentSpec] = {}
        for spec in value:
            by_lower[spec.name.lower()] = spec
        deduped = tuple(by_lower.values())
        encoded = json.dumps(
            [s.model_dump(mode="json", exclude_none=True) for s in deduped],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(encoded) > MAX_CLIENT_SCHEMA_BYTES:
            raise ValueError(f"componentSpecs payload exceeds {MAX_CLIENT_SCHEMA_BYTES} bytes.")
        return deduped

    @field_validator("functions")
    @classmethod
    def _validate_functions(cls, value: Sequence[str] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        deduped = tuple(dict.fromkeys(str(fn).strip() for fn in value if str(fn).strip()))
        if len(deduped) > MAX_CLIENT_FUNCTIONS:
            raise ValueError(f"At most {MAX_CLIENT_FUNCTIONS} functions may be advertised.")
        return deduped

    @field_validator("features")
    @classmethod
    def _validate_features(cls, value: Mapping[str, Any]) -> dict[str, bool | str | int]:
        if len(value) > MAX_CLIENT_FEATURES:
            raise ValueError(f"At most {MAX_CLIENT_FEATURES} feature flags may be advertised.")
        out: dict[str, bool | str | int] = {}
        for raw_key, raw_val in value.items():
            key = str(raw_key).strip()[:48]
            if not key:
                continue
            if isinstance(raw_val, int):
                out[key] = raw_val
            elif isinstance(raw_val, str):
                out[key] = _clean_text(raw_val, limit=80)
            else:
                raise ValueError(f"Feature {key!r} must be a bool, int, or string.")
        return out

    @cached_property
    def negotiated(self) -> NegotiatedCatalogs | None:
        return negotiate(self) if self.renderer_capabilities is not None else None

    @model_validator(mode="after")
    def _resolve_catalogs(self) -> ClientUICapabilities:
        # Fail registration before replacing a working lease. Reuse the result across turns.
        _ = self.negotiated
        return self

    def fingerprint(self) -> str:
        payload = {
            "clientKind": self.client_kind,
            "a2uiRendererCapabilities": self.renderer_capabilities,
            "components": sorted(self.components, key=str.lower) if self.components is not None else None,
            "componentSpecs": [
                s.model_dump(mode="json", exclude_none=True)
                for s in sorted(self.component_specs, key=lambda item: item.name.lower())
            ],
            "functions": sorted(self.functions) if self.functions is not None else None,
            "features": dict(sorted(self.features.items())),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]

    def has_component_filter(self) -> bool:
        return self.negotiated is not None or self.components is not None or bool(self.component_specs)

    def supported_names_lower(self) -> frozenset[str]:
        names = {c.lower() for c in self.components or ()} | set(self.specs_by_lower())
        active = self.negotiated
        if active is not None:
            from ara.core.protocol import ARA_CATALOG_ID

            available = {name.lower() for catalog in active.catalogs for name in catalog.components}
            if self.components is None:
                names.update(available)
            if ARA_CATALOG_ID in active.ids:
                from ara.core.a2ui.custom_components import current_custom_ui_components

                available.update(name.lower() for name in self.custom_component_specs())
                available.update(name.lower() for name in current_custom_ui_components())
            names.intersection_update(available)
            names.update(name.lower() for name in active.inline_specs)
        return frozenset(names)

    def available_functions(self) -> tuple[str, ...] | None:
        if self.negotiated is None:
            return self.functions
        supported = dict.fromkeys(name for c in self.negotiated.catalogs for name in c.functions)
        return tuple(name for name in supported if self.functions is None or name in self.functions)

    def custom_names(self) -> list[str]:
        names = set(self.custom_component_specs())
        if self.negotiated:
            names.update(self.negotiated.inline_specs)
        return sorted(names)

    def specs_by_lower(self) -> dict[str, ClientComponentSpec]:
        return {spec.name.lower(): spec for spec in self.component_specs}

    def custom_component_specs(self) -> dict[str, CustomUIComponentSpec]:
        out: dict[str, CustomUIComponentSpec] = {}
        for spec in self.component_specs:
            converted = spec.to_custom_spec(client_kind=self.client_kind)
            if converted is not None:
                out[converted.name] = converted
        return out

    def summary_wire(self) -> dict[str, Any]:
        custom_names = self.custom_names()
        degraded = sorted(s.name for s in self.component_specs if s.fidelity == "degraded")
        return {
            "clientId": self.client_id,
            "clientKind": self.client_kind,
            "catalogHash": self.catalog_hash or self.fingerprint(),
            **({"activeCatalogIds": list(self.negotiated.ids)} if self.negotiated else {}),
            "componentCount": len(self.supported_names_lower()),
            "customComponents": custom_names,
            "degradedComponents": degraded,
            "features": dict(self.features),
        }


@dataclass(slots=True)
class _CapabilityLease:
    capabilities: ClientUICapabilities
    updated_at: float


class ClientCapabilityRegistry:
    """Bounded LRU registry of connected UI clients' advertised component manifests."""

    def __init__(
        self,
        *,
        max_clients: int = MAX_REGISTERED_CLIENTS,
        ttl: float = DEFAULT_CLIENT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_clients <= 0 or ttl <= 0:
            raise ValueError("ClientCapabilityRegistry max_clients and ttl must be positive.")
        self._max_clients = max_clients
        self._ttl = ttl
        self._clock = clock
        self._clients: OrderedDict[str, _CapabilityLease] = OrderedDict()

    def _expire(self, now: float) -> None:
        while self._clients and next(iter(self._clients.values())).updated_at + self._ttl <= now:
            self._clients.popitem(last=False)

    def register(self, capabilities: ClientUICapabilities) -> ClientUICapabilities:
        now = self._clock()
        self._expire(now)
        stamped = (
            capabilities
            if capabilities.catalog_hash
            else capabilities.model_copy(update={"catalog_hash": capabilities.fingerprint()})
        )
        self._clients.pop(stamped.client_id, None)
        self._clients[stamped.client_id] = _CapabilityLease(stamped, now)
        while len(self._clients) > self._max_clients:
            self._clients.popitem(last=False)
        return stamped

    def get(self, client_id: str | None) -> ClientUICapabilities | None:
        if not client_id:
            return None
        now = self._clock()
        self._expire(now)
        lease = self._clients.get(client_id)
        if lease is None:
            return None
        lease.updated_at = now
        self._clients.move_to_end(client_id)
        return lease.capabilities

    def unregister(self, client_id: str) -> bool:
        self._expire(self._clock())
        return self._clients.pop(client_id, None) is not None

    def list_clients(self) -> list[ClientUICapabilities]:
        self._expire(self._clock())
        return [lease.capabilities for lease in self._clients.values()]

    def all_custom_component_specs(self) -> dict[str, CustomUIComponentSpec]:
        """Return union of custom component specs across active registered clients."""
        self._expire(self._clock())
        out: dict[str, CustomUIComponentSpec] = {}
        for lease in self._clients.values():
            out.update(lease.capabilities.custom_component_specs())
        return out

    def clear(self) -> None:
        self._clients.clear()

    def resolve_for_turn(
        self,
        client_id: str | None = None,
        *,
        peer_client_ids: Sequence[str] = (),
    ) -> ClientUICapabilities | None:
        """Resolve the active client manifest for a turn (explicit `client_id` or unanimous peers)."""
        if client_id:
            return self.get(client_id)
        now = self._clock()
        self._expire(now)
        matched = [
            lease.capabilities
            for pid in peer_client_ids
            if (lease := self._clients.get(pid)) is not None
        ]
        if not matched:
            return None
        first_fp = matched[0].fingerprint()
        if all(item.fingerprint() == first_fp for item in matched[1:]):
            return matched[0]
        return None


def current_client_ui_capabilities() -> ClientUICapabilities | None:
    """Return the active connected UI client capabilities bound to the current execution context."""
    return _ACTIVE_CLIENT_UI_CAPABILITIES.get()


@contextmanager
def active_client_ui_capabilities(
    capabilities: ClientUICapabilities | None,
) -> Generator[None]:
    """Bind connected client UI capabilities for dynamic catalog discovery and validation."""
    token = _ACTIVE_CLIENT_UI_CAPABILITIES.set(capabilities)
    try:
        yield
    finally:
        _ACTIVE_CLIENT_UI_CAPABILITIES.reset(token)


def iter_function_calls(value: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        if isinstance(name := value.get("@call"), str):
            yield name
        for child in value.values():
            yield from iter_function_calls(child)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_function_calls(item)


def unsupported_client_features(components: Sequence[Mapping[str, Any]] | None) -> str | None:
    """Check new model-authored components only. Stored surfaces can outlive their renderer."""
    caps = current_client_ui_capabilities()
    if caps is None or not components:
        return None
    missing: list[str] = []
    if caps.has_component_filter():
        supported = caps.supported_names_lower()
        unknown = {
            name for component in components
            if isinstance(name := component.get("component"), str) and name.lower() not in supported
        }
        if unknown:
            missing.append(f"components {', '.join(sorted(unknown))}")
    if (functions := caps.available_functions()) is not None:
        calls = set(iter_function_calls(components)) - set(functions)
        if calls:
            missing.append(f"functions {', '.join(sorted(calls))}")
    if not missing:
        return None
    return f"The connected {caps.client_kind} renderer does not support {' or '.join(missing)}. Use search_ui_components to find alternatives."


def format_client_ui_manifest(
    capabilities: ClientUICapabilities | None,
    *,
    builtin_names: Sequence[str],
    plugin_components: Mapping[str, CustomUIComponentSpec] | None = None,
) -> str:
    """Format a compact dynamic manifest note describing the connected UI's capabilities."""
    if capabilities is None:
        return ""
    supported_lower = capabilities.supported_names_lower()
    has_filter = capabilities.has_component_filter()

    feature_bits = [
        f"{k}={str(v).lower() if isinstance(v, bool) else v}"
        for k, v in sorted(capabilities.features.items())
        if v is False or isinstance(v, str)
    ]
    header = f"Connected UI: {capabilities.client_kind}"
    if feature_bits:
        header += f" ({', '.join(feature_bits)})"

    lines = [f"[{header}]"]
    custom_names = capabilities.custom_names()
    if has_filter:
        available = [name for name in builtin_names if name.lower() in supported_lower and name not in custom_names]
        lines.append(f"Available built-ins: {', '.join(available) or 'none'}.")
    if (offered := capabilities.available_functions()) is not None:
        from ara.core.a2ui_catalog import get_ara_catalog

        # A renderer can advertise a subset. Only offer calls the catalog can validate.
        functions = get_ara_catalog(client_capabilities=capabilities).functions
        available_calls = [name for name in functions if name in offered]
        lines.append(f"Available @call functions: {', '.join(available_calls) or 'none'}.")

    degraded = sorted(
        spec.name
        for spec in capabilities.component_specs
        if spec.fidelity == "degraded" and (not has_filter or spec.name.lower() in supported_lower)
    )
    if degraded:
        lines.append(
            f"Degraded on this client (check `describe_ui_components` for notes): {', '.join(degraded)}."
        )

    if plugin_components:
        for name in sorted(plugin_components):
            if name not in custom_names and (not has_filter or name.lower() in supported_lower):
                custom_names.append(name)
    if custom_names:
        preview = ", ".join(custom_names[:12])
        extra = f" (+{len(custom_names) - 12} more)" if len(custom_names) > 12 else ""
        lines.append(
            f"Client-supported custom UI components ({len(custom_names)}): {preview}{extra}. "
            "Use `describe_ui_components([...])` for exact props."
        )
    return "\n".join(lines)
