"""Isolated Task receiver: validates and looks up references. No motion interfaces."""

import argparse
import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from jsonschema import ValidationError

# A portable kit can run next to the published schema without a Brain checkout.
schema = Path(__file__).resolve().parents[1] / "task_handoff.schema.json"
if schema.exists():
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(json.loads(schema.read_text()))

    def validate_handoff(data):
        validator.validate(data)
        seen = set()
        for cmd in data["commands"]:
            if cmd["command_id"] in seen or not set(cmd["depends_on"]) <= seen:
                raise ValueError("invalid_command_dependencies")
            seen.add(cmd["command_id"])
else:
    from robot_agent_brain.world.handoff import validate_handoff


def refs(obj):
    if isinstance(obj, list):
        for v in obj:
            yield from refs(v)
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("entity_id", "reference_id") and v is not None:
                yield v
            else:
                yield from refs(v)


def create_url(base):
    parts = urlsplit(base)
    if (
        parts.scheme != "http"
        or parts.hostname != "127.0.0.1"
        or parts.path
        or parts.username
        or parts.password
    ):
        raise ValueError("loopback_only")
    return base


def create_app(folder, base, token, receiver_token, robot):
    create_url(base)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    db = folder / "mock.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, payload TEXT, receipt TEXT)"
        )
    app = web.Application()

    async def accept(request):
        if not secrets.compare_digest(
            request.headers.get("Authorization", "").encode(),
            ("Bearer " + receiver_token).encode(),
        ):
            raise web.HTTPUnauthorized()
        try:
            payload = await request.json()
            validate_handoff(payload)
            wid = payload["world_id"]
            if (
                payload["robot_id"] != robot
                or not wid
                or not all(c.isascii() and (c.isalnum() or c in "-_") for c in wid)
            ):
                raise web.HTTPForbidden()
        except (ValueError, ValidationError, TypeError):
            raise web.HTTPUnprocessableEntity()
        canonical = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, allow_nan=False
        )
        rid = payload["request_id"]

        def previous(conn):
            row = conn.execute(
                "SELECT payload,receipt FROM tasks WHERE id=?", (rid,)
            ).fetchone()
            if row:
                if row[0] != canonical:
                    raise web.HTTPConflict(text="request_conflict")
                return web.json_response(
                    dict(json.loads(row[1]), duplicate=True), status=202
                )

        with closing(sqlite3.connect(db)) as conn:
            existing = previous(conn)
            if existing is not None:
                return existing
        ids = sorted(set(refs(payload)))
        async with httpx.AsyncClient(
            trust_env=False, headers={"Authorization": "Bearer " + token}
        ) as client:
            result = await client.get(
                base + "/worlds/" + wid + "/entities",
                params={"entity_id": ",".join(map(str, ids))} if ids else {},
            )
        if result.status_code != 200:
            raise web.HTTPConflict(text="world_unavailable")
        state = result.json()
        if payload["world_revision"] != state["world_revision"] or state["retired"]:
            raise web.HTTPConflict(text="stale_world")
        if set(ids) - {
            e["entity_id"] for e in state["entities"] if e["state"] == "confirmed"
        }:
            raise web.HTTPConflict(text="binding_changed")
        view = state["robots"].get(robot, {})
        for command in payload["commands"]:
            p = command["parameters"]
            place = p.get("PlaceOn", p)
            point = place.get("placement_2d")
            if point and (
                point["observation_id"] != view.get("observation_id")
                or point["camera_id"] != view.get("camera_id")
                or point["image_sha256"] != view.get("image_ref")
                or point["support_id"] != place.get("entity_id")
                or point["item_id"]
                != p.get("PickUp", p.get("source", {})).get("entity_id")
            ):
                raise web.HTTPConflict(text="stale_point")
        receipt = {
            "request_id": rid,
            "world_id": wid,
            "world_revision": state["world_revision"],
            "looked_up": ids,
            "received": True,
            "duplicate": False,
            "dispatchable": False,
            "executed": False,
        }
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = previous(conn)
            if existing is not None:
                return existing
            conn.execute(
                "INSERT INTO tasks VALUES(?,?,?)", (rid, canonical, json.dumps(receipt))
            )
        return web.json_response(receipt, status=202)

    app.router.add_post("/tasks", accept)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--port", type=int, default=18842)
    parser.add_argument("--base", default="http://127.0.0.1:18841")
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text())
    web.run_app(
        create_app(args.config.parent, args.base, **cfg),
        host="127.0.0.1",
        port=args.port,
    )
