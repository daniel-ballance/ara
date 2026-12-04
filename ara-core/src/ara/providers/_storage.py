"""Shared private credential storage for Ara's subscription providers.

Stores JSON credential payloads in the OS keyring (service `ara`) when a usable
keyring backend is available, falling back automatically to owner-only (`0600`)
JSON files under `$XDG_CONFIG_HOME/ara/` (or `~/.config/ara/`) for headless
Linux/SSH/container environments where no keyring daemon is running.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, TypeVar

from pydantic import TypeAdapter
from pydantic_core import from_json, to_json

from ara.settings import get_settings

_SERVICE = "ara"
_logger = logging.getLogger(__name__)
_T = TypeVar("_T")


def config_dir() -> Path:
    """Return Ara's per-user configuration directory (via `AraSettings`)."""
    return get_settings().resolved_config_dir


def credentials_path(account: str) -> Path:
    """Private JSON fallback path for `account` (e.g. `x` or `x@work`)."""
    safe = account.replace("/", "%2F")
    return config_dir() / f"credentials-{safe}.json"


def _write_private(path: Path, text: str) -> None:
    """Write `text` to `path` with `0600` permissions (owner read/write only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create/replace atomically with mode 0600 so secrets are never world-readable.
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)


def _load_keyring() -> tuple[Any, type[Exception]] | None:
    """Lazily import `keyring` and `KeyringError`, returning `None` if unavailable."""
    try:
        import keyring
        from keyring.errors import KeyringError
    except ImportError:
        return None
    return keyring, KeyringError


def _keyring_get(account: str) -> str | None:
    """Read from OS keyring, returning `None` if keyring is unavailable or empty."""
    loaded = _load_keyring()
    if loaded is None:
        return None
    keyring, keyring_error = loaded
    try:
        return keyring.get_password(_SERVICE, account)
    except (ImportError, keyring_error, RuntimeError):
        return None


def _keyring_set(account: str, value: str) -> bool:
    """Write to OS keyring; return False when no usable keyring backend exists."""
    loaded = _load_keyring()
    if loaded is None:
        _logger.debug(
            "OS keyring unavailable for %s (keyring not installed); falling back to 0600 file.",
            account,
        )
        return False
    keyring, keyring_error = loaded
    try:
        keyring.set_password(_SERVICE, account, value)
        return True
    except (ImportError, keyring_error, RuntimeError) as exc:
        _logger.debug("OS keyring unavailable for %s (%s); falling back to 0600 file.", account, exc)
        return False


def _keyring_delete(account: str) -> None:
    """Best-effort delete from OS keyring."""
    loaded = _load_keyring()
    if loaded is None:
        return
    keyring, keyring_error = loaded
    try:
        keyring.delete_password(_SERVICE, account)
    except (ImportError, keyring_error, RuntimeError):
        pass


class JsonCredentialStore:
    """Persist small JSON credential payloads keyed by account (`x`, `x@work`, ...)."""

    def __init__(self, *, fallback_dir: Path | None = None, use_keyring: bool = True) -> None:
        self._fallback_dir = fallback_dir
        self._use_keyring = use_keyring

    def _path(self, account: str) -> Path:
        if self._fallback_dir is not None:
            safe = account.replace("/", "%2F")
            return self._fallback_dir / f"credentials-{safe}.json"
        return credentials_path(account)

    def load_raw(self, account: str) -> str | None:
        """Load raw stored text for `account`, checking keyring first then the private file."""
        raw: str | None = None
        if self._use_keyring:
            raw = _keyring_get(account)
        if raw is None:
            path = self._path(account)
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
        return raw or None

    def save_raw(self, account: str, payload: str) -> None:
        """Persist raw `payload` to the OS keyring, falling back to a `0600` file if unavailable."""
        if self._use_keyring and _keyring_set(account, payload):
            # Remove any stale plaintext fallback file once saved in the keyring.
            self._path(account).unlink(missing_ok=True)
            return
        _write_private(self._path(account), payload)

    def load_model(self, account: str, adapter: TypeAdapter[_T]) -> _T | None:
        """Load and validate a Pydantic-typed credential payload for `account`."""
        raw = self.load_raw(account)
        if raw is None:
            return None
        return adapter.validate_json(raw)

    def save_model(self, account: str, value: _T, adapter: TypeAdapter[_T]) -> None:
        """Serialize a Pydantic-typed credential payload and persist it securely."""
        payload = adapter.dump_json(value, indent=2).decode("utf-8")
        self.save_raw(account, payload)

    def load_json(self, account: str) -> dict[str, Any] | None:
        """Load stored JSON dict for `account`, checking keyring first and then the private file."""
        raw = self.load_raw(account)
        if raw is None:
            return None
        data = from_json(raw)
        return data if isinstance(data, dict) else None

    def save_json(self, account: str, data: dict[str, Any]) -> None:
        """Persist `data` to the OS keyring, falling back to a `0600` file if unavailable."""
        self.save_raw(account, to_json(data, indent=2).decode("utf-8"))

    def delete(self, account: str) -> None:
        """Remove stored credentials for `account` from both keyring and fallback file."""
        if self._use_keyring:
            _keyring_delete(account)
        self._path(account).unlink(missing_ok=True)

    def has(self, account: str) -> bool:
        """Return True if credentials exist for `account`."""
        return self.load_json(account) is not None
