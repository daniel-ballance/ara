#!/usr/bin/env python3
"""Mint a T3 Code pairing token locally and pair Simulator Safari or T3 Code Native via agent-device."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def mint_pair(base_dir: str, label: str) -> tuple[str, str, str]:
    res = run(["t3", "pair", "--base-dir", base_dir, "--label", label])
    out = res.stdout + "\n" + res.stderr
    url_m = re.search(r"Pairing URL:\s*(\S+)", out)
    tok_m = re.search(r"Token:\s*(\S+)", out)
    host_m = re.search(r"https?://([^/\s]+)/pair", out)
    if not url_m or not tok_m or not host_m:
        raise RuntimeError("Could not parse Pairing URL / Token from `t3 pair` output.")
    return url_m.group(1), tok_m.group(1), host_m.group(1)


def find_ref(snapshot_text: str, *needles: str, allow_disabled: bool = False) -> str | None:
    for needle in needles:
        for line in snapshot_text.splitlines():
            if not allow_disabled and "[disabled]" in line:
                continue
            if needle in line:
                return line.split()[0]
    return None


def pair_safari(ad: str, base_dir: str, label: str) -> None:
    pairing_url, _, _ = mint_pair(base_dir, label)
    redacted = re.sub(r"token=\S+", "token=<REDACTED>", pairing_url)
    print(f"Pairing Simulator Safari via {redacted}")
    run([ad, "open", "com.apple.mobilesafari"])
    run([ad, "open", "com.apple.mobilesafari", pairing_url])
    time.sleep(2.5)
    print("Safari pairing URL opened.")


def pair_native(ad: str, base_dir: str, label: str, bundle_id: str) -> None:
    _, token, host_port = mint_pair(base_dir, label)
    print(f"Pairing {bundle_id} against {host_port} (token redacted)")
    run([ad, "open", bundle_id, "--relaunch"])
    time.sleep(2.0)

    def snap() -> str:
        return run([ad, "snapshot", "-i"]).stdout

    s = snap()
    addr_needles = ('"192.168.1.100:3773"', '[text-field] "Address"')
    code_needles = ('"Pairing code"', '[text-field] "Code"')
    addr_ref = find_ref(s, *addr_needles)
    if not addr_ref:
        # On narrow/wide layouts, "Add environment" may still be closed or animating
        add_btn = find_ref(s, '[button] "Add environment"')
        if not add_btn:
            settings_btn = find_ref(s, '[button] "Settings"')
            if settings_btn:
                run([ad, "press", settings_btn, "--settle"])
                s = snap()
                if 'Environments, 0"' not in s and 'Environments, ' in s:
                    print("Native app already has a paired environment; skipping.")
                    return
                env_btn = find_ref(s, '"Environments,')
                if env_btn:
                    run([ad, "press", env_btn, "--settle"])
                    time.sleep(0.8)
                    s = snap()
                    add_btn = find_ref(s, '[button] "Add environment"')

        if add_btn:
            run([ad, "press", add_btn, "--settle"])
            for _ in range(5):
                time.sleep(0.6)
                s = snap()
                addr_ref = find_ref(s, *addr_needles)
                if addr_ref:
                    break

    if not addr_ref:
        raise RuntimeError("Could not locate Address text field in Add environment sheet.")
    run([ad, "fill", addr_ref, host_port, "--settle"])

    s = snap()
    code_ref = find_ref(s, *code_needles)
    if not code_ref:
        raise RuntimeError("Could not locate Pairing code text field in Add environment sheet.")
    run([ad, "fill", code_ref, token, "--settle"])

    s = snap()
    submit_ref = find_ref(s, '[button] "Add environment"')
    if not submit_ref:
        raise RuntimeError("Could not locate submit button after filling pairing code.")
    run([ad, "press", submit_ref, "--settle"])
    time.sleep(2.5)
    after = snap()
    if "MobileSecureStorageError" in after:
        raise RuntimeError("Keychain read/write failed; rebuild T3Code.app with `sim-host.sh t3-rebuild`.")
    print("Native app paired successfully.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Pair T3 Code Safari or Native app on an open Simulator.")
    parser.add_argument("--agent-device", required=True, help="Exact agent-device binary path from device_open.")
    parser.add_argument("--target", choices=("safari", "native", "both"), required=True)
    parser.add_argument("--base-dir", default=str(Path.home() / ".t3"))
    parser.add_argument("--label", default="iOS Simulator Benchmark")
    parser.add_argument("--bundle-id", default=os.environ.get("ARA_T3_SIM_BUNDLE_ID", "com.local.t3code.sim"))
    args = parser.parse_args()

    if args.target in ("safari", "both"):
        pair_safari(args.agent_device, args.base_dir, f"{args.label} (Safari)")
    if args.target in ("native", "both"):
        pair_native(args.agent_device, args.base_dir, f"{args.label} (Native)", args.bundle_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
