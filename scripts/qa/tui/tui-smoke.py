#!/usr/bin/env python3
"""Deterministic zero-LLM Ara TUI smoke gate (Stage 3 of polish-gate.sh or standalone).

Checks:
  1. TUI launches cleanly in explicit `--chat` mode against `ara serve` and renders a
     ready composer without traceback.
  2. With a populated draft + sentinel `$VISUAL`, pressing `Ctrl+G` opens Canvas
     (Canvas-only header markers appear) with 0 external editor invocations, and a
     second `Ctrl+G` closes Canvas (Canvas-only header markers disappear) while
     preserving the draft.
  3. Pressing `Ctrl+X e` invokes the sentinel `$VISUAL` exactly once and round-trips the draft.
  4. Pressing `Ctrl+Q` does NOT quit Ara (process & alternate screen stay alive).
  5. On Tier A2 (or `--local-omarchy-fixture`), runs the Omarchy `-T root` detector
     (`Alt+Enter` splits disposable pane) and confirms Ara shortcuts survive Omarchy's real
     `~/.config/tmux/tmux.conf` without accidental pane splits.
  6. When Tier A1 (`--tier a1`) is requested and an isolated Cua seat is available,
     runs an actual Cua Ghostty launch + input + PNG capture check (never relabeling
     an A2 SSH tmux run as `a1+a2`).
  7. Cleanly exits and tears down ONLY run-owned resources; preserves evidence on failure
     and prints a structured JSON scorecard.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
OMARCHY_HOST_SH = SCRIPT_DIR / "omarchy-host.sh"
OMARCHY_TMUX_PY = SCRIPT_DIR / "omarchy-tmux.py"
OMARCHY_CUA_SH = SCRIPT_DIR / "omarchy-cua.sh"
DEFAULT_HOST = os.environ.get("ARA_QA_OMARCHY_HOST", "100.81.54.68")
SSH_OPTS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=8")

CANVAS_TAB_RE = re.compile(r"\[[^\]\n]+\(\d+\)\]")
CANVAS_STATUS_RE = re.compile(r"follow:\s*(?:on|off)\s*·")


def _repo_root() -> Path:
    res = subprocess.run(
        ["git", "-C", str(SCRIPT_DIR), "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip())
    return SCRIPT_DIR.parents[3]


def _check_server_health(url: str, token: str) -> dict[str, Any]:
    req = urllib.request.Request(f"{url.rstrip('/')}/health")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _run_json_cmd(cmd: list[str], *, env: dict[str, str] | None = None) -> tuple[int, dict[str, Any], str]:
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False, env=env)
    try:
        parsed = json.loads(res.stdout) if res.stdout.strip() else {}
    except json.JSONDecodeError:
        parsed = {"raw_stdout": res.stdout.strip()}
    return res.returncode, parsed, res.stderr.strip()


def _canvas_header_markers(screen: str) -> list[str]:
    """Return Canvas-only header/pane markers currently visible on screen."""
    markers: list[str] = []
    if m := CANVAS_TAB_RE.search(screen):
        markers.append(f"tab:{m.group(0)}")
    if m := CANVAS_STATUS_RE.search(screen):
        markers.append(f"status:{m.group(0).strip()}")
    if "Canvas is empty." in screen:
        markers.append("empty-state")
    if "Canvas:" in screen:
        markers.append("header:Canvas:")
    return markers


def _create_sentinel(
    mode: str, host: str, run_dir: Path, smoke_id: str, token: str,
) -> tuple[str, str, str | None, str | None]:
    """Create sentinel $VISUAL script, invocation log, and optional 0600 token env file."""
    if mode == "ssh":
        rdir = f"/tmp/ara-qa-smoke-{smoke_id}"
        rscript = f"{rdir}/sentinel-visual.sh"
        rlog = f"{rdir}/sentinel-invocations.log"
        renv = f"{rdir}/env.sh" if token else None
        script = (
            "set -euo pipefail\n"
            "RDIR=\"$1\"; RSCRIPT=\"$2\"; RLOG=\"$3\"; RENV=\"$4\"\n"
            "TOKEN_VAL=\"${ARA_REMOTE_SECRET:-}\"; unset ARA_REMOTE_SECRET\n"
            "mkdir -p -m 0700 \"$RDIR\"\n"
            "umask 077\n"
            "{\n"
            "  printf '#!/usr/bin/env bash\\n'\n"
            "  printf 'echo \"$(date +%%s)\" >> %q\\n' \"$RLOG\"\n"
            "  printf 'if [ -n \"${1:-}\" ] && [ -f \"$1\" ]; then\\n'\n"
            "  printf '  printf \" [edited-by-sentinel]\" >> \"$1\"\\n'\n"
            "  printf 'fi\\n'\n"
            "  printf 'exit 0\\n'\n"
            "} > \"$RSCRIPT\"\n"
            "chmod 0700 \"$RSCRIPT\"\n"
            "if [ -n \"$RENV\" ] && [ -n \"$TOKEN_VAL\" ]; then\n"
            "  printf 'export ARA_TUI_TOKEN=%q\\n' \"$TOKEN_VAL\" > \"$RENV\"\n"
            "  chmod 0600 \"$RENV\"\n"
            "fi\n"
        )
        payload = json.dumps({
            "secret": token,
            "script": script,
            "args": [rdir, rscript, rlog, renv or ""],
        }).encode("utf-8")
        remote_py = (
            'python3 -c "import json,os,subprocess,sys; p=json.load(sys.stdin); '
            'env=dict(os.environ, ARA_REMOTE_SECRET=p[\\"secret\\"]); '
            'r=subprocess.run([\\"bash\\",\\"-s\\",\\"--\\",*p[\\"args\\"]], '
            'input=p[\\"script\\"].encode(), env=env); sys.exit(r.returncode)"'
        )
        subprocess.run(
            ["ssh", *SSH_OPTS, host, remote_py],
            input=payload, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        return rscript, rlog, rdir, renv

    ldir = run_dir / "smoke"
    ldir.mkdir(parents=True, exist_ok=True)
    lscript = ldir / "sentinel-visual.sh"
    llog = ldir / "sentinel-invocations.log"
    lscript.write_text(
        "#!/usr/bin/env bash\n"
        f"echo \"$(date +%s)\" >> {shlex.quote(str(llog))}\n"
        "if [ -n \"${1:-}\" ] && [ -f \"$1\" ]; then\n"
        "  printf ' [edited-by-sentinel]' >> \"$1\"\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    lscript.chmod(0o755)
    lenv: str | None = None
    if token:
        lenv_path = ldir / "env.sh"
        lenv_path.write_text(f"export ARA_TUI_TOKEN={shlex.quote(token)}\n", encoding="utf-8")
        lenv_path.chmod(0o600)
        lenv = str(lenv_path)
    return str(lscript), str(llog), None, lenv


def _sentinel_count(mode: str, host: str, log_path: str) -> int:
    if mode == "ssh":
        remote_cmd = f"bash -s -- {shlex.quote(log_path)}"
        res = subprocess.run(
            ["ssh", *SSH_OPTS, host, remote_cmd],
            input=b'[ -f "$1" ] && wc -l < "$1" || echo 0\n',
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        txt = res.stdout.decode("utf-8", errors="replace").strip()
        return int(txt) if txt.isdigit() else 0
    p = Path(log_path)
    if not p.is_file():
        return 0
    return len([ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()])


def _register_remote_temp_dir(run_dir: Path, host: str, rdir: str) -> None:
    mpath = run_dir / "omarchy-manifest.json"
    data: dict[str, Any] = {}
    if mpath.is_file():
        try:
            data = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data.setdefault("version", 1)
    data["run_dir"] = str(run_dir)
    data.setdefault("local_sockets", [])
    data.setdefault("remote_sockets", [])
    data.setdefault("local_sessions", [])
    data.setdefault("remote_sessions", [])
    data.setdefault("attach_daemons", [])
    data.setdefault("cua_windows", [])
    data.setdefault("remote_temp_dirs", [])
    entry = {"host": host, "path": rdir}
    if entry not in data["remote_temp_dirs"]:
        data["remote_temp_dirs"].append(entry)
    fd, tmp = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=str(run_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, mpath)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _tmux_call(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(OMARCHY_TMUX_PY), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=check,
    )


def _capture_screen(run_dir: Path, name: str, label: str) -> str:
    res = _tmux_call("shot", str(run_dir), name, label, check=False)
    return res.stdout


def _exit_status(run_dir: Path, name: str) -> dict[str, Any]:
    res = _tmux_call("exit-status", str(run_dir), name, check=False)
    try:
        return json.loads(res.stdout) if res.stdout.strip() else {}
    except json.JSONDecodeError:
        return {}


def _run_tier_a1_cua_check(
    run_dir: Path, host: str, remote_url: str, token: str,
) -> dict[str, Any]:
    """Execute a real Tier A1 Cua Driver + Ghostty headless-output launch, input, and PNG capture check."""
    win_name = "smoke-a1"
    env = dict(os.environ)
    if token:
        env["ARA_QA_TOKEN"] = token
    detail: dict[str, Any] = {
        "ok": False,
        "started": False,
        "input_sent": False,
        "capture_ok": False,
        "frame_changed": False,
    }
    try:
        rc_start, start_json, start_err = _run_json_cmd(
            [
                str(OMARCHY_CUA_SH), "--host", host, "start",
                str(run_dir), win_name, "--mode", "tmux", "--url", remote_url, "--chat",
            ],
            env=env,
        )
        detail["start"] = start_json if start_json else start_err
        if rc_start != 0 or start_json.get("status") != "started" or not start_json.get("address"):
            detail["error"] = start_err or start_json.get("reason") or "Tier A1 Cua Ghostty failed to start"
            return detail
        detail["started"] = True
        detail["input_method"] = start_json.get("input_method")
        detail["capture_method"] = start_json.get("capture_method")
        time.sleep(0.6)

        # Capture baseline Ghostty compositor frame before input.
        r_shot0 = subprocess.run(
            [str(OMARCHY_CUA_SH), "--host", host, "shot", str(run_dir), win_name, "01-ghostty-ready"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )
        shot0_path = Path(r_shot0.stdout.strip().splitlines()[-1]) if r_shot0.stdout.strip() else None
        raw0 = shot0_path.read_bytes() if (r_shot0.returncode == 0 and shot0_path and shot0_path.is_file()) else b""
        png0_valid = raw0.startswith(b"\x89PNG\r\n\x1a\n") and len(raw0) > 500
        detail["ready_capture_path"] = str(shot0_path) if shot0_path else None
        detail["ready_capture_bytes"] = len(raw0)
        if not png0_valid:
            detail["error"] = f"Tier A1 baseline Ghostty capture failed: {r_shot0.stderr.strip()}"
            return detail

        r_type = subprocess.run(
            [str(OMARCHY_CUA_SH), "--host", host, "type", str(run_dir), win_name, "ara-a1-smoke"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )
        r_keys_open = subprocess.run(
            [str(OMARCHY_CUA_SH), "--host", host, "keys", str(run_dir), win_name, "ctrl+g"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )
        if r_type.returncode != 0 or r_keys_open.returncode != 0:
            detail["error"] = f"Tier A1 input failed: type={r_type.stderr.strip()} keys={r_keys_open.stderr.strip()}"
            return detail
        detail["input_sent"] = True
        time.sleep(0.8)

        # Capture Ghostty compositor frame after typing + opening Canvas with Ctrl+G.
        r_shot1 = subprocess.run(
            [str(OMARCHY_CUA_SH), "--host", host, "shot", str(run_dir), win_name, "02-ghostty-canvas"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )
        shot1_path = Path(r_shot1.stdout.strip().splitlines()[-1]) if r_shot1.stdout.strip() else None
        raw1 = shot1_path.read_bytes() if (r_shot1.returncode == 0 and shot1_path and shot1_path.is_file()) else b""
        png1_valid = raw1.startswith(b"\x89PNG\r\n\x1a\n") and len(raw1) > 500
        detail["capture_path"] = str(shot1_path) if shot1_path else None
        detail["capture_bytes"] = len(raw1)
        detail["capture_ok"] = png0_valid and png1_valid
        detail["frame_changed"] = png0_valid and png1_valid and (raw0 != raw1)

        # Close Canvas cleanly inside Ghostty.
        subprocess.run(
            [str(OMARCHY_CUA_SH), "--host", host, "keys", str(run_dir), win_name, "ctrl+g"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )

        if not detail["capture_ok"]:
            detail["error"] = f"Tier A1 Cua capture failed or invalid PNG: {r_shot1.stderr.strip()}"
            return detail
        if not detail["frame_changed"]:
            detail["error"] = "Tier A1 Ghostty PNG frame did not change after typing + Ctrl+G"
            return detail

        detail["ok"] = True
        return detail
    finally:
        subprocess.run(
            [str(OMARCHY_CUA_SH), "--host", host, "stop", str(run_dir), win_name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )


def _resolve_tier(
    requested: str, host: str, require_tier: bool,
) -> tuple[str, bool, dict[str, Any], list[str], str | None]:
    """Return (planned_tier, a2_ready, preflight_meta, uncovered_layers, error_msg)."""
    preflight: dict[str, Any] = {}
    uncovered: list[str] = []

    if requested == "b":
        uncovered.extend(["tier-a1-ghostty-hyprland", "tier-a2-real-omarchy-host"])
        return "b", False, preflight, uncovered, None

    if requested == "a1":
        _, cua_meta, _ = _run_json_cmd([str(OMARCHY_CUA_SH), "--host", host, "check"])
        preflight["a1"] = cua_meta
        rc_a2, a2_meta, _ = _run_json_cmd([str(OMARCHY_HOST_SH), "--host", host, "check", "--json"])
        preflight["a2"] = a2_meta
        a2_ready = rc_a2 == 0 and bool(a2_meta.get("tier_a2_ready"))

        if cua_meta.get("status") == "available":
            for gap in cua_meta.get("uncovered_layers") or []:
                if isinstance(gap, str) and gap and gap not in uncovered:
                    uncovered.append(gap)
            return "a1", a2_ready, preflight, uncovered, None
        reason = cua_meta.get("reason") or "unknown"
        uncovered.append(f"tier-a1-ghostty-hyprland ({reason})")
        if require_tier:
            return "a1", a2_ready, preflight, uncovered, f"Tier A1 unavailable: {reason}"
        if a2_ready:
            return "a2", True, preflight, uncovered, None
        uncovered.append(f"tier-a2-omarchy-unavailable ({host})")
        return "b", False, preflight, uncovered, None

    rc_a2, a2_meta, a2_err = _run_json_cmd([str(OMARCHY_HOST_SH), "--host", host, "check", "--json"])
    preflight["a2"] = a2_meta
    if rc_a2 == 0 and a2_meta.get("tier_a2_ready"):
        uncovered.append("tier-a1-ghostty-hyprland")
        return "a2", True, preflight, uncovered, None

    if requested == "a2" and require_tier:
        uncovered.append("tier-a1-ghostty-hyprland")
        return "a2", False, preflight, uncovered, f"Tier A2 unavailable on {host}: {a2_meta.get('error') or a2_err}"

    uncovered.extend(["tier-a1-ghostty-hyprland", f"tier-a2-omarchy-unavailable ({host})"])
    return "b", False, preflight, uncovered, None


def run_smoke(args: argparse.Namespace) -> dict[str, Any]:
    t0 = time.monotonic()
    repo_root = _repo_root()
    parsed_url = urllib.parse.urlparse(args.url)
    local_port = parsed_url.port or (443 if parsed_url.scheme == "https" else 80)

    scorecard: dict[str, Any] = {
        "ok": False,
        "url": args.url,
        "host": args.host,
        "tier_requested": args.tier,
        "tier_effective": None,
        "input_path": None,
        "preflight": {},
        "checks": {},
        "uncovered_layers": [],
        "duration_s": 0.0,
    }

    try:
        health = _check_server_health(args.url, args.token)
        scorecard["server_health"] = {
            "status": health.get("status"),
            "runtimeId": health.get("runtimeId"),
            "agentName": health.get("agentName"),
            "model": health.get("model"),
        }
    except Exception as exc:
        scorecard["error"] = f"Server /health unreachable at {args.url}: {exc}"
        scorecard["duration_s"] = round(time.monotonic() - t0, 2)
        return scorecard

    planned_tier, a2_ready, preflight, uncovered, tier_err = _resolve_tier(
        args.tier, args.host, args.require_tier,
    )
    scorecard["preflight"] = preflight
    scorecard["uncovered_layers"] = list(uncovered)

    if tier_err:
        scorecard["tier_effective"] = None
        scorecard["error"] = tier_err
        scorecard["duration_s"] = round(time.monotonic() - t0, 2)
        return scorecard

    ephemeral_dir = args.output_dir is None
    if args.output_dir:
        run_dir = Path(args.output_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
    else:
        run_dir = Path(tempfile.mkdtemp(prefix="ara-tui-smoke-"))

    smoke_id = f"{os.getpid()}-{secrets.token_hex(3)}"
    session_name = "smoke"
    need_ssh = planned_tier in ("a1", "a2")
    run_a1 = planned_tier == "a1"
    run_a2 = planned_tier == "a2" or (planned_tier == "a1" and a2_ready)
    a1_succeeded = False

    try:
        # Step 0: Set up reverse tunnel when touching remote Omarchy (Tier A1 / A2)
        target_url = args.url.rstrip("/")
        if need_ssh:
            tun = subprocess.run(
                [str(OMARCHY_HOST_SH), "--host", args.host, "tunnel", "start", str(run_dir), str(local_port)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
                env=dict(os.environ, ARA_QA_TOKEN=args.token),
            )
            if tun.returncode != 0 or not tun.stdout.strip():
                scorecard["checks"]["omarchy_tunnel"] = {"ok": False, "error": tun.stderr.strip()}
                scorecard["tier_effective"] = None
                return scorecard
            target_url = tun.stdout.strip().splitlines()[-1].rstrip("/")
            scorecard["checks"]["omarchy_tunnel"] = {"ok": True, "remote_url": target_url}

        # Step 0b: Actual Tier A1 Cua Ghostty launch + input + capture check (never fabricated!)
        if run_a1:
            a1_res = _run_tier_a1_cua_check(run_dir, args.host, target_url, args.token)
            scorecard["checks"]["tier_a1_cua_ghostty"] = a1_res
            a1_succeeded = bool(a1_res.get("ok"))
            if not a1_succeeded:
                if not any(u.startswith("tier-a1-ghostty-hyprland") for u in scorecard["uncovered_layers"]):
                    scorecard["uncovered_layers"].append("tier-a1-ghostty-hyprland")
                if args.require_tier:
                    scorecard["tier_effective"] = "a1"
                    scorecard["error"] = a1_res.get("error") or "Tier A1 Cua Ghostty smoke failed"
                    return scorecard
                if not run_a2:
                    scorecard["tier_effective"] = "a1"
                    return scorecard

        # Determine honest effective tier based on what ACTUALLY executes & succeeds.
        if a1_succeeded and run_a2:
            scorecard["tier_effective"] = "a1+a2"
        elif a1_succeeded:
            scorecard["tier_effective"] = "a1"
            scorecard["input_path"] = "omarchy-cua-ghostty-isolated"
            scorecard["ok"] = all(bool(c.get("ok")) for c in scorecard["checks"].values())
            return scorecard
        elif run_a2:
            scorecard["tier_effective"] = "a2"
            if not any(u.startswith("tier-a1-ghostty-hyprland") for u in scorecard["uncovered_layers"]):
                scorecard["uncovered_layers"].append("tier-a1-ghostty-hyprland")
        else:
            scorecard["tier_effective"] = "b"

        is_ssh = run_a2
        tmux_mode = "ssh" if is_ssh else ("local-fixture" if args.local_omarchy_fixture else "local-clean")
        scorecard["input_path"] = (
            ("omarchy-cua-ghostty+ssh-attached-pty" if a1_succeeded else "omarchy-ssh-attached-pty+send-keys-k")
            if is_ssh
            else ("local-omarchy-fixture-attached-pty" if args.local_omarchy_fixture else "local-private-tmux-attached-pty")
        )

        # Step 1: Omarchy root-table detector when running Tier A2 or --local-omarchy-fixture
        if is_ssh or args.local_omarchy_fixture:
            det_cmd = [sys.executable, str(OMARCHY_TMUX_PY), "--verify-root-table", "--via", "both"]
            if is_ssh:
                det_cmd.extend(["--host", args.host])
            else:
                det_cmd.append("--local-fixture")
            det_rc, det_json, det_err = _run_json_cmd(det_cmd)
            scorecard["checks"]["omarchy_root_table_detector"] = {
                "ok": det_rc == 0 and bool(det_json.get("root_table_verified")),
                "detail": det_json if det_json else det_err,
            }

        # Step 2: Create sentinel $VISUAL + launch Ara TUI in explicit `--chat` layout
        sentinel_script, sentinel_log, remote_tmp, token_env_file = _create_sentinel(
            tmux_mode, args.host, run_dir, smoke_id, args.token,
        )
        if is_ssh and remote_tmp:
            _register_remote_temp_dir(run_dir, args.host, remote_tmp)

        source_token_prefix = f"source {shlex.quote(token_env_file)} && " if token_env_file else ""
        if is_ssh:
            remote_ara = os.environ.get("ARA_QA_OMARCHY_ARA_DIR", "$HOME/Code/ara")
            tui_cmd = (
                f"{source_token_prefix}"
                f"TERM=xterm-256color VISUAL={shlex.quote(sentinel_script)} "
                f"EDITOR={shlex.quote(sentinel_script)} "
                f"{remote_ara}/.venv/bin/ara tui --chat --url {shlex.quote(target_url + '/ag-ui')}"
            )
        else:
            cfg_dir = run_dir / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            tui_cmd = (
                f"{source_token_prefix}"
                f"ARA_CONFIG_DIR={shlex.quote(str(cfg_dir))} TERM=xterm-256color "
                f"VISUAL={shlex.quote(sentinel_script)} EDITOR={shlex.quote(sentinel_script)} "
                f"uv run --project {shlex.quote(str(repo_root))} ara tui --chat "
                f"--url {shlex.quote(target_url + '/ag-ui')}"
            )

        start_res = _tmux_call(
            "start", str(run_dir), session_name,
            "--mode", tmux_mode, "--host", args.host,
            "--cols", str(args.cols), "--rows", str(args.rows),
            "--wait-ready", str(args.timeout),
            "--command", tui_cmd,
            check=False,
        )
        st_launch = _exit_status(run_dir, session_name)
        launch_ok = (
            start_res.returncode == 0
            and st_launch.get("exists", False)
            and not st_launch.get("pane_dead", False)
            and not st_launch.get("has_traceback", False)
            and st_launch.get("alternate_on", False)
        )
        scorecard["checks"]["tui_launch_ready"] = {
            "ok": launch_ok,
            "status": st_launch,
            "stderr": start_res.stderr.strip()[:400] if not launch_ok else "",
        }
        if not launch_ok:
            _capture_screen(run_dir, session_name, "launch-failed")
            return scorecard

        _capture_screen(run_dir, session_name, "01-ready")

        # Step 3: Populate draft + Ctrl+G opens Canvas (Canvas-only header markers APPEAR,
        # 0 editor calls) & second Ctrl+G closes Canvas (markers DISAPPEAR, draft preserved)
        draft_token = "ara-smoke-draft-42"
        _tmux_call("type", str(run_dir), session_name, draft_token)
        time.sleep(0.4)
        s_draft = _capture_screen(run_dir, session_name, "02-draft")
        draft_visible = draft_token in s_draft
        initial_canvas_markers = _canvas_header_markers(s_draft)
        initial_canvas_absent = len(initial_canvas_markers) == 0

        _tmux_call("keys", str(run_dir), session_name, "--via", "pty", "ctrl+g")
        canvas_open_markers: list[str] = []
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            sc = _capture_screen(run_dir, session_name, "03-after-ctrl-g")
            canvas_open_markers = _canvas_header_markers(sc)
            if canvas_open_markers:
                break
            time.sleep(0.25)
        canvas_opened = len(canvas_open_markers) > 0
        editor_calls_after_ctrl_g = _sentinel_count(tmux_mode, args.host, sentinel_log)

        # Toggle back to chat and confirm Canvas header markers disappear & draft preserved
        _tmux_call("keys", str(run_dir), session_name, "--via", "pty", "ctrl+g")
        canvas_close_markers: list[str] = ["not-checked"]
        draft_preserved = False
        canvas_closed = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            sc_back = _capture_screen(run_dir, session_name, "04-after-ctrl-g-close")
            canvas_close_markers = _canvas_header_markers(sc_back)
            canvas_closed = len(canvas_close_markers) == 0
            draft_preserved = draft_token in sc_back
            if canvas_closed and draft_preserved:
                break
            time.sleep(0.25)

        st_after_g = _exit_status(run_dir, session_name)
        scorecard["checks"]["ctrl_g_canvas_preserves_draft"] = {
            "ok": (
                draft_visible
                and initial_canvas_absent
                and canvas_opened
                and canvas_closed
                and editor_calls_after_ctrl_g == 0
                and draft_preserved
                and st_after_g.get("pane_count", 1) == 1
            ),
            "draft_visible": draft_visible,
            "initial_canvas_absent": initial_canvas_absent,
            "initial_canvas_markers": initial_canvas_markers,
            "canvas_opened": canvas_opened,
            "canvas_open_markers": canvas_open_markers,
            "canvas_closed": canvas_closed,
            "canvas_close_markers": canvas_close_markers,
            "editor_invocations": editor_calls_after_ctrl_g,
            "draft_preserved": draft_preserved,
            "pane_count": st_after_g.get("pane_count"),
        }

        # Step 4: Ctrl+X e invokes sentinel $VISUAL once and round-trips the draft
        _tmux_call("keys", str(run_dir), session_name, "--via", "pty", "--delay-ms", "80", "ctrl+x", "e")
        editor_calls = 0
        roundtrip_visible = False
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            editor_calls = _sentinel_count(tmux_mode, args.host, sentinel_log)
            sc_ed = _capture_screen(run_dir, session_name, "05-after-ctrl-x-e")
            if editor_calls == 1 and "[edited-by-sentinel]" in sc_ed:
                roundtrip_visible = True
                break
            time.sleep(0.25)

        scorecard["checks"]["ctrl_x_e_external_editor"] = {
            "ok": editor_calls == 1 and roundtrip_visible,
            "editor_invocations": editor_calls,
            "roundtrip_visible": roundtrip_visible,
        }

        # Step 5: Ctrl+Q does NOT quit Ara
        _tmux_call("keys", str(run_dir), session_name, "--via", "pty", "ctrl+q")
        time.sleep(0.8)
        st_q = _exit_status(run_dir, session_name)
        _capture_screen(run_dir, session_name, "06-after-ctrl-q")
        ctrl_q_safe = (
            st_q.get("exists", False)
            and not st_q.get("pane_dead", False)
            and st_q.get("exit_code") is None
            and st_q.get("alternate_on", False)
            and not st_q.get("has_traceback", False)
            and st_q.get("pane_count", 1) == 1
        )
        scorecard["checks"]["ctrl_q_non_quit"] = {
            "ok": ctrl_q_safe,
            "status": st_q,
        }

        # Step 6: Clean exit (no traceback).
        # First Ctrl+C clears composer draft, second arms quit, third exits cleanly.
        _tmux_call(
            "keys", str(run_dir), session_name, "--via", "pty", "--delay-ms", "200",
            "escape", "ctrl+c", "ctrl+c", "ctrl+c",
            check=False,
        )
        exit_rc = None
        has_tb = False
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st_end = _exit_status(run_dir, session_name)
            exit_rc = st_end.get("exit_code")
            has_tb = bool(st_end.get("has_traceback", False))
            if exit_rc is not None or st_end.get("pane_dead"):
                break
            time.sleep(0.25)
        _capture_screen(run_dir, session_name, "07-after-exit")
        scorecard["checks"]["clean_exit"] = {
            "ok": not has_tb and exit_rc == 0,
            "exit_code": exit_rc,
            "has_traceback": has_tb,
        }

        scorecard["ok"] = all(bool(c.get("ok")) for c in scorecard["checks"].values())
        return scorecard
    finally:
        # Scoped teardown: ONLY run-owned resources
        _tmux_call("stop", str(run_dir), session_name, check=False)
        subprocess.run(
            [str(OMARCHY_HOST_SH), "--host", args.host, "cleanup", str(run_dir)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        scorecard["duration_s"] = round(time.monotonic() - t0, 2)
        if scorecard.get("ok") and ephemeral_dir and not args.keep_artifacts:
            shutil.rmtree(run_dir, ignore_errors=True)
        else:
            scorecard["evidence_dir"] = str(run_dir)
            try:
                (run_dir / "tui-smoke.json").write_text(json.dumps(scorecard, indent=2) + "\n", encoding="utf-8")
            except OSError:
                pass
            if not scorecard.get("ok"):
                sys.stderr.write(f"TUI smoke failed; preserved evidence directory: {run_dir}\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic zero-LLM Ara TUI smoke gate")
    ap.add_argument("--url", default=os.environ.get("ARA_QA_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--token", default=os.environ.get("ARA_QA_TOKEN", ""))
    ap.add_argument("--tier", choices=("b", "a2", "a1", "auto"), default="auto")
    ap.add_argument("--require-tier", action="store_true", help="Fail instead of falling back if requested tier is unavailable")
    ap.add_argument("--local-omarchy-fixture", action="store_true", help="Use pinned Omarchy tmux.conf fixture on Tier B")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--output-dir", default=None)
    ap.add_argument("--cols", type=int, default=120)
    ap.add_argument("--rows", type=int, default=36)
    ap.add_argument("--timeout", type=float, default=35.0)
    ap.add_argument("--keep-artifacts", action="store_true")
    args = ap.parse_args()

    scorecard = run_smoke(args)
    print(json.dumps(scorecard, indent=2))
    return 0 if scorecard.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
