"""Authenticated loopback API. Tokens identify the workspace, source and robot."""

from __future__ import annotations

import asyncio
import base64
from uuid import uuid4

from aiohttp import web
from PIL import UnidentifiedImageError
from pydantic import Field, ValidationError

from ..v4.vision import RealVisionProvider
from .perception import keep_rgb, saved_image
from .placement import suggest
from .store import WorldError
from .types import Id, Key, Num, Record


class Member(Record):
    item_id: Id
    support_id: Id
    reference_id: Id | None = None


class PlacementRequest(Record):
    robot_id: Key
    observation_id: Key
    base_revision: Num
    instruction: str = Field(min_length=1, max_length=20000, pattern=r"\S")
    members: list[Member] = Field(min_length=1, max_length=100)


def placement(service, wid, body):
    worlds = service.worlds
    req = PlacementRequest.model_validate(body)
    snap = worlds.store.snapshot(wid)
    robot = snap["robots"].get(req.robot_id, {})
    if (
        snap["retired"]
        or snap["world_revision"] != req.base_revision
        or robot.get("observation_id") != req.observation_id
    ):
        raise WorldError("stale_view")
    image = saved_image(worlds.media, wid, robot["image_ref"])
    folder = worlds.media / "proposals" / uuid4().hex
    folder.mkdir(parents=True, exist_ok=True)
    points = suggest(
        service.app.provider,
        folder,
        image,
        snap,
        req.robot_id,
        req.instruction,
        [m.model_dump(exclude_none=True) for m in req.members],
    )
    current = worlds.store.snapshot(wid)
    if current["retired"] or current["world_revision"] != req.base_revision:
        raise WorldError("stale_view")
    return {
        "world_id": wid,
        "world_revision": req.base_revision,
        "observation_id": req.observation_id,
        "status": "review_required",
        "executed": False,
        "dispatchable": False,
        "placements": points,
    }


def handle(service, wid, action, query, body, source, rid):
    worlds = service.worlds
    store = worlds.store
    if body is None:
        if action == "events":
            return {
                "world_id": wid,
                "events": store.events(
                    wid,
                    after=int(query.get("after", 0)),
                    limit=int(query.get("limit", 100)),
                ),
            }
        data = store.snapshot(wid)
        if action == "entities":
            rows = data["entities"]
            if "entity_id" in query:
                ids = {int(k) for k in query["entity_id"].split(",")}
                rows = [e for e in rows if e["entity_id"] in ids]
            if "kind" in query:
                rows = [e for e in rows if e["kind"] == query["kind"]]
            if "region_id" in query:
                rows = [
                    e
                    for e in rows
                    if e["location"].get("region_id") == query["region_id"]
                ]
            data["entities"] = rows
        return data
    if not isinstance(body, dict) or body.get("robot_id") != rid:
        raise WorldError("robot_denied", 403)
    if action == "placement":
        if worlds.config.graph_first:
            raise WorldError("placement_request_disabled", 409)
        return placement(service, wid, body)
    if body.get("source") != source:
        raise WorldError("source_denied", 403)
    if action == "observations":
        if body.setdefault("event_type", "observation") != "observation":
            raise WorldError("invalid_observation", 422)
        if "image_base64" in body:
            changes = body["changes"]
            try:
                frame = RealVisionProvider(
                    base64.b64decode(body.pop("image_base64"), validate=True),
                    changes["camera_id"],
                )
            except OSError as exc:
                raise WorldError("invalid_image", 422) from exc
            for field in ("image_size", "image_ref"):
                value = frame.meta["image_sha256" if field == "image_ref" else field]
                if changes.setdefault(field, value) != value:
                    raise WorldError("image_mismatch", 422)
            return store.apply(
                wid, body, persist_image=lambda: keep_rgb(worlds.media, wid, frame.rgb)
            )
    elif body.get("event_type") == "observation":
        raise WorldError("use_observations_endpoint", 422)
    return store.apply(wid, body)


def register(app, service):
    worlds = service.worlds

    async def handler(request):
        wid = request.match_info["wid"]
        action = request.match_info.get("action", "")
        try:
            source, robot = worlds.authorize(
                request.headers.get("Authorization", ""), wid
            )
            body = await request.json() if request.method == "POST" else None
            if request.method == "POST" and not isinstance(body, dict):
                raise WorldError("invalid_event", 422)
            data = await asyncio.to_thread(
                handle, service, wid, action, dict(request.query), body, source, robot
            )
            return web.json_response(data)
        except WorldError as exc:
            return web.json_response({"error": exc.code}, status=exc.status)
        except (
            ValidationError,
            TypeError,
            ValueError,
            KeyError,
            UnidentifiedImageError,
        ):
            return web.json_response({"error": "invalid_world_request"}, status=422)

    app.router.add_get("/worlds/{wid}", handler)
    app.router.add_get("/worlds/{wid}/{action:entities|events}", handler)
    app.router.add_post("/worlds/{wid}/{action:observations|events|placement}", handler)
