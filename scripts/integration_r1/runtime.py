"""Manage just the loopback integration stack owned by this checkout.

Uses the system Python standard library and named tmux sessions. QA identities,
acceptance profiles and other development processes are never started here.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import socket
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

PROJECT = Path(__file__).resolve().parents[2]
TMUX = ("tmux", "-L", "brain411r1")
# Order is significant at startup, reversed at shutdown.
UNITS = {
    "emb": (18660, "emb", "/health"),
    "qwen": (18667, "final27", "/health"),
    "ols-live": (18650, "ols-live", "/list?type=scene&uid=0"),
    "live-brain": (18651, "live-brain", "/brainCapabilities"),
    "live-web": (18659, "live-web", "/api/auth/bootstrap"),
}
PROFILES = ("execution", "preview", "legacy")
WEB = build_opener(ProxyHandler({}))


def tmux(*cmd):
    return subprocess.run([*TMUX, *cmd], capture_output=True, text=True, check=False)


def pane(name):
    out = tmux("list-panes", "-t", "=" + name, "-F", "#{pane_pid}")
    if out.returncode:
        return None
    return int(out.stdout.strip())


def owner(root, name):
    pid = pane(name)
    if not pid:
        return None
    port, log, _ = UNITS[name]
    proc = Path("/proc") / str(pid)
    args = (proc / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
    cwd = proc.joinpath("cwd").resolve()
    expected_cwd = root / "stack/ols-live" if name == "ols-live" else PROJECT
    stdout = proc.joinpath("fd/1").resolve()
    if cwd != expected_cwd or stdout != root / "logs" / (log + ".log"):
        raise SystemExit(f"Refusing to manage another workspace's {name} (pid {pid})")
    if "--port" not in args or args[args.index("--port") + 1] != str(port):
        raise SystemExit(f"Unrecognized {name} service on port {port}")
    if name in {"live-web", "ols-live"}:
        env = (proc / "environ").read_bytes().split(b"\0")
        if any(v.startswith(b"XAUTH_BASE_URL=") and b":18658" in v for v in env):
            raise SystemExit(
                "A test identity provider is active. Refusing a live stack operation."
            )
    return pid


def get(port, path):
    with WEB.open(f"http://127.0.0.1:{port}{path}", timeout=4) as resp:
        return json.loads(resp.read())


def healthy(name):
    port, _, path = UNITS[name]
    try:
        payload = get(port, path)
    except (URLError, OSError, ValueError):
        return False
    if name in {"emb", "qwen"}:
        return payload.get("status") == "ok"
    if name == "ols-live":
        return bool(payload.get("items"))
    if name == "live-brain":
        return payload.get("protocol") == "brain-web/2"
    return isinstance(payload, dict) and bool(payload)


def wait_ready(root, name):
    end = time.monotonic() + 150
    while time.monotonic() < end:
        if not pane(name):
            break
        if healthy(name) and owner(root, name):
            return
        time.sleep(0.4)
    raise SystemExit(f"{name} not ready. Inspect {root}/logs/{UNITS[name][1]}.log")


def free(port):
    with socket.socket() as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", port)) != 0


def idle(root):
    db = root / "live/brain/agent_tasks.sqlite3"
    if db.exists():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            if con.execute("SELECT count(*) FROM tasks WHERE terminal=0").fetchone()[0]:
                raise SystemExit(
                    "Active task in the live ledger. Finish the turn before switching profiles."
                )


def active_profile(root):
    pid = owner(root, "live-brain")
    if not pid:
        return None
    args = Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")
    cfg = Path(args[args.index("--config") + 1])
    if cfg.parent != root / "live" or cfg.stem not in PROFILES:
        raise SystemExit("Not a live configuration")
    return cfg.stem


def start(root, name, profile):
    if owner(root, name):
        wait_ready(root, name)
        return
    port, script, _ = UNITS[name]
    if not free(port):
        raise SystemExit(f"Port {port} in use, no process changed on that port")
    args = ["bash", str(root / "run" / (script + ".sh"))]
    if name == "live-brain":
        args.append(profile)
    p = tmux(
        "new-session", "-d", "-s", name, "-c", str(PROJECT), "exec " + shlex.join(args)
    )
    if p.returncode:
        raise SystemExit(p.stderr)
    wait_ready(root, name)


def stop(root, name):
    pid = owner(root, name)
    if not pid:
        return
    os.kill(pid, signal.SIGTERM)
    limit = time.monotonic() + 50
    while pane(name) == pid and time.monotonic() < limit:
        time.sleep(0.2)
    if pane(name):
        raise SystemExit(f"{name} has not exited cleanly. No escalation attempted.")


def status(root):
    for name, (port, _, _) in UNITS.items():
        pid = owner(root, name)
        state = ("ready" if healthy(name) else "not ready") if pid else "stopped"
        print(f"{name:12} port {port} pid {pid or '-'!s:>8}  {state}")
    if profile := active_profile(root):
        print("Brain profile", profile)
    if owner(root, "live-web"):
        print("http://127.0.0.1:18659/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("action", choices=("status", "start", "switch", "stop"))
    ap.add_argument("profile", choices=PROFILES, nargs="?")
    args = ap.parse_args()
    root = args.root.resolve(strict=True)
    if (
        root.parent != PROJECT / "var/integration-r1"
        or not (root / "live/execution.json").is_file()
    ):
        ap.error("Select this checkout's pinned integration directory")
    if args.action == "status":
        status(root)
        return
    if pane("login") or pane("acceptance") or pane("gate"):
        raise SystemExit("Finish disposable acceptance sessions first")
    if args.action == "stop":
        idle(root)
        if pane("benchmark") or pane("history"):
            raise SystemExit("Shared model ports in use by the integration checks")
        for name in reversed(UNITS):
            stop(root, name)
        status(root)
        return
    if (
        ":18658" in os.getenv("XAUTH_BASE_URL", "")
        or ":18658" in tmux("show-environment", "-g", "XAUTH_BASE_URL").stdout
    ):
        ap.error("Refusing the QA authentication endpoint")
    current = active_profile(root)
    profile = args.profile or current or "execution"
    if args.action == "switch":
        if not args.profile:
            ap.error("Select a profile")
        if current != profile:
            idle(root)
            stop(root, "live-brain")
    elif current and current != profile:
        ap.error("Use switch to change a running Brain")
    for name, (port, _, _) in UNITS.items():
        if not owner(root, name) and not free(port):
            raise SystemExit(f"Unmanaged process on port {port}. Leaving it untouched.")
    for name in UNITS:
        start(root, name, profile)
    status(root)


if __name__ == "__main__":
    main()
