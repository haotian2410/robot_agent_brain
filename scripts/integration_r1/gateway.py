"""Serve an unmodified, pinned WebEditor distribution from an isolated state root."""

import argparse
import os
import sys
from pathlib import Path

from aiohttp import web


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("distribution", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("--port", type=int, default=18659)
    parser.add_argument("--brain", type=int, default=18651)
    parser.add_argument("--ols", type=int, default=18650)
    args = parser.parse_args()
    root = args.distribution.resolve()
    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(root))
    from gateway_auth import RedactedAccessLogger
    from local_gateway import create_app, load_constant_config

    cfg = load_constant_config(root / "config/constant_config.json")
    cfg["gateway"].update(host="127.0.0.1", port=args.port)
    cfg.update(
        browser_request_timeout_seconds=55,
        capture_timeout_seconds=65,
        agent_request_timeout_seconds=75,
        agent_service_url=f"http://127.0.0.1:{args.brain}",
        library_server_url=f"http://127.0.0.1:{args.ols}",
    )
    # The local QA identity has a disposable events database. Keep the
    # packaged quotas and normal XAuth settings on the user-facing stack.
    if (
        os.environ.get("XAUTH_BASE_URL") == "http://127.0.0.1:18658"
        and state.parent.name == "accept"
    ):
        cfg["agent_command_daily_limit"] = {"default": 120}
    app = create_app(
        cfg,
        state_path=state / "gateway_state.json",
        events_db_path=state / "runtime_events.sqlite3",
    )
    web.run_app(
        app, host="127.0.0.1", port=args.port, access_log_class=RedactedAccessLogger
    )


if __name__ == "__main__":
    main()
