"""Shared workspace boundary. Sessions resolve their world on the server only."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from .store import WorldError, WorldStore
from .types import Key


class Principal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    robot_id: Key
    token: SecretStr = Field(min_length=24)
    # A controller without a session grant belongs only to the physical workspace.
    sim_session: Key | None = None


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graph_first: bool = Field(default=True, strict=True)
    database: Path
    world_id: Key = Field(pattern=r"^[A-Za-z0-9_-]+$", max_length=128)
    robot_id: Key
    brain_token: SecretStr = Field(min_length=24)
    controllers: list[Principal] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique(self):
        keys = [
            s.get_secret_value()
            for s in [self.brain_token] + [p.token for p in self.controllers]
        ]
        if (
            len(keys) != len(set(keys))
            or self.world_id.startswith("sim-")
            or any(not k.isascii() or any(c.isspace() for c in k) for k in keys)
        ):
            raise ValueError("invalid_world_credentials")
        return self


class Worlds:
    private_api = True

    def __init__(self, path):
        path = Path(path).resolve()
        self.config = Settings.model_validate_json(path.read_text())
        self.robot_id = self.config.robot_id
        self._open((path.parent / self.config.database).resolve())
        self.store.ensure(self.config.world_id)

    def _open(self, path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = WorldStore(self.path)
        self.media = self.path.with_suffix(".media")
        # The binding file is separate so creating a generation cannot deadlock
        # a writer on the actual graph. One running task per simulation session.
        self.bindings = self.path.with_suffix(".bindings.sqlite3")
        with closing(sqlite3.connect(self.bindings)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS sim(
            workspace TEXT, sid TEXT, scene INTEGER, version INTEGER, generation TEXT,
            wid TEXT UNIQUE, PRIMARY KEY(workspace,sid))""")

    def current_world(self, mode, sid):
        """Read the session scope without opening a new generation or creating a graph."""
        if mode == "sim_vision":
            return self.active(sid)
        if mode == "real":
            return self.real_world(sid)
        raise ValueError("invalid_camera_world")

    def real_world(self, sid):
        return self.config.world_id

    def active(self, sid):
        with closing(sqlite3.connect(self.bindings)) as db:
            row = db.execute(
                "SELECT wid FROM sim WHERE workspace=? AND sid=?",
                (self.config.world_id, sid),
            ).fetchone()
            return row[0] if row else None

    def bind(self, mode, sid, scene=None, generation=None):
        if mode == "real":
            return self.real_world(sid)
        if mode != "sim_vision" or scene is None:
            raise ValueError("invalid_camera_world")
        key = (self.config.world_id, sid)
        with closing(sqlite3.connect(self.bindings, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT scene,version,generation,wid FROM sim WHERE workspace=? AND sid=?",
                key,
            ).fetchone()
            version = scene.scene_version or 0
            if (
                old
                and old[0] == scene.scene_id
                and version >= old[1]
                and generation in (None, old[2])
            ):
                db.execute(
                    "UPDATE sim SET version=? WHERE workspace=? AND sid=?",
                    (version, *key),
                )
                return old[3]
            if old:
                self.store.retire(old[3])
            wid = "sim-" + uuid4().hex
            self.store.ensure(wid, mode)
            db.execute(
                "INSERT OR REPLACE INTO sim VALUES(?,?,?,?,?,?)",
                (*key, scene.scene_id, version, generation, wid),
            )
            return wid

    def brain_auth(self, header):
        return secrets.compare_digest(
            header.encode(),
            ("Bearer " + self.config.brain_token.get_secret_value()).encode(),
        )

    def authorize(self, header, wid):
        if self.brain_auth(header):
            if wid == self.config.world_id or self.is_active_sim(wid):
                return "brain", self.robot_id
            raise WorldError("workspace_denied", 403)
        for p in self.config.controllers:
            if secrets.compare_digest(
                header.encode(), ("Bearer " + p.token.get_secret_value()).encode()
            ):
                grant = (
                    self.active(p.sim_session)
                    if p.sim_session
                    else self.config.world_id
                )
                if grant != wid:
                    raise WorldError("workspace_denied", 403)
                return "control", p.robot_id
        raise WorldError("authorization_required", 401)

    def is_active_sim(self, wid):
        with closing(sqlite3.connect(self.bindings)) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM sim WHERE workspace=? AND wid=?",
                    (self.config.world_id, wid),
                ).fetchone()
            )


class SessionWorlds(Worlds):
    """Local R1 camera memory. No authority to join different real sessions."""

    private_api = False

    def __init__(self, output):
        self.robot_id = "local"
        self.config = SimpleNamespace(world_id="sessions", graph_first=True)
        self._open(Path(output).resolve() / "camera-memory" / "state.sqlite3")

    def real_world(self, sid):
        return "real-" + hashlib.sha256(sid.encode()).hexdigest()

    def bind(self, mode, sid, scene=None, generation=None):
        if mode != "real":
            return super().bind(mode, sid, scene, generation)
        wid = self.real_world(sid)
        self.store.ensure(wid, mode)
        return wid


def configure(config):
    """Resolve identically in the HTTP supervisor and every process worker."""
    if getattr(config, "world_config", None):
        return Worlds(config.world_config)
    if getattr(config, "semantic_bundle", None) and getattr(
        config, "camera_graph_enabled", True
    ):
        return SessionWorlds(config.output_dir)
    return None
