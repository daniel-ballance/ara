"""Exercise the Laminar logs command without starting containers."""

import os
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "laminar-docker.sh"


@pytest.mark.parametrize(("arguments", "expected"), [
    ([], ["app-server", "frontend"]),
    (["--no-color", "frontend", "app-server"], ["--no-color", "frontend", "app-server"]),
])
def test_laminar_logs_preserves_compose_arguments(tmp_path, arguments, expected):
    docker = tmp_path / "docker"
    docker.write_text('#!/usr/bin/env bash\nif [ "$2" != version ]; then printf "%s\\n" "$@"; fi\n')
    docker.chmod(0o700)
    env_file = tmp_path / "laminar.env"
    env_file.touch()
    result = subprocess.run(
        ["bash", str(_SCRIPT), "logs", *arguments],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "ARA_LAMINAR_ENV_FILE": str(env_file)},
        check=True, capture_output=True, text=True,
    )
    assert result.stdout.splitlines()[-(len(expected) + 3):] == ["logs", "-f", "--tail=100", *expected]
