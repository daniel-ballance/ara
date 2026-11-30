"""Shared private credential storage for Ara's subscription providers.

Stores JSON credential payloads in the OS keyring (service `ara`) when a usable
keyring backend is available, falling back automatically to owner-only (`0600`)
JSON files under `$XDG_CONFIG_HOME/ara/` (or `~/.config/ara/`) for headless
Linux/SSH/container environments where no keyring daemon is running.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from ara.settings import get_settings

_SERVICE = "ara"
_logger = logging.getLogger(__name__)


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


def _keyring_get(account: str) -> str | None:
    """Read from OS keyring, returning `None` if keyring is unavailable or empty."""
    try:
        import keyring
        from keyring.errors import KeyringError

        return keyring.get_password(_SERVICE, account)
    except (ImportError, KeyringError, RuntimeError):
        return None


def _keyring_set(account: str, value: str) -> bool:
    """Write to OS keyring; return False when no usable keyring backend exists."""
    try:
        import keyring
        from keyring.errors import KeyringError

        keyring.set_password(_SERVICE, account, value)
        return True
    except (ImportError, KeyringError, RuntimeError) as exc:
        _logger.debug("OS keyring unavailable for %s (%s); falling back to 0600 file.", account, exc)
        return False


def _keyring_delete(account: str) -> None:
    """Best-effort delete from OS keyring."""
    try:
        import keyring
        from keyring.errors import KeyringError

        keyring.delete_password(_SERVICE, account)
    except (ImportError, KeyringError, RuntimeError):
        pass


class JsonCredentialStore:
    """Persist small JSON credential dictionaries keyed by account (`x`, `x@work`, ...)."""

    def __init__(self, *, fallback_dir: Path | None = None, use_keyring: bool = True) -> None:
        self._fallback_dir = fallback_dir
        self._use_keyring = use_keyring

    def _path(self, account: str) -> Path:
        if self._fallback_dir is not None:
            safe = account.replace("/", "%2F")
            return self._fallback_dir / f"credentials-{safe}.json"
        return credentials_path(account)

    def load_json(self, account: str) -> dict[str, Any] | None:
        """Load stored JSON for `account`, checking keyring first and then the private file."""
        raw: str | None = None
        if self._use_keyring:
            raw = _keyring_get(account)
        if raw is None:
            path = self._path(account)
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
        if not raw:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None

    def save_json(self, account: str, data: dict[str, Any]) -> None:
        """Persist `data` to the OS keyring, falling back to a `0600` file if unavailable."""
        payload = json.dumps(data, indent=2)
        if self._use_keyring and _keyring_set(account, payload):
            # Remove any stale plaintext fallback file once saved in the keyring.
            self._path(account).unlink(missing_ok=True)
            return
        _write_private(self._path(account), payload)

    def delete(self, account: str) -> None:
        """Remove stored credentials for `account` from both keyring and fallback file."""
        if self._use_keyring:
            _keyring_delete(account)
        self._path(account).unlink(missing_ok=True)

    def has(self, account: str) -> bool:
        """Return True if credentials exist for `account`."""
        return self.load_json(account) is not None
