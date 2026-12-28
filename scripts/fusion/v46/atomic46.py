"""A private, per-instruction transaction for the isolated experimental Gateway.

A multi-step fallback can publish more than one intermediate scene to its own
transactional view. No intermediate version is the public site. Only this
single-client, simulation-only experiment uses these local snapshots.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
from shutil import copytree
from uuid import uuid4

from paths46 import read, save, digest
from service46 import EMPTY, Lab, World, digest as site_digest, validate_web_scene
from ols46 import UNSUPPORTED


def publish(path: Path, value: dict):
    """Replace the whole receipt. A reader sees the old or the new snapshot."""
    tmp = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    save(tmp, value)
    os.replace(tmp, path)


@contextmanager
def session_lease(directory):
    """Serialize access before reading the public version or replaying a receipt.

    The lock is released on process exit. A pending marker is intentionally
    separate, so a crash after preparation still requires reconciliation.
    """
    with (directory / ".session.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("task_busy") from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def excluded(result, writes):
    if (result.get("error") or {}).get("code") == UNSUPPORTED:
        return True
    # A clarification with no intermediate effects still belongs in dialogue
    # memory. An incomplete turn must not expose a successful editing prefix.
    return bool(writes) and (
        result.get("outcome") in ("failed", "clarification_required")
        or result.get("error")
        or result.get("run_status") in ("failed", "blocked")
    )


class AtomicLab(Lab):
    """Keep the real service and request store. Isolate staged scenes and session files."""

    def close(self):
        self.svc.probe_client.close()
        super().close()

    @property
    def current(self):
        return self.work / "published" / self.sid / "current.json"

    def start(self, scene=EMPTY, sid=None):
        if sid is not None:
            if len(sid) != 32 or not all(c in "0123456789abcdef" for c in sid):
                raise ValueError("invalid_session")
            path = self.work / "published" / sid
            if (path / "in_flight.json").exists():
                raise RuntimeError("transaction_requires_reconciliation")
            if not (path / "current.json").exists():
                raise ValueError("no_committed_site")
            expected = read(path / "current.json")
            if expected["scene"] != scene:
                raise ValueError("scene_version_conflict")
        own = super().start(scene, sid=sid)
        if sid is None:
            assert not self.current.exists()
            publish(
                self.current,
                dict(scene=self.world.world(), next_id=self.world.next_id, revision=0, last_edit=None),
            )
        else:
            self.world.next_id = expected["next_id"]
        return own

    def _checkpoint(self, folder):
        # Copy just the current trial session, never a user DB or another
        # session. Production journals and other runs are outside this root.
        state = [(self.svc.output / self.sid, "service"), (self.work / "tx" / self.sid, "transactions")]
        for src, label in state:
            if not src.resolve().is_relative_to(self.work.resolve()):
                raise RuntimeError("untrusted_session_path")
            if src.is_dir():
                copytree(src, folder / ("prior-" + label))
        return state

    def _discard(self, folder, state, pre):
        self.svc.app.sessions.pop(self.sid, None)
        for src, label in state:
            if src.exists():
                src.rename(folder / ("aborted-" + label))
            prior = folder / ("prior-" + label)
            if prior.exists():
                prior.rename(src)
        self.world = World(pre["scene"], self.colors)
        self.world.next_id = pre["next_id"]

    def _denied_result(self, r):
        actual = r["result"]
        error = actual.get("error") or {"code": "transaction_incomplete"}
        previous = r["before"]
        code = error["code"]
        language = actual.get("response_language", "zh-CN")
        if str(language).lower().startswith("en"):
            reply = (
                "This asset does not support recoloring. The scene is unchanged."
                if code == UNSUPPORTED
                else "The request was incomplete. The scene is unchanged."
            )
        else:
            reply = (
                "当前 OLS 资产不支持改色，本轮未修改场景。"
                if code == UNSUPPORTED
                else "本轮指令未完成，场景保持原状。"
            )
        return {
            **{
                k: actual[k]
                for k in (
                    "taskID",
                    "sessionID",
                    "request_id",
                    "turn_kind",
                    "report_version",
                    "session_id",
                    "scene_source",
                    "response_language",
                    "metrics",
                )
                if k in actual
            },
            "outcome": "failed",
            "run_status": "blocked",
            "turn_status": "rejected",
            "scene_commit_status": "not_committed",
            "executed": False,
            "dispatchable": False,
            "sceneDigest": site_digest(validate_web_scene(previous)),
            "scene_id": previous["scene_id"],
            "scene_version": previous["scene_version"],
            "scene_sub_version": previous.get("scene_sub_version", 0),
            "reply": reply,
            "error": {"code": code, "message": reply},
            "commitReceipts": [],
            "artifacts": [],
            "_artifact_paths": {},
        }

    def turn(self, text, *, hook=None, new=False, retry=False, request_id=None):
        with session_lease(self.current.parent):
            return self._apply(text, hook=hook, new=new, retry=retry, request_id=request_id)

    def annotate_receipt(self, row, hook):
        """Add optional structured dialogue evidence *inside* the request lease."""

    def reject_staged(self, row, hook):
        if excluded(row["result"], row["commits"]):
            return self._denied_result(row)
        return None

    def _apply(self, text, *, hook, new, retry, request_id):
        current = read(self.current)
        if current["scene"] != self.world.world() or current["next_id"] != self.world.next_id:
            raise ValueError("scene_version_conflict")
        key = request_id or uuid4().hex
        parent = self.current.parent
        folder = parent / "requests" / digest(key)
        event = folder / "receipt.json"
        pending = parent / "in_flight.json"
        if pending.exists():
            raise RuntimeError("transaction_requires_reconciliation")
        if event.exists():
            saved = read(event)
            if saved["text"] != text or saved["new_task"] != new:
                raise ValueError("idempotency_conflict")
            return dict(saved, fresh=False, idempotent_replay=True, commits=0)
        marker = dict(request=key, revision=current["revision"], snapshot=digest(current))
        publish(pending, marker)
        state = self._checkpoint(folder)
        # The service writes to its local World. Only current.json is public.
        row = super().turn(text, hook=hook, new=new, retry=retry, request_id=key)
        if not row["fresh"] or row["before"] != current["scene"]:
            raise RuntimeError("unreconciled_request")
        if row["commits"] and (row["result"].get("executed") or self.world.trajectories):
            raise AssertionError("movement_forbidden")
        row.update(staged_writes=row["commits"], new_task=new, aborted=False)
        result = self.reject_staged(row, hook)
        if result is not None:
            save(folder / "private_attempt.json", row)
            self._discard(folder, state, current)
            self.svc.tasks.update(row["task_id"], "失败", result, terminal=True)
            row.update(commits=0, result=result, aborted=True, after=self.world.world())
        if row["commits"]:
            if read(self.current) != current:
                raise RuntimeError("scene_version_conflict")
            self.colors.publication(current["scene"], row["after"])
            publish(
                self.current,
                dict(
                    scene=row["after"],
                    next_id=self.world.next_id,
                    last_edit=key,
                    revision=current["revision"] + 1,
                ),
            )
            row["commits"] = 1
        row.update(published_revision=read(self.current)["revision"])
        assert read(self.current)["scene"] == self.world.world() == row["after"]
        self.annotate_receipt(row, hook)
        publish(event, row)
        pending.unlink()
        return row
