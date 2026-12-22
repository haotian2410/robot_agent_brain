"""Run the installed, unmodified WebEditor with private state, event DB and loopback Brain."""
from pathlib import Path
import argparse
import os
import sys

from aiohttp import web

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--web-root", required=True, type=Path)
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--gateway-port", type=int, default=os.environ.get("FUSION_GATEWAY_PORT", 8098))
    ap.add_argument("--brain-port", type=int, default=os.environ.get("FUSION_BRAIN_PORT", 8501))
    opts = ap.parse_args()
    if opts.gateway_port == opts.brain_port or not all(0 < p < 65536 for p in (opts.gateway_port, opts.brain_port)):
        ap.error("Expected two distinct TCP ports in [1,65535]")
    web_root = opts.web_root.resolve()
    data = opts.run.resolve() / "gateway"
    data.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(web_root))
    from local_gateway import create_app, load_constant_config
    from gateway_auth import RedactedAccessLogger

    cfg = load_constant_config(web_root / "config/constant_config.json")
    cfg["gateway"].update(host="127.0.0.1", port=opts.gateway_port)
    # Large multi-robot scenes can take >15 s to upload and rasterize on
    # software WebGL. One wait per request, never reissue uncertain writes.
    cfg.update(browser_request_timeout_seconds=55, capture_timeout_seconds=65,
               agent_request_timeout_seconds=75)
    cfg["agent_service_url"] = f"http://127.0.0.1:{opts.brain_port}"
    cfg["library_server_url"] = "http://127.0.0.1:8000"
    app = create_app(cfg, state_path=data / "gateway_state.json",
                     events_db_path=data / "runtime_events.sqlite3")
    web.run_app(app, host="127.0.0.1", port=opts.gateway_port, access_log_class=RedactedAccessLogger)

if __name__ == "__main__":
    main()
