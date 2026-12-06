#!/usr/bin/env python3
"""Attached-client tmux driver for Ara TUI QA (Tier A2 Omarchy SSH & Tier B local).

Fixes the classic `tmux send-keys` false-pass trap: direct pane injection bypasses
tmux's `-T root` key table, hiding conflicts with Omarchy's `-n M-Enter`, `-n M-Up`,
`-n M-Escape`, `-n M-Left/Right`, `-n M-1..9`, and `extended-keys` CSI-u handling.

This driver starts a run-owned private tmux server (`tmux -L ara-qa-<id>`), attaches a
real tmux client inside a PTY (locally or over `ssh -tt` to Omarchy), and delivers
either controlled raw terminal byte sequences through the attached PTY or tmux 3.8
`send-keys -K -c <owned-client>` so `-T root` bindings genuinely execute.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import pty
import re
import secrets
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
FIXTURE_CONF = SCRIPT_DIR.parent / "fixtures" / "omarchy-tmux.conf"
DEFAULT_HOST = os.environ.get("ARA_QA_OMARCHY_HOST", "100.81.54.68")
SSH_OPTS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=8")
SPINNER_RE = re.compile(r"[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]|working [0-9]+s")

KEY_BYTES: dict[str, bytes] = {
    "enter": b"\r",
    "return": b"\r",
    "escape": b"\x1b",
    "esc": b"\x1b",
    "tab": b"\t",
    "btab": b"\x1b[Z",
    "s-tab": b"\x1b[Z",
    "shift+tab": b"\x1b[Z",
    "bspace": b"\x7f",
    "backspace": b"\x7f",
    "space": b" ",
    "up": b"\x1b[A",
    "down": b"\x1b[B",
    "right": b"\x1b[C",
    "left": b"\x1b[D",
    "home": b"\x1b[H",
    "end": b"\x1b[F",
    "pgup": b"\x1b[5~",
    "pageup": b"\x1b[5~",
    "pgdn": b"\x1b[6~",
    "pagedown": b"\x1b[6~",
    "m-enter": b"\x1b\r",
    "alt+enter": b"\x1b\r",
    "m-s-enter": b"\x1b[13;4u",
    "alt+shift+enter": b"\x1b[13;4u",
    "s-enter": b"\x1b[13;2u",
    "shift+enter": b"\x1b[13;2u",
    "m-escape": b"\x1b\x1b",
    "alt+escape": b"\x1b\x1b",
    "m-up": b"\x1b[1;3A",
    "alt+up": b"\x1b[1;3A",
    "m-down": b"\x1b[1;3B",
    "alt+down": b"\x1b[1;3B",
    "m-right": b"\x1b[1;3C",
    "alt+right": b"\x1b[1;3C",
    "m-left": b"\x1b[1;3D",
    "alt+left": b"\x1b[1;3D",
    "c-space": b"\x00",
    "ctrl+space": b"\x00",
}


def encode_key_bytes(token: str) -> bytes:
    """Translate a key name, tmux key spec, or raw escape string into terminal bytes."""
    if token.startswith("raw:"):
        return token[4:].encode("utf-8").decode("unicode_escape").encode("latin1")
    if token.startswith("\\x") or token.startswith("\\033"):
        return token.encode("utf-8").decode("unicode_escape").encode("latin1")
    low = token.lower()
    if low in KEY_BYTES:
        return KEY_BYTES[low]
    m_ctrl = re.fullmatch(r"(?:c-|ctrl\+)([a-z])", low)
    if m_ctrl:
        return bytes([ord(m_ctrl.group(1)) - ord("a") + 1])
    m_alt = re.fullmatch(r"(?:m-|alt\+)([a-z0-9])", low)
    if m_alt:
        return b"\x1b" + m_alt.group(1).encode("ascii")
    if len(token) == 1:
        return token.encode("utf-8")
    raise ValueError(f"Unsupported key token for raw PTY encoding: {token!r}")


def manifest_path(run_dir: Path) -> Path:
    return run_dir / "omarchy-manifest.json"


def update_manifest(run_dir: Path, mutator: Any) -> dict[str, Any]:
    path = manifest_path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = run_dir / ".omarchy-manifest.lock"
    with open(lock_path, "w", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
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
        mutator(data)
        fd, tmp = tempfile.mkstemp(prefix=".omarchy-manifest.", dir=str(run_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, sort_keys=True)
                f.write("\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return data


def run_socket_name(run_dir: Path, prefix: str = "ara-qa") -> str:
    digest = hashlib.sha256(str(run_dir.resolve()).encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{digest}"


def session_meta_path(run_dir: Path, name: str) -> Path:
    return run_dir / "tmux" / f"{name}.json"


def load_session_meta(run_dir: Path, name: str) -> dict[str, Any]:
    p = session_meta_path(run_dir, name)
    if not p.is_file():
        raise SystemExit(f"ERROR: No tmux session metadata found at {p}. Did you run `start`?")
    return json.loads(p.read_text(encoding="utf-8"))


def save_session_meta(run_dir: Path, name: str, meta: dict[str, Any]) -> None:
    p = session_meta_path(run_dir, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_tmux(
    mode: str,
    host: str,
    sock: str,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    if mode == "ssh":
        remote_cmd = " ".join(["tmux", "-L", shlex.quote(sock), *[shlex.quote(a) for a in args]])
        cmd = ["ssh", *SSH_OPTS, host, remote_cmd]
    else:
        cmd = ["tmux", "-L", sock, *args]
    return subprocess.run(cmd, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check)


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _spawn_pty_child(cmd: list[str], cols: int, rows: int) -> tuple[int, subprocess.Popen[bytes]]:
    mfd, sfd = pty.openpty()
    _set_winsize(sfd, cols, rows)

    def _ctty() -> None:
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    proc = subprocess.Popen(
        cmd,
        stdin=sfd,
        stdout=sfd,
        stderr=sfd,
        preexec_fn=_ctty,
        close_fds=True,
        env=env,
    )
    os.close(sfd)
    return mfd, proc


def _drain_fd_bg(mfd: int, stop_event: threading.Event, log_path: Path | None = None) -> threading.Thread:
    def _worker() -> None:
        max_bytes = 256 * 1024
        written = 0
        log_f = open(log_path, "wb") if log_path else None
        try:
            while not stop_event.is_set():
                try:
                    chunk = os.read(mfd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                if log_f and written < max_bytes:
                    take = chunk[: max_bytes - written]
                    log_f.write(take)
                    log_f.flush()
                    written += len(take)
        finally:
            if log_f:
                log_f.close()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return t


def ctl_request(ctl_sock: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(ctl_sock)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            b = s.recv(4096)
            if not b:
                break
            chunks.append(b)
            if b"\n" in b:
                break
    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    return json.loads(raw) if raw else {"ok": False, "error": "empty response"}


def cmd_attach_daemon(args: argparse.Namespace) -> int:
    """Internal background daemon keeping a real tmux client attached in a PTY."""
    ctl_path = Path(args.ctl_sock)
    ctl_path.parent.mkdir(parents=True, exist_ok=True)
    if ctl_path.exists():
        ctl_path.unlink()

    session_target = args.session or os.environ.get("ARA_DAEMON_SESSION", "")
    if not session_target:
        sys.stderr.write("ERROR: _attach-daemon requires --session or ARA_DAEMON_SESSION\n")
        return 2
    if args.mode == "ssh":
        remote = f"TERM=xterm-256color tmux -L {shlex.quote(args.socket)} attach-session -t {shlex.quote(session_target)}"
        child_cmd = [
            "ssh", "-tt", *SSH_OPTS,
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3",
            args.host, remote,
        ]
    else:
        child_cmd = ["tmux", "-L", args.socket, "attach-session", "-t", session_target]

    mfd, proc = _spawn_pty_child(child_cmd, args.cols, args.rows)
    stop_event = threading.Event()
    log_path = Path(args.pty_log) if args.pty_log else None
    _drain_fd_bg(mfd, stop_event, log_path=log_path)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(ctl_path))
    srv.listen(8)
    srv.settimeout(0.5)

    def _shutdown(_signum: int = 0, _frame: Any = None) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        while not stop_event.is_set() and proc.poll() is None:
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(3.0)
                buf = b""
                while b"\n" not in buf:
                    part = conn.recv(65536)
                    if not part:
                        break
                    buf += part
                if not buf:
                    continue
                try:
                    req = json.loads(buf.decode("utf-8"))
                    op = req.get("op")
                    if op == "write":
                        raw = base64.b64decode(req["data_b64"])
                        os.write(mfd, raw)
                        resp: dict[str, Any] = {"ok": True, "bytes": len(raw)}
                    elif op == "resize":
                        _set_winsize(mfd, int(req["cols"]), int(req["rows"]))
                        try:
                            os.killpg(os.getpgid(proc.pid), signal.SIGWINCH)
                        except OSError:
                            pass
                        resp = {"ok": True}
                    elif op == "status":
                        resp = {"ok": True, "pid": os.getpid(), "child_alive": proc.poll() is None}
                    elif op == "stop":
                        stop_event.set()
                        resp = {"ok": True}
                    else:
                        resp = {"ok": False, "error": f"unknown op {op}"}
                except Exception as exc:
                    resp = {"ok": False, "error": str(exc)}
                conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
    finally:
        stop_event.set()
        try:
            srv.close()
        except OSError:
            pass
        if ctl_path.exists():
            try:
                ctl_path.unlink()
            except OSError:
                pass
        try:
            os.close(mfd)
        except OSError:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


def _list_clients(mode: str, host: str, sock: str, session: str) -> list[str]:
    res = run_tmux(mode, host, sock, ["list-clients", "-t", session, "-F", "#{client_name}"], check=False)
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]


def _list_panes_count(mode: str, host: str, sock: str, session: str) -> int:
    res = run_tmux(mode, host, sock, ["list-panes", "-t", session, "-F", "#{pane_id}"], check=False)
    if res.returncode != 0:
        return 0
    return len([ln for ln in res.stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()])


def _pane_info(mode: str, host: str, sock: str, session: str) -> dict[str, Any]:
    fmt = "#{alternate_on}\t#{pane_dead}\t#{pane_dead_status}\t#{pane_width}\t#{pane_height}"
    res = run_tmux(mode, host, sock, ["display-message", "-t", session, "-p", fmt], check=False)
    if res.returncode != 0:
        return {"exists": False}
    parts = res.stdout.decode("utf-8", errors="replace").strip().split("\t")
    if len(parts) < 5:
        return {"exists": False}
    return {
        "exists": True,
        "alternate_on": parts[0] == "1",
        "pane_dead": parts[1] == "1",
        "pane_dead_status": int(parts[2]) if parts[2].lstrip("-").isdigit() else None,
        "width": int(parts[3]) if parts[3].isdigit() else None,
        "height": int(parts[4]) if parts[4].isdigit() else None,
    }


def _read_exit_file(meta: dict[str, Any]) -> int | None:
    mode = meta["mode"]
    if mode == "ssh":
        rfile = meta.get("remote_exit_file")
        if not rfile:
            return None
        res = subprocess.run(
            ["ssh", *SSH_OPTS, meta["host"], f"cat {shlex.quote(rfile)} 2>/dev/null || true"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        txt = res.stdout.decode("utf-8", errors="replace").strip()
        return int(txt) if txt.lstrip("-").isdigit() else None
    lfile = meta.get("exit_file")
    if lfile and Path(lfile).is_file():
        txt = Path(lfile).read_text(encoding="utf-8").strip()
        return int(txt) if txt.lstrip("-").isdigit() else None
    return None


def cmd_verify_root_table(args: argparse.Namespace) -> int:
    """Self-verifying detector: proves Omarchy's `-T root` M-Enter splits a disposable pane."""
    mode = "local-fixture" if args.local_fixture else "ssh"
    host = args.host or DEFAULT_HOST
    sock = f"ara-qa-detect-{os.getpid()}-{secrets.token_hex(3)}"
    session = "detect"
    conf_path = str(FIXTURE_CONF) if mode == "local-fixture" else "$HOME/.config/tmux/tmux.conf"

    if mode == "local-fixture" and not FIXTURE_CONF.is_file():
        print(json.dumps({"ok": False, "error": f"Fixture missing: {FIXTURE_CONF}"}))
        return 1

    mfd: int | None = None
    proc: subprocess.Popen[bytes] | None = None
    stop_event = threading.Event()
    try:
        # Query tmux version
        if mode == "ssh":
            v_res = subprocess.run(["ssh", *SSH_OPTS, host, "tmux -V"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tmux_ver = v_res.stdout.decode("utf-8", errors="replace").strip()
            new_cmd = (
                f'tmux -L {shlex.quote(sock)} -f "$HOME/.config/tmux/tmux.conf" '
                f'new-session -d -s {shlex.quote(session)} -x 100 -y 30 "sleep 60"'
            )
            subprocess.run(["ssh", *SSH_OPTS, host, new_cmd], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            attach_cmd = [
                "ssh", "-tt", *SSH_OPTS, host,
                f"TERM=xterm-256color tmux -L {shlex.quote(sock)} attach-session -t {shlex.quote(session)}",
            ]
        else:
            v_res = subprocess.run(["tmux", "-V"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            tmux_ver = v_res.stdout.decode("utf-8", errors="replace").strip()
            subprocess.run(
                ["tmux", "-L", sock, "-f", str(FIXTURE_CONF), "new-session", "-d", "-s", session, "-x", "100", "-y", "30", "sleep 60"],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            attach_cmd = ["tmux", "-L", sock, "attach-session", "-t", session]

        mfd, proc = _spawn_pty_child(attach_cmd, 100, 30)
        _drain_fd_bg(mfd, stop_event)

        clients: list[str] = []
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            clients = _list_clients(mode, host, sock, session)
            if clients:
                break
            time.sleep(0.15)
        if not clients:
            print(json.dumps({"ok": False, "mode": mode, "host": host if mode == "ssh" else "local", "error": "Attached tmux client never registered"}))
            return 1

        panes_before = _list_panes_count(mode, host, sock, session)
        panes_after_pty = panes_before
        panes_after_k = panes_before

        if args.via in ("pty", "both"):
            os.write(mfd, b"\x1b\r")
            end = time.monotonic() + 3.0
            while time.monotonic() < end:
                panes_after_pty = _list_panes_count(mode, host, sock, session)
                if panes_after_pty > panes_before:
                    break
                time.sleep(0.15)

        if args.via in ("send-keys-k", "both"):
            base = panes_after_pty if args.via == "both" else panes_before
            run_tmux(mode, host, sock, ["send-keys", "-K", "-c", clients[0], "M-Enter"], check=False)
            end = time.monotonic() + 3.0
            while time.monotonic() < end:
                panes_after_k = _list_panes_count(mode, host, sock, session)
                if panes_after_k > base:
                    break
                time.sleep(0.15)

        pty_ok = (panes_after_pty >= panes_before + 1) if args.via in ("pty", "both") else True
        k_ok = (panes_after_k >= (panes_after_pty if args.via == "both" else panes_before) + 1) if args.via in ("send-keys-k", "both") else True
        ok = panes_before == 1 and pty_ok and k_ok
        result = {
            "ok": ok,
            "root_table_verified": ok,
            "mode": mode,
            "host": host if mode == "ssh" else "local",
            "tmux_version": tmux_ver,
            "config_path": conf_path,
            "via": args.via,
            "client": clients[0],
            "panes_before": panes_before,
            "panes_after_pty": panes_after_pty,
            "panes_after_send_keys_k": panes_after_k,
        }
        print(json.dumps(result, indent=2))
        return 0 if ok else 1
    finally:
        stop_event.set()
        if mfd is not None:
            try:
                os.close(mfd)
            except OSError:
                pass
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        run_tmux(mode, host, sock, ["kill-server"], check=False)


def _capture_pid_identity(pid: int) -> dict[str, str]:
    ticks = ""
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rp = stat_text.rfind(")")
        if rp != -1:
            fields = stat_text[rp + 2:].split()
            if len(fields) > 19:
                ticks = fields[19]
    except OSError:
        pass

    def _ps(fmt: str) -> str:
        res = subprocess.run(
            ["ps", "-o", fmt, "-p", str(pid)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else ""

    return {
        "pid_start_ticks": ticks,
        "pid_lstart": _ps("lstart="),
        "pid_cmd": _ps("args=")[:200],
    }


def _pid_matches(
    pid: int | None,
    exp_ticks: str | None,
    exp_lstart: str | None,
    exp_cmd: str | None,
) -> bool:
    if not isinstance(pid, int) or pid <= 1:
        return False
    if not (exp_ticks or exp_lstart):
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False

    if exp_ticks:
        try:
            stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            rp = stat_text.rfind(")")
            fields = stat_text[rp + 2:].split() if rp != -1 else []
            if len(fields) <= 19 or fields[19] != str(exp_ticks):
                return False
        except OSError:
            return False
    elif exp_lstart:
        res = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
        )
        if res.returncode != 0 or res.stdout.strip() != str(exp_lstart):
            return False

    if exp_cmd:
        res = subprocess.run(
            ["ps", "-o", "args=", "-p", str(pid)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
        )
        live_cmd = res.stdout.strip()[:200] if res.returncode == 0 else ""
        if not live_cmd or (live_cmd != str(exp_cmd) and str(exp_cmd) not in live_cmd):
            return False
    return True


def _stop_pid_verified(
    pid: int | None,
    exp_ticks: str | None,
    exp_lstart: str | None,
    exp_cmd: str | None,
) -> None:
    if not _pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
        return
    assert pid is not None
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(15):
        if not _pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
            return
        time.sleep(0.05)
    if _pid_matches(pid, exp_ticks, exp_lstart, exp_cmd):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _socket_has_server(mode: str, host: str, sock: str) -> bool:
    """Return True if a tmux server is already listening on `sock`."""
    res = run_tmux(mode, host, sock, ["display-message", "-p", "#{pid}"], check=False)
    return res.returncode == 0


def _start_attach_daemon(
    run_dir: Path,
    name: str,
    mode: str,
    host: str,
    sock: str,
    session: str,
    cols: int,
    rows: int,
) -> tuple[int, str | None, str, dict[str, str]]:
    tmux_dir = run_dir / "tmux"
    tmux_dir.mkdir(parents=True, exist_ok=True)
    ctl_sock = str(tmux_dir / f"{name}.ctl.sock")
    pty_log = str(tmux_dir / f"{name}.pty.log")
    daemon_log = str(tmux_dir / f"{name}.daemon.log")

    py_cmd = [
        sys.executable, str(Path(__file__).resolve()), "_attach-daemon",
        "--mode", mode, "--host", host, "--socket", sock,
        "--cols", str(cols), "--rows", str(rows), "--ctl-sock", ctl_sock, "--pty-log", pty_log,
    ]

    unit_name: str | None = None
    has_systemd = shutil.which("systemd-run") is not None and subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "--collect", "true"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0

    pid_file = tmux_dir / f"{name}.daemon.pid"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{run_dir.name}-{name}").strip("-")[:40]
    shell_cmd = "setsid nohup \"$@\" >>\"$ARA_DAEMON_LOG\" 2>&1 </dev/null & echo $! >\"$ARA_DAEMON_PID\""
    # Pass session_id (e.g. "$0") via env so `systemd-run --scope` never interprets `$0` in argv.
    env = dict(
        os.environ,
        ARA_DAEMON_LOG=daemon_log,
        ARA_DAEMON_PID=str(pid_file),
        ARA_DAEMON_SESSION=session,
    )

    if has_systemd:
        unit_base = f"ara-qa-pty-{slug}-{os.getpid()}"
        unit_name = f"{unit_base}.scope"
        subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit_base}",
             "bash", "-c", shell_cmd, "_", *py_cmd],
            check=True, env=env,
        )
    else:
        subprocess.run(["bash", "-c", shell_cmd, "_", *py_cmd], check=True, env=env)

    daemon_pid = int(pid_file.read_text(encoding="utf-8").strip())
    pid_identity = _capture_pid_identity(daemon_pid)
    # Wait for control socket to come up
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if Path(ctl_sock).exists():
            try:
                if ctl_request(ctl_sock, {"op": "status"}, timeout=1.0).get("ok"):
                    return daemon_pid, unit_name, ctl_sock, pid_identity
            except OSError:
                pass
        time.sleep(0.1)

    # Clean up failed daemon before raising
    if unit_name and shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "stop", unit_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _stop_pid_verified(
        daemon_pid,
        pid_identity.get("pid_start_ticks"),
        pid_identity.get("pid_lstart"),
        pid_identity.get("pid_cmd") or "_attach-daemon",
    )
    Path(ctl_sock).unlink(missing_ok=True)
    pid_file.unlink(missing_ok=True)
    raise RuntimeError(f"Attach daemon did not open {ctl_sock}; see {daemon_log}")


def _remove_session_from_manifest(
    run_dir: Path,
    *,
    name: str,
    mode: str,
    host: str,
    sock: str,
    session: str,
    session_id: str | None,
    killed_server: bool,
) -> None:
    def _mut(d: dict[str, Any]) -> None:
        d["attach_daemons"] = [x for x in (d.get("attach_daemons") or []) if x.get("name") != name]
        if mode == "ssh":
            d["remote_sessions"] = [
                x for x in (d.get("remote_sessions") or [])
                if not (
                    x.get("host") == host
                    and x.get("socket") == sock
                    and (
                        (session_id and x.get("session_id") == session_id)
                        or x.get("session") == session
                    )
                )
            ]
            if killed_server:
                d["remote_sockets"] = [
                    x for x in (d.get("remote_sockets") or [])
                    if not (x.get("host") == host and x.get("socket") == sock)
                ]
        else:
            d["local_sessions"] = [
                x for x in (d.get("local_sessions") or [])
                if not (
                    x.get("socket") == sock
                    and (
                        (session_id and x.get("session_id") == session_id)
                        or x.get("session") == session
                    )
                )
            ]
            if killed_server:
                d["local_sockets"] = [x for x in (d.get("local_sockets") or []) if x != sock]

    if manifest_path(run_dir).is_file():
        update_manifest(run_dir, _mut)


def cmd_start(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    (run_dir / "evidence").mkdir(parents=True, exist_ok=True)
    (run_dir / "tmux").mkdir(parents=True, exist_ok=True)

    mode = args.mode
    host = args.host or DEFAULT_HOST
    sock = args.socket or run_socket_name(run_dir)
    session = f"qa-{args.name}"

    if mode == "local-fixture":
        conf_arg = str(FIXTURE_CONF)
    elif mode == "ssh":
        conf_arg = "$HOME/.config/tmux/tmux.conf"
    else:
        conf_arg = "/dev/null"

    exit_file = str(run_dir / "tmux" / f"{args.name}.exitcode")
    remote_exit_file = f"/tmp/ara-qa-{run_socket_name(run_dir)}-{args.name}.exitcode"
    if Path(exit_file).exists():
        Path(exit_file).unlink()

    # Only claim exclusive `kill-server` ownership if WE created a brand-new private socket.
    owns_socket = not _socket_has_server(mode, host, sock)

    inner_cmd = args.command
    if mode == "ssh":
        wrapped = (
            f"rm -f {shlex.quote(remote_exit_file)}; "
            f"{inner_cmd}; RC=$?; echo $RC > {shlex.quote(remote_exit_file)}; "
            f'echo "[ara tui exited: $RC]"; sleep 86400'
        )
        remote_new = (
            f"SID=$(tmux -L {shlex.quote(sock)} -f {conf_arg} "
            f"new-session -d -P -F '#{{session_id}}' -s {shlex.quote(session)} -x {args.cols} -y {args.rows} {shlex.quote(wrapped)}) && "
            f"tmux -L {shlex.quote(sock)} set-option -t \"$SID\" remain-on-exit on >/dev/null && "
            f"printf '%s\\n' \"$SID\""
        )
        res = subprocess.run(["ssh", *SSH_OPTS, host, remote_new], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res.returncode != 0:
            sys.stderr.write(res.stderr.decode("utf-8", errors="replace"))
            return res.returncode
        session_id = res.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1] if res.stdout.strip() else ""
    else:
        wrapped = (
            f"rm -f {shlex.quote(exit_file)}; "
            f"{inner_cmd}; RC=$?; echo $RC > {shlex.quote(exit_file)}; "
            f'echo "[ara tui exited: $RC]"; sleep 86400'
        )
        res = subprocess.run(
            ["tmux", "-L", sock, "-f", conf_arg, "new-session", "-d", "-P", "-F", "#{session_id}",
             "-s", session, "-x", str(args.cols), "-y", str(args.rows), wrapped],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if res.returncode != 0:
            sys.stderr.write(res.stderr.decode("utf-8", errors="replace"))
            return res.returncode
        session_id = res.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1] if res.stdout.strip() else ""
        run_tmux(mode, host, sock, ["set-option", "-t", session_id or session, "remain-on-exit", "on"], check=False)

    session_target = session_id or session

    # Record the newly created tmux session IMMEDIATELY upon creation (before attach daemon)
    # so any crash or failure is tracked and can be rolled back cleanly.
    meta: dict[str, Any] = {
        "name": args.name,
        "tier": "a2" if mode == "ssh" else "b",
        "mode": mode,
        "host": host if mode == "ssh" else "local",
        "socket": sock,
        "owns_socket": owns_socket,
        "session": session,
        "session_id": session_id or None,
        "config_path": conf_arg,
        "ctl_sock": "",
        "daemon_pid": None,
        "daemon_pid_start_ticks": None,
        "daemon_pid_lstart": None,
        "daemon_pid_cmd": None,
        "daemon_unit": None,
        "exit_file": exit_file if mode != "ssh" else None,
        "remote_exit_file": remote_exit_file if mode == "ssh" else None,
        "cols": args.cols,
        "rows": args.rows,
        "input_path": "pending",
    }
    save_session_meta(run_dir, args.name, meta)

    def _record_session(d: dict[str, Any]) -> None:
        if mode == "ssh":
            d["host"] = host
            sess_entry = {"host": host, "socket": sock, "session": session, "session_id": session_id or None}
            if sess_entry not in d["remote_sessions"]:
                d["remote_sessions"].append(sess_entry)
            if owns_socket:
                sock_entry = {"host": host, "socket": sock}
                if sock_entry not in d["remote_sockets"]:
                    d["remote_sockets"].append(sock_entry)
        else:
            sess_entry = {"socket": sock, "session": session, "session_id": session_id or None}
            if sess_entry not in d["local_sessions"]:
                d["local_sessions"].append(sess_entry)
            if owns_socket and sock not in d["local_sockets"]:
                d["local_sockets"].append(sock)

    update_manifest(run_dir, _record_session)

    try:
        daemon_pid, unit_name, ctl_sock, pid_identity = _start_attach_daemon(
            run_dir, args.name, mode, host, sock, session_target, args.cols, args.rows,
        )
    except Exception as exc:
        # Roll back the newly created tmux session immediately if attach-daemon startup fails.
        run_tmux(mode, host, sock, ["kill-session", "-t", session_target], check=False)
        killed_server = False
        if owns_socket:
            rem = run_tmux(mode, host, sock, ["list-sessions"], check=False)
            if rem.returncode != 0 or not rem.stdout.strip():
                run_tmux(mode, host, sock, ["kill-server"], check=False)
                killed_server = True
        if mode == "ssh" and remote_exit_file:
            subprocess.run(
                ["ssh", *SSH_OPTS, host, f"rm -f -- {shlex.quote(remote_exit_file)}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        _remove_session_from_manifest(
            run_dir,
            name=args.name,
            mode=mode,
            host=host,
            sock=sock,
            session=session,
            session_id=session_id or None,
            killed_server=killed_server,
        )
        session_meta_path(run_dir, args.name).unlink(missing_ok=True)
        sys.stderr.write(f"ERROR: Attach daemon startup failed (rolled back tmux session {session_target}): {exc}\n")
        return 1

    # Wait for attached client registration
    clients: list[str] = []
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        clients = _list_clients(mode, host, sock, session_target)
        if clients:
            break
        time.sleep(0.15)

    meta.update({
        "ctl_sock": ctl_sock,
        "daemon_pid": daemon_pid,
        "daemon_pid_start_ticks": pid_identity.get("pid_start_ticks") or None,
        "daemon_pid_lstart": pid_identity.get("pid_lstart") or None,
        "daemon_pid_cmd": pid_identity.get("pid_cmd") or None,
        "daemon_unit": unit_name,
        "input_path": "attached-pty+send-keys-k" if clients else "pane-fallback",
    })
    save_session_meta(run_dir, args.name, meta)

    def _record_daemon(d: dict[str, Any]) -> None:
        d["attach_daemons"] = [x for x in d["attach_daemons"] if x.get("name") != args.name]
        d["attach_daemons"].append({
            "name": args.name,
            "pid": daemon_pid,
            "pid_start_ticks": pid_identity.get("pid_start_ticks") or None,
            "pid_lstart": pid_identity.get("pid_lstart") or None,
            "pid_cmd": pid_identity.get("pid_cmd") or None,
            "unit": unit_name,
            "ctl_sock": ctl_sock,
        })

    update_manifest(run_dir, _record_daemon)

    if args.wait_ready > 0:
        ok = _wait_tui_ready(meta, args.wait_ready, require_alt_screen=not args.no_alt_screen)
        if not ok:
            cap = _capture(meta, ansi=False)
            sys.stderr.write(f"ERROR: TUI did not become ready within {args.wait_ready}s. Screen:\n{cap}\n")
            return 1
    return 0


def _capture(meta: dict[str, Any], *, ansi: bool = False) -> str:
    cmd = ["capture-pane", "-t", meta["session"], "-p"]
    if ansi:
        cmd.append("-e")
    res = run_tmux(meta["mode"], meta["host"], meta["socket"], cmd, check=False)
    return res.stdout.decode("utf-8", errors="replace")


def _wait_tui_ready(meta: dict[str, Any], timeout: float, *, require_alt_screen: bool = True) -> bool:
    """Reversible readiness check: alt-screen active + rendered non-empty frame + no exit/traceback."""
    deadline = time.monotonic() + timeout
    prev_frame: str | None = None
    while time.monotonic() < deadline:
        rc = _read_exit_file(meta)
        if rc is not None:
            return False
        info = _pane_info(meta["mode"], meta["host"], meta["socket"], meta["session"])
        if not info.get("exists") or info.get("pane_dead"):
            return False
        screen = _capture(meta, ansi=False)
        if "[ara tui exited:" in screen or "Traceback (most recent call last)" in screen:
            return False
        non_empty = [ln for ln in screen.splitlines() if ln.strip()]
        alt_ok = info.get("alternate_on", False) if require_alt_screen else True
        if alt_ok and len(non_empty) >= 3:
            if prev_frame == screen:
                return True
            prev_frame = screen
            time.sleep(0.15)
            continue
        prev_frame = None
        time.sleep(0.25)
    return False


def cmd_keys(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    via = args.via
    if via == "auto":
        via = "pty" if Path(meta["ctl_sock"]).exists() else "pane"

    if via == "pty":
        for idx, tok in enumerate(args.keys):
            raw = encode_key_bytes(tok)
            resp = ctl_request(meta["ctl_sock"], {"op": "write", "data_b64": base64.b64encode(raw).decode("ascii")})
            if not resp.get("ok"):
                sys.stderr.write(f"ERROR: PTY write failed: {resp}\n")
                return 1
            if idx + 1 < len(args.keys) and args.delay_ms > 0:
                time.sleep(args.delay_ms / 1000.0)
        return 0

    if via == "send-keys-k":
        clients = _list_clients(meta["mode"], meta["host"], meta["socket"], meta["session"])
        if not clients:
            sys.stderr.write("ERROR: No attached tmux client available for send-keys -K -c\n")
            return 1
        for idx, tok in enumerate(args.keys):
            res = run_tmux(meta["mode"], meta["host"], meta["socket"], ["send-keys", "-K", "-c", clients[0], tok], check=False)
            if res.returncode != 0:
                sys.stderr.write(res.stderr.decode("utf-8", errors="replace"))
                return res.returncode
            if idx + 1 < len(args.keys) and args.delay_ms > 0:
                time.sleep(args.delay_ms / 1000.0)
        return 0

    res = run_tmux(meta["mode"], meta["host"], meta["socket"], ["send-keys", "-t", meta["session"], *args.keys], check=False)
    if res.returncode != 0:
        sys.stderr.write(res.stderr.decode("utf-8", errors="replace"))
    return res.returncode


def cmd_bytes(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    for idx, seq in enumerate(args.sequences):
        raw = seq.encode("utf-8").decode("unicode_escape").encode("latin1")
        resp = ctl_request(meta["ctl_sock"], {"op": "write", "data_b64": base64.b64encode(raw).decode("ascii")})
        if not resp.get("ok"):
            sys.stderr.write(f"ERROR: PTY write failed: {resp}\n")
            return 1
        if idx + 1 < len(args.sequences) and args.delay_ms > 0:
            time.sleep(args.delay_ms / 1000.0)
    return 0


def cmd_type(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    if args.via != "pane" and Path(meta["ctl_sock"]).exists():
        raw = args.text.encode("utf-8")
        resp = ctl_request(meta["ctl_sock"], {"op": "write", "data_b64": base64.b64encode(raw).decode("ascii")})
        if not resp.get("ok"):
            sys.stderr.write(f"ERROR: PTY write failed: {resp}\n")
            return 1
        return 0
    res = run_tmux(meta["mode"], meta["host"], meta["socket"], ["send-keys", "-t", meta["session"], "-l", args.text], check=False)
    return res.returncode


def cmd_paste(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    payload = Path(args.file).read_bytes()
    res1 = run_tmux(meta["mode"], meta["host"], meta["socket"], ["load-buffer", "-b", "qa", "-"], input_bytes=payload, check=False)
    if res1.returncode != 0:
        sys.stderr.write(res1.stderr.decode("utf-8", errors="replace"))
        return res1.returncode
    res2 = run_tmux(meta["mode"], meta["host"], meta["socket"], ["paste-buffer", "-p", "-b", "qa", "-t", meta["session"]], check=False)
    if res2.returncode != 0:
        sys.stderr.write(res2.stderr.decode("utf-8", errors="replace"))
    return res2.returncode


def cmd_wait(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    pattern = re.compile(args.regex, re.MULTILINE)
    deadline = time.monotonic() + args.secs
    while time.monotonic() < deadline:
        screen = _capture(meta, ansi=False)
        if pattern.search(screen):
            return 0
        time.sleep(0.25)
    sys.stderr.write(f"timeout after {args.secs}s waiting for /{args.regex}/; screen was:\n{_capture(meta, ansi=False)}\n")
    return 1


def _server_is_busy(url: str | None, token: str | None) -> bool | None:
    if not url:
        return None
    req = urllib.request.Request(f"{url.rstrip('/')}/health")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None
    active = data.get("activeThreads") or []
    if active:
        return True
    statuses = data.get("threadStatuses") or {}
    return any(str(v).lower() in ("running", "streaming", "in_progress") for v in statuses.values())


def cmd_idle(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    time.sleep(0.6)
    deadline = time.monotonic() + args.secs
    consecutive_idle = 0
    while time.monotonic() < deadline:
        srv_busy = _server_is_busy(args.url, args.token)
        screen = _capture(meta, ansi=False)
        ui_busy = bool(SPINNER_RE.search(screen))
        if (srv_busy is False or srv_busy is None) and not ui_busy:
            consecutive_idle += 1
            if consecutive_idle >= 2:
                return 0
        else:
            consecutive_idle = 0
        time.sleep(0.35)
    sys.stderr.write(f"still running after {args.secs}s (that may itself be a stuck-run finding)\n")
    return 1


def cmd_shot(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    meta = load_session_meta(run_dir, args.name)
    ev = run_dir / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    ansi_txt = _capture(meta, ansi=True)
    plain_txt = _capture(meta, ansi=False)
    (ev / f"{args.name}-{args.label}.ansi").write_text(ansi_txt, encoding="utf-8")
    (ev / f"{args.name}-{args.label}.txt").write_text(plain_txt, encoding="utf-8")
    sys.stdout.write(plain_txt)
    return 0


def cmd_resize(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    if Path(meta["ctl_sock"]).exists():
        ctl_request(meta["ctl_sock"], {"op": "resize", "cols": args.cols, "rows": args.rows})
    run_tmux(meta["mode"], meta["host"], meta["socket"], ["resize-window", "-t", meta["session"], "-x", str(args.cols), "-y", str(args.rows)], check=False)
    return 0


def cmd_exit_status(args: argparse.Namespace) -> int:
    meta = load_session_meta(Path(args.run_dir).resolve(), args.name)
    info = _pane_info(meta["mode"], meta["host"], meta["socket"], meta["session"])
    screen = _capture(meta, ansi=False) if info.get("exists") else ""
    rc = _read_exit_file(meta)
    if rc is None:
        m = re.search(r"\[ara tui exited:\s*(-?\d+)\]", screen)
        if m:
            rc = int(m.group(1))
    has_tb = "Traceback (most recent call last)" in screen
    out = {
        "exists": info.get("exists", False),
        "alternate_on": info.get("alternate_on", False),
        "pane_dead": info.get("pane_dead", False),
        "exit_code": rc,
        "has_traceback": has_tb,
        "pane_count": _list_panes_count(meta["mode"], meta["host"], meta["socket"], meta["session"]) if info.get("exists") else 0,
        "clients": _list_clients(meta["mode"], meta["host"], meta["socket"], meta["session"]) if info.get("exists") else [],
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    p = session_meta_path(run_dir, args.name)
    if not p.is_file():
        return 0
    meta = json.loads(p.read_text(encoding="utf-8"))
    ctl_sock = meta.get("ctl_sock") or ""
    if ctl_sock and Path(ctl_sock).exists():
        try:
            ctl_request(ctl_sock, {"op": "stop"}, timeout=2.0)
        except OSError:
            pass
    if meta.get("daemon_unit") and shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "stop", meta["daemon_unit"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # Verify PID identity before signaling; NEVER kill a stored PID blindly.
    _stop_pid_verified(
        meta.get("daemon_pid"),
        meta.get("daemon_pid_start_ticks"),
        meta.get("daemon_pid_lstart"),
        meta.get("daemon_pid_cmd") or "_attach-daemon",
    )
    if ctl_sock:
        Path(ctl_sock).unlink(missing_ok=True)
    (run_dir / "tmux" / f"{args.name}.daemon.pid").unlink(missing_ok=True)

    session_target = meta.get("session_id") or meta["session"]
    run_tmux(meta["mode"], meta["host"], meta["socket"], ["kill-session", "-t", session_target], check=False)

    # ONLY call `kill-server` if WE exclusively created this private socket AND it is now empty.
    killed_server = False
    if meta.get("owns_socket") is True:
        rem = run_tmux(meta["mode"], meta["host"], meta["socket"], ["list-sessions"], check=False)
        if rem.returncode != 0 or not rem.stdout.strip():
            run_tmux(meta["mode"], meta["host"], meta["socket"], ["kill-server"], check=False)
            killed_server = True

    if meta["mode"] == "ssh" and meta.get("remote_exit_file"):
        subprocess.run(
            ["ssh", *SSH_OPTS, meta["host"], f"rm -f -- {shlex.quote(meta['remote_exit_file'])}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    _remove_session_from_manifest(
        run_dir,
        name=args.name,
        mode=meta["mode"],
        host=meta["host"],
        sock=meta["socket"],
        session=meta["session"],
        session_id=meta.get("session_id"),
        killed_server=killed_server,
    )
    p.unlink(missing_ok=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Attached-client tmux driver for Ara TUI QA")
    ap.add_argument("--verify-root-table", action="store_true", help="Run Omarchy -T root detector mode and exit")
    ap.add_argument("--local-fixture", action="store_true", help="Use pinned local Omarchy tmux.conf fixture")
    ap.add_argument("--host", default=DEFAULT_HOST, help="Omarchy SSH host")
    ap.add_argument("--via", choices=("pty", "send-keys-k", "both"), default="both", help="Input path for --verify-root-table")
    sub = ap.add_subparsers(dest="cmd")

    p_ver = sub.add_parser("verify-root-table")
    p_ver.add_argument("--local-fixture", action="store_true")
    p_ver.add_argument("--host", default=DEFAULT_HOST)
    p_ver.add_argument("--via", choices=("pty", "send-keys-k", "both"), default="both")
    p_ver.set_defaults(func=cmd_verify_root_table)

    p_ad = sub.add_parser("_attach-daemon")
    p_ad.add_argument("--mode", required=True)
    p_ad.add_argument("--host", required=True)
    p_ad.add_argument("--socket", required=True)
    p_ad.add_argument("--session", default="")
    p_ad.add_argument("--cols", type=int, default=100)
    p_ad.add_argument("--rows", type=int, default=30)
    p_ad.add_argument("--ctl-sock", required=True)
    p_ad.add_argument("--pty-log", default="")
    p_ad.set_defaults(func=cmd_attach_daemon)

    p_st = sub.add_parser("start")
    p_st.add_argument("run_dir")
    p_st.add_argument("name")
    p_st.add_argument("--mode", choices=("ssh", "local-fixture", "local-clean"), default="local-clean")
    p_st.add_argument("--host", default=DEFAULT_HOST)
    p_st.add_argument("--socket", default="")
    p_st.add_argument("--cols", type=int, default=100)
    p_st.add_argument("--rows", type=int, default=30)
    p_st.add_argument("--command", required=True)
    p_st.add_argument("--wait-ready", type=float, default=45.0)
    p_st.add_argument("--no-alt-screen", action="store_true")
    p_st.set_defaults(func=cmd_start)

    p_k = sub.add_parser("keys")
    p_k.add_argument("run_dir")
    p_k.add_argument("name")
    p_k.add_argument("--via", choices=("auto", "pty", "send-keys-k", "pane"), default="auto")
    p_k.add_argument("--delay-ms", type=int, default=40)
    p_k.add_argument("keys", nargs="+")
    p_k.set_defaults(func=cmd_keys)

    p_b = sub.add_parser("bytes")
    p_b.add_argument("run_dir")
    p_b.add_argument("name")
    p_b.add_argument("--delay-ms", type=int, default=40)
    p_b.add_argument("sequences", nargs="+")
    p_b.set_defaults(func=cmd_bytes)

    p_t = sub.add_parser("type")
    p_t.add_argument("run_dir")
    p_t.add_argument("name")
    p_t.add_argument("--via", choices=("auto", "pty", "pane"), default="auto")
    p_t.add_argument("text")
    p_t.set_defaults(func=cmd_type)

    p_p = sub.add_parser("paste")
    p_p.add_argument("run_dir")
    p_p.add_argument("name")
    p_p.add_argument("file")
    p_p.set_defaults(func=cmd_paste)

    p_w = sub.add_parser("wait")
    p_w.add_argument("run_dir")
    p_w.add_argument("name")
    p_w.add_argument("regex")
    p_w.add_argument("secs", nargs="?", type=float, default=60.0)
    p_w.set_defaults(func=cmd_wait)

    p_i = sub.add_parser("idle")
    p_i.add_argument("run_dir")
    p_i.add_argument("name")
    p_i.add_argument("secs", nargs="?", type=float, default=300.0)
    p_i.add_argument("--url", default=os.environ.get("ARA_QA_URL", ""))
    p_i.add_argument("--token", default=os.environ.get("ARA_QA_TOKEN", ""))
    p_i.set_defaults(func=cmd_idle)

    p_sh = sub.add_parser("shot")
    p_sh.add_argument("run_dir")
    p_sh.add_argument("name")
    p_sh.add_argument("label")
    p_sh.set_defaults(func=cmd_shot)

    p_r = sub.add_parser("resize")
    p_r.add_argument("run_dir")
    p_r.add_argument("name")
    p_r.add_argument("cols", type=int)
    p_r.add_argument("rows", type=int)
    p_r.set_defaults(func=cmd_resize)

    p_es = sub.add_parser("exit-status")
    p_es.add_argument("run_dir")
    p_es.add_argument("name")
    p_es.set_defaults(func=cmd_exit_status)

    p_sp = sub.add_parser("stop")
    p_sp.add_argument("run_dir")
    p_sp.add_argument("name")
    p_sp.set_defaults(func=cmd_stop)

    return ap


def main() -> int:
    ap = build_parser()
    args = ap.parse_args()
    if args.verify_root_table:
        return cmd_verify_root_table(args)
    if not hasattr(args, "func"):
        ap.print_help()
        return 2
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
