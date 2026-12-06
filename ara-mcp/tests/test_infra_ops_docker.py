"""Exercise the infra-ops Docker lab helper script without starting containers."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "infra-ops-docker.sh"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ([], ["netbox", "kestra"]),
        (["--no-color", "kestra"], ["--no-color", "kestra"]),
    ],
)
def test_infra_ops_logs_preserves_compose_arguments(tmp_path: Path, arguments: list[str], expected: list[str]) -> None:
    docker = tmp_path / "docker"
    docker.write_text('#!/usr/bin/env bash\nif [ "$2" != version ]; then printf "%s\\n" "$@"; fi\n', encoding="utf-8")
    docker.chmod(0o700)
    env_file = tmp_path / "infra-ops.env"
    env_file.touch()
    result = subprocess.run(
        ["bash", str(_SCRIPT), "logs", *arguments],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "ARA_INFRA_OPS_ENV_FILE": str(env_file)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.splitlines()[-(len(expected) + 3) :] == ["logs", "-f", "--tail=100", *expected]


def test_infra_ops_up_generates_0600_secrets_and_non_colliding_ports(tmp_path: Path) -> None:
    docker = tmp_path / "docker"
    docker.write_text('#!/usr/bin/env bash\nif [ "$2" != version ]; then printf "%s\\n" "$@"; fi\n', encoding="utf-8")
    docker.chmod(0o700)
    env_file = tmp_path / "infra-ops.env"
    subprocess.run(
        ["bash", str(_SCRIPT), "up"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "ARA_INFRA_OPS_ENV_FILE": str(env_file)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert env_file.is_file()
    mode = stat.S_IMODE(env_file.stat().st_mode)
    assert mode == 0o600
    env_map = dict(
        line.split("=", 1)
        for line in env_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#") and "=" in line
    )
    assert env_map["NETBOX_HOST_PORT"] == "8080"
    assert env_map["KESTRA_HOST_PORT"] == "8081"
    assert len(env_map["NETBOX_API_TOKEN"]) == 40
    assert "@" in env_map["KESTRA_USERNAME"]
