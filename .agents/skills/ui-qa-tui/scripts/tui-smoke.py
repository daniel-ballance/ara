#!/usr/bin/env python3
"""Deterministic zero-LLM Ara TUI smoke gate (Stage 3 of polish-gate.sh or standalone).

Checks:
  1. TUI launches cleanly against `ara serve` and renders a ready composer without traceback.
  2. With a populated draft + sentinel `$VISUAL`, pressing `Ctrl+G` toggles Canvas with
     0 external editor invocations, and returning to chat preserves the draft.
  3. Pressing `Ctrl+X e` invokes the sentinel `$VISUAL` exactly once and round-trips the draft.
  4. Pressing `Ctrl+Q` does NOT quit Ara (process & alternate screen stay alive).
  5. On Tier A2 (or `--local-omarchy-fixture`), runs the Omarchy `-T root` detector
     (`Alt+Enter` splits disposable pane) and confirms Ara shortcuts survive Omarchy's real
     `~/.config/tmux/tmux.conf` without accidental pane splits.
  6. Cleanly exits and tears down ONLY run-owned resources; prints a structured JSON scorecard.
"""

from __future__ import annotations

import argparse
import json
import os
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


def _run_json_cmd(cmd: list[str]) -> tuple[int, dict[str, Any], str]:
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    try:
        parsed = json.loads(res.stdout) if res.stdout.strip() else {}
    except json.JSONDecodeError:
        parsed = {"raw_stdout": res.stdout.strip()}
    return res.returncode, parsed, res.stderr.strip()


def _create_sentinel(mode: str, host: str, run_dir: Path, smoke_id: str) -> tuple[str, str, str | None]:
    """Create sentinel $VISUAL script & invocation log on the host executing `ara tui`."""
    if mode == "ssh":
        rdir = f"/tmp/ara-qa-smoke-{smoke_id}"
        rscript = f"{rdir}/sentinel-visual.sh"
        rlog = f"{rdir}/sentinel-invocations.log"
        setup = (
            f"mkdir -p {shlex.quote(rdir)} && "
            f"cat <<'EOF' > {shlex.quote(rscript)}\n"
            "#!/usr/bin/env bash\n"
            f"echo \"$(date +%s)\" >> {shlex.quote(rlog)}\n"
            "if [ -n \"${1:-}\" ] && [ -f \"$1\" ]; then\n"
            "  printf ' [edited-by-sentinel]' >> \"$1\"\n"
            "fi\n"
            "exit 0\n"
            "EOF\n"
            f"chmod +x {shlex.quote(rscript)}"
        )
        subprocess.run(["ssh", *SSH_OPTS, host, setup], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return rscript, rlog, rdir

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
    return str(lscript), str(llog), None


def _sentinel_count(mode: str, host: str, log_path: str) -> int:
    if mode == "ssh":
        res = subprocess.run(
            ["ssh", *SSH_OPTS, host, f"[ -f {shlex.quote(log_path)} ] && wc -l < {shlex.quote(log_path)} || echo 0"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )
        txt = res.stdout.strip()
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
    data.setdefault("attach_daemons", [])
    data.setdefault("cua_windows", [])
    data.setdefault("remote_temp_dirs", [])
    entry = {"host": host, "path": rdir}
    if entry not in data["remote_temp_dirs"]:
        data["remote_temp_dirs"].append(entry)
    mpath.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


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


def _resolve_tier(
    requested: str, host: str, require_tier: bool,
) -> tuple[str, dict[str, Any], list[str], str | None]:
    """Return (effective_tier, preflight_meta, uncovered_layers, error_msg)."""
    preflight: dict[str, Any] = {}
    uncovered: list[str] = []

    if requested == "b":
        uncovered.extend(["tier-a1-ghostty-hyprland", "tier-a2-real-omarchy-host"])
        return "b", preflight, uncovered, None

    if requested == "a1":
        _, cua_meta, _ = _run_json_cmd([str(OMARCHY_CUA_SH), "--host", host, "check"])
        preflight["a1"] = cua_meta
        if cua_meta.get("status") == "available":
            return "a1", preflight, uncovered, None
        uncovered.append(f"tier-a1-unavailable: {cua_meta.get('reason', 'unknown')}")
        if require_tier:
            return "a1", preflight, uncovered, f"Tier A1 unavailable: {cua_meta.get('reason', 'unknown')}"
        # Fall through to A2 check
        requested = "auto"

    rc_a2, a2_meta, a2_err = _run_json_cmd([str(OMARCHY_HOST_SH), "--host", host, "check", "--json"])
    preflight["a2"] = a2_meta
    if rc_a2 == 0 and a2_meta.get("tier_a2_ready"):
        if not any(u.startswith("tier-a1") for u in uncovered):
            uncovered.append("tier-a1-ghostty-hyprland (not run in a2 smoke)")
        return "a2", preflight, uncovered, None

    if requested == "a2" and require_tier:
        return "a2", preflight, uncovered, f"Tier A2 unavailable on {host}: {a2_meta.get('error') or a2_err}"

    uncovered.extend(["tier-a1-ghostty-hyprland", f"tier-a2-omarchy-unavailable ({host})"])
    return "b", preflight, uncovered, None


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
            "agentName": health.get("agentName"),
            "model": health.get("model"),
        }
    except Exception as exc:
        scorecard["error"] = f"Server /health unreachable at {args.url}: {exc}"
        scorecard["duration_s"] = round(time.monotonic() - t0, 2)
        return scorecard

    eff_tier, preflight, uncovered, tier_err = _resolve_tier(args.tier, args.host, args.require_tier)
    scorecard["tier_effective"] = eff_tier
    scorecard["preflight"] = preflight
    scorecard["uncovered_layers"] = uncovered

    if tier_err:
        scorecard["error"] = tier_err
        scorecard["duration_s"] = round(time.monotonic() - t0, 2)
        return scorecard

    if eff_tier == "a1":
        # Tier A1 requires visual/Cua assertion harness; report available & run A2 structural assertions too
        scorecard["checks"]["tier_a1_preflight"] = {"ok": True, "detail": preflight.get("a1")}
        eff_tier = "a2"
        scorecard["tier_effective"] = "a1+a2"

    ephemeral_dir = args.output_dir is None
    if args.output_dir:
        run_dir = Path(args.output_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
    else:
        run_dir = Path(tempfile.mkdtemp(prefix="ara-tui-smoke-"))

    smoke_id = f"{os.getpid()}-{secrets.token_hex(3)}"
    session_name = "smoke"
    is_ssh = eff_tier in ("a2", "a1+a2")
    tmux_mode = "ssh" if is_ssh else ("local-fixture" if args.local_omarchy_fixture else "local-clean")
    scorecard["input_path"] = (
        "omarchy-ssh-attached-pty+send-keys-k" if is_ssh
        else ("local-omarchy-fixture-attached-pty" if args.local_omarchy_fixture else "local-private-tmux-attached-pty")
    )

    try:
        # Step 0: Omarchy root-table detector when running Tier A2 or --local-omarchy-fixture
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

        # Step 1: Set up reverse tunnel (Tier A2) + sentinel $VISUAL + launch Ara TUI
        target_url = args.url.rstrip("/")
        if is_ssh:
            tun = subprocess.run(
                [str(OMARCHY_HOST_SH), "--host", args.host, "tunnel", "start", str(run_dir), str(local_port)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
                env=dict(os.environ, ARA_QA_TOKEN=args.token),
            )
            if tun.returncode != 0 or not tun.stdout.strip():
                scorecard["checks"]["omarchy_tunnel"] = {"ok": False, "error": tun.stderr.strip()}
                return scorecard
            target_url = tun.stdout.strip().splitlines()[-1].rstrip("/")
            scorecard["checks"]["omarchy_tunnel"] = {"ok": True, "remote_url": target_url}

        sentinel_script, sentinel_log, remote_tmp = _create_sentinel(tmux_mode, args.host, run_dir, smoke_id)
        if is_ssh and remote_tmp:
            _register_remote_temp_dir(run_dir, args.host, remote_tmp)

        token_flag = f"--token {shlex.quote(args.token)}" if args.token else ""
        if is_ssh:
            remote_ara = os.environ.get("ARA_QA_OMARCHY_ARA_DIR", "$HOME/Code/ara")
            tui_cmd = (
                f"TERM=xterm-256color VISUAL={shlex.quote(sentinel_script)} "
                f"EDITOR={shlex.quote(sentinel_script)} "
                f"{remote_ara}/.venv/bin/ara tui --url {shlex.quote(target_url + '/ag-ui')} {token_flag}"
            )
        else:
            cfg_dir = run_dir / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            tui_cmd = (
                f"ARA_CONFIG_DIR={shlex.quote(str(cfg_dir))} TERM=xterm-256color "
                f"VISUAL={shlex.quote(sentinel_script)} EDITOR={shlex.quote(sentinel_script)} "
                f"uv run --project {shlex.quote(str(repo_root))} ara tui "
                f"--url {shlex.quote(target_url + '/ag-ui')} {token_flag}"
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

        # Step 2: Populate draft + Ctrl+G toggles Canvas (0 editor calls) & preserves draft
        draft_token = "ara-smoke-draft-42"
        _tmux_call("type", str(run_dir), session_name, draft_token)
        time.sleep(0.4)
        s_draft = _capture_screen(run_dir, session_name, "02-draft")
        draft_visible = draft_token in s_draft

        _tmux_call("keys", str(run_dir), session_name, "--via", "pty", "ctrl+g")
        canvas_opened = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            sc = _capture_screen(run_dir, session_name, "03-after-ctrl-g")
            if "Canvas" in sc:
                canvas_opened = True
                break
            time.sleep(0.25)
        editor_calls_after_ctrl_g = _sentinel_count(tmux_mode, args.host, sentinel_log)

        # Toggle back to chat and confirm draft preserved
        _tmux_call("keys", str(run_dir), session_name, "--via", "pty", "ctrl+g")
        draft_preserved = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            sc_back = _capture_screen(run_dir, session_name, "04-after-ctrl-g-close")
            if draft_token in sc_back and "Canvas (" not in sc_back:
                draft_preserved = True
                break
            time.sleep(0.25)

        st_after_g = _exit_status(run_dir, session_name)
        scorecard["checks"]["ctrl_g_canvas_preserves_draft"] = {
            "ok": (
                draft_visible
                and canvas_opened
                and editor_calls_after_ctrl_g == 0
                and draft_preserved
                and st_after_g.get("pane_count", 1) == 1
            ),
            "draft_visible": draft_visible,
            "canvas_opened": canvas_opened,
            "editor_invocations": editor_calls_after_ctrl_g,
            "draft_preserved": draft_preserved,
            "pane_count": st_after_g.get("pane_count"),
        }

        # Step 3: Ctrl+X e invokes sentinel $VISUAL once and round-trips the draft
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

        # Step 4: Ctrl+Q does NOT quit Ara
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

        # Step 5: Clean exit (no traceback).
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
        if args.output_dir:
            (run_dir / "tui-smoke.json").write_text(json.dumps(scorecard, indent=2) + "\n", encoding="utf-8")
        elif ephemeral_dir and not args.keep_artifacts:
            shutil.rmtree(run_dir, ignore_errors=True)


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
