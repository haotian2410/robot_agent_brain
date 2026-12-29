"""Durable integer task IDs, idempotency and one active editor binding."""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from ..filelock import lock_exclusive
from ..reliability import AttemptExpired, current
from . import replies
from .protocol import digest

DEFAULT_STATES = ("已创建", "已进入队列", "进行中", "任务完成", "任务失败")


def _reject_nonfinite(token):
    raise ValueError("invalid_json_number")


def _read_json(raw, expected):
    """Do not let one truncated legacy record break every other session."""
    if not raw:
        return None
    try:
        value = json.loads(raw, parse_constant=_reject_nonfinite)
        return value if isinstance(value, expected) else None
    except (ValueError, TypeError, RecursionError):
        return None


class TaskStore:
    def __init__(self, path, *, worker=False):
        self.path = Path(path).resolve()
        self.process_lock = None
        if worker:
            # Only a child of the HTTP lock owner attaches this way. All of
            # its task writes also require the parent's per-task claim.
            self.lock = threading.RLock()
            self.db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                      check_same_thread=False, timeout=1)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA synchronous=FULL")
            return
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.process_lock = open(str(path) + ".lock", "a+b")
        try:
            lock_exclusive(self.process_lock.fileno())
        except BlockingIOError:
            self.process_lock.close()
            raise ValueError("agent_service_already_running") from None
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=1)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, browser TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 0, uncertain INTEGER NOT NULL DEFAULT 0);
        CREATE UNIQUE INDEX IF NOT EXISTS single_active ON sessions(active) WHERE active=1;
        CREATE TABLE IF NOT EXISTS semantic_receipts(
          task_id INTEGER PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
          request_key TEXT NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
          result TEXT, terminal INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL,
          UNIQUE(session,request_key));
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(tasks)")}
        if "terminal" not in columns:
            # An older schema may have published a result before it had a
            # separate terminal flag. Migrate these in the same transaction.
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("ALTER TABLE tasks ADD COLUMN terminal INTEGER NOT NULL DEFAULT 0")
                for key, raw in self.db.execute("SELECT id,result FROM tasks WHERE result IS NOT NULL"):
                    value = _read_json(raw, dict)
                    if value and isinstance(value.get("outcome"), str) and value["outcome"]:
                        self.db.execute("UPDATE tasks SET terminal=1 WHERE id=?", (key,))
        session_columns = {row[1] for row in self.db.execute("PRAGMA table_info(sessions)")}
        if "runtime_mode" not in session_columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN runtime_mode TEXT NOT NULL DEFAULT 'sim_truth'")
        if "response_language" not in session_columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN response_language TEXT NOT NULL DEFAULT 'zh-CN'")
        if "response_language" not in columns:
            self.db.execute("ALTER TABLE tasks ADD COLUMN response_language TEXT NOT NULL DEFAULT 'zh-CN'")
        if "request_format" not in columns:
            self.db.execute("ALTER TABLE tasks ADD COLUMN request_format INTEGER NOT NULL DEFAULT 0")
        if "prefer_auto_resolve" not in session_columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN prefer_auto_resolve INTEGER NOT NULL DEFAULT 0")
        if "retired" not in session_columns:
            self.db.execute("ALTER TABLE sessions ADD COLUMN retired INTEGER NOT NULL DEFAULT 0")
        for name, kind in (
            ("phase", "TEXT NOT NULL DEFAULT 'legacy'"),
            ("owner", "TEXT"), ("boundary", "TEXT NOT NULL DEFAULT 'clean'"),
            ("stage_limit", "REAL"), ("detail", "TEXT"), ("draft", "TEXT"),
            ("transaction_id", "TEXT"), ("control_request_id", "TEXT"),
            ("verified_receipts", "TEXT"),
        ):
            if name not in columns:
                self.db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {kind}")
        self.db.execute("CREATE INDEX IF NOT EXISTS tasks_pending ON tasks(terminal,phase,id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS tasks_session_id ON tasks(session,id)")
        # Only entries durably enqueued via the HTTP admission transaction
        # may be requeued. Never infer that a legacy pending task is safe.
        interrupted = self.db.execute(
            "SELECT id,owner FROM tasks WHERE terminal=0 AND (phase<>'queued' OR owner IS NOT NULL "
            "OR boundary<>'clean' OR draft IS NOT NULL OR transaction_id IS NOT NULL "
            "OR control_request_id IS NOT NULL OR verified_receipts IS NOT NULL) ORDER BY id").fetchall()
        for row in interrupted:
            self.interrupt(row["id"], "service_restarted", owner=row["owner"])

    def busy(self):
        return self.db.execute("SELECT 1 FROM tasks WHERE terminal=0 LIMIT 1").fetchone() is not None

    def activate(self, browser, session=None, *, allow_active_task=False, prefer_auto_resolve=None, runtime_mode=None):
        if runtime_mode not in (None, "sim_truth", "real", "sim_vision"):
            raise ValueError("runtime_mode_invalid")
        with self.lock, self.db:
            if session is not None:
                row = self.db.execute("SELECT * FROM sessions WHERE id=?", (session,)).fetchone()
                if row is None:
                    raise ValueError("session_not_found")
                if row["retired"]:
                    raise ValueError("session_retired")
                if runtime_mode and row["runtime_mode"] != runtime_mode:
                    raise ValueError("runtime_mode_requires_new_session")
                if row["uncertain"]:
                    raise ValueError("session_reconciliation_required")
                # A session is bound to the browser that created it.  Switching
                # sessions in the same browser is allowed, but a different
                # browser must not silently take over an existing conversation.
                if row["browser"] != browser:
                    raise ValueError("session_browser_not_active")
                if (not allow_active_task and self.db.execute(
                        "SELECT 1 FROM tasks WHERE terminal=0 AND session=? LIMIT 1", (session,)
                    ).fetchone() is not None):
                    raise ValueError("task_busy")
            else:
                session = uuid.uuid4().hex
                self.db.execute("INSERT INTO sessions(id,browser,runtime_mode) VALUES (?,?,?)", (session,browser,runtime_mode or "sim_truth"))
            self.db.execute("UPDATE sessions SET active=0")
            if prefer_auto_resolve is None:
                self.db.execute("UPDATE sessions SET active=1,browser=? WHERE id=?", (browser, session))
            else:
                self.db.execute("UPDATE sessions SET active=1,browser=?,prefer_auto_resolve=? WHERE id=?",
                                (browser, int(bool(prefer_auto_resolve)), session))
        return session

    def rollback_activation(self, session, previous_active, *, remove_new=False):
        """Restore the active binding after a post-activation validation failure.

        Activation normally runs under the AgentService mutex, but `_bind` and
        checkpoint persistence can still fail after the database transaction.
        Keeping this small compensating transaction here prevents an invalid
        session request from stranding the browser on a half-created session.
        """
        with self.lock, self.db:
            self.db.execute("UPDATE sessions SET active=0 WHERE active=1")
            for row in previous_active:
                self.db.execute("UPDATE sessions SET active=1,browser=? WHERE id=?",
                                (row["browser"], row["id"]))
            if remove_new:
                self.db.execute("DELETE FROM sessions WHERE id=? AND NOT EXISTS "
                                "(SELECT 1 FROM tasks WHERE session=?)", (session, session))

    def binding(self, session):
        with self.lock:
            row = self.db.execute("SELECT * FROM sessions WHERE id=?", (session,)).fetchone()
            if row is None:
                raise ValueError("session_not_found")
            return dict(row)

    def sessions(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM sessions")]

    @staticmethod
    def _payload(task):
        value = task.model_dump(mode="json")
        if "image_base64" in value and not value.get("new_task"):
            value.pop("new_task", None)
        if not value.get("quickCommandIds"):
            value.pop("quickCommandIds", None)  # preserve historical fingerprints
        value.pop("runtime_mode", None)  # fixed by session, independent of request content
        if "language" not in task.model_fields_set:
            value.pop("language", None)
        # Keep the submitted Scene document lossless. Pydantic materializes the optional
        # scene_sub_version=0 when serializing a nested SceneConfig, which changes the JCS digest
        # before the worker re-reads the durable task and makes a valid browser snapshot look
        # like a gateway scene conflict.
        if hasattr(getattr(task, "scene", None), "raw_document") and "scene_sub_version" not in task.scene.raw_document():
            value["scene"].pop("scene_sub_version", None)
        return value

    def matching_request(self, task):
        """Read a prior request without queueing it or adopting its old Scene."""
        mode = self.binding(task.sessionID)["runtime_mode"]
        if getattr(task, "runtime_mode", None) not in (None, mode):
            raise ValueError("runtime_mode_requires_new_session")
        if (mode == "real") != hasattr(task, "image_base64"):
            raise ValueError("runtime_input_mismatch")
        fingerprint = digest(self._payload(task))
        with self.lock:
            existing = self.db.execute("SELECT id,fingerprint,request_format FROM tasks WHERE session=? AND request_key=?",
                                      (task.sessionID, task.clientRequestID)).fetchone()
            if existing is None:
                return None
            accepted = {fingerprint}
            if existing["request_format"] == 0 and "language" not in task.model_fields_set:
                accepted.add(digest({**self._payload(task), "language": task.language}))
            if existing["fingerprint"] not in accepted:
                raise ValueError("idempotency_conflict")
            return self.get(existing["id"])

    def submit(self, task, *, turn_locale=False, enqueue=False, capacity=None):
        value = self._payload(task)
        fingerprint = digest(value)
        with self.lock, self.db:
            existing = self.matching_request(task)
            if existing is not None:
                return existing, False
            binding = self.binding(task.sessionID)
            if not binding["active"] or binding["browser"] != task.browserID:
                raise ValueError("session_browser_not_active")
            if binding["uncertain"]:
                raise ValueError("session_reconciliation_required")
            # The browser may switch to another session while an older session's task is still
            # running.  Keep the one-running-task rule per session, but allow a different session
            # to be processed independently. Its scene/lease is isolated by the Gateway.
            same_session_busy = self.db.execute(
                "SELECT 1 FROM tasks WHERE terminal=0 AND session=? LIMIT 1", (task.sessionID,)
            ).fetchone() is not None
            if same_session_busy:
                raise ValueError("task_busy")
            if capacity and self.db.execute(
                    "SELECT COUNT(*) FROM tasks WHERE terminal=0 AND phase='queued'").fetchone()[0] >= capacity:
                raise ValueError("queue_full")
            now = time.time()
            locale = value.get("language") or binding["response_language"]
            if "language" in value:
                self.db.execute("UPDATE sessions SET response_language=? WHERE id=?", (locale, task.sessionID))
            if turn_locale and not value.get('quickCommandIds'):
                from ..response_language import turn_language
                locale = turn_language(task.command, locale)
            cursor = self.db.execute("INSERT INTO tasks(session,request_key,fingerprint,payload,state,created,updated,response_language,request_format,phase) VALUES (?,?,?,?,?,?,?,?,1,?)",
                (task.sessionID,task.clientRequestID,fingerprint,json.dumps(value,ensure_ascii=False),
                 "已进入队列" if enqueue else "已创建",now,now,locale, "queued" if enqueue else "legacy"))
            return self.get(cursor.lastrowid), True

    def get(self, identifier):
        with self.lock:
            row = self.db.execute("SELECT * FROM tasks WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("task_not_found")
            data = dict(row)
            data["terminal"] = bool(data["terminal"])
            data["payload"] = _read_json(data["payload"], dict) or {}
            data["result"] = _read_json(data["result"], dict)
            outcome = (data["result"] or {}).get("outcome")
            if data["terminal"] and not (isinstance(outcome, str) and outcome):
                # Never turn a completed database entry into an infinite 202.
                # No automatic replay or mutation of the damaged original.
                data["result"] = replies.render({
                    "outcome": "failed", "terminal": True, "dispatchable": False,
                    "recovery": {"state": "reconciling", "can_retry": False},
                    "error": {"code": "task_result_missing"}}, data["response_language"])
            return data

    @staticmethod
    def intact(record):
        """Only the exact admitted payload can enter a worker or a new retry."""
        value = record["payload"]
        if (value.get("sessionID") != record["session"]
                or value.get("clientRequestID") != record["request_key"]):
            return False
        try:
            return digest(value) == record["fingerprint"]
        except (TypeError, ValueError, OverflowError, RecursionError):
            return False

    def queued(self):
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT id FROM tasks WHERE terminal=0 AND phase='queued' ORDER BY id")]

    def claims(self):
        """Only the lock-holding HTTP parent can issue a claim."""
        with self.lock:
            return [(row[0], row[1]) for row in self.db.execute(
                "SELECT id,owner FROM tasks WHERE terminal=0 AND owner IS NOT NULL")]

    def overdue(self, age):
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT id FROM tasks WHERE terminal=0 AND phase='queued' AND created<=?",
                (time.time() - age,))]

    def claim(self, identifier):
        owner = uuid.uuid4().hex
        with self.lock, self.db:
            changed = self.db.execute(
                "UPDATE tasks SET phase='starting',owner=?,state='进行中',updated=? "
                "WHERE id=? AND phase='queued' AND terminal=0 AND owner IS NULL",
                (owner, time.time(), identifier)).rowcount
        return owner if changed else None

    def status(self, identifier):
        with self.lock:
            row = self.db.execute(
                "SELECT id,session,state,phase,boundary,terminal,owner,created,updated,detail,"
                "stage_limit,response_language FROM tasks WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("task_not_found")
            return dict(row)

    def advance(self, identifier, owner, stage, *, effect=None, detail=None, timeout=None,
                transaction=None, control_request=None, receipt=None):
        # Only verified lease release can remove the lease fence. Even after
        # release an attempted mutation cannot become replayable input.
        with self.lock, self.db:
            receipts = None
            if receipt is not None:
                row = self.db.execute(
                    "SELECT transaction_id,verified_receipts FROM tasks "
                    "WHERE id=? AND owner=? AND terminal=0", (identifier, owner)).fetchone()
                if not row or not row[0] or receipt.get("transactionID") != row[0]:
                    raise AttemptExpired("transaction_identity_mismatch")
                confirmed = json.loads(row[1] or "[]")
                if not any(item["transactionID"] == row[0] for item in confirmed):
                    confirmed.append(receipt)
                receipts = json.dumps(confirmed, allow_nan=False)
            changed = self.db.execute("""
                UPDATE tasks SET phase=?,updated=?,detail=?,stage_limit=?,
                  transaction_id=COALESCE(?,transaction_id),
                  control_request_id=COALESCE(?,control_request_id),
                  verified_receipts=COALESCE(?,verified_receipts),
                  boundary=CASE WHEN ?='released' THEN
                    CASE WHEN boundary IN ('clean','lease') THEN 'clean' ELSE 'changed' END
                    ELSE COALESCE(?,boundary) END
                WHERE id=? AND owner=? AND terminal=0""",
                (stage, time.time(), detail, timeout, transaction, control_request, receipts,
                 effect, effect, identifier, owner)).rowcount
            if not changed:
                raise AttemptExpired("attempt_expired")

    def stage_result(self, identifier, result, *, uncertain=False):
        """Preserve receipts before best-effort tracing, journaling and playback."""
        attempt = current()
        if attempt is None:
            return
        if attempt.identifier != identifier or attempt.expired:
            raise AttemptExpired("attempt_expired")
        data = json.dumps([result, uncertain], ensure_ascii=False, allow_nan=False)
        with self.lock, self.db:
            changed = self.db.execute(
                "UPDATE tasks SET phase='saving', updated=?, draft=?, stage_limit=NULL "
                "WHERE id=? AND owner=? AND terminal=0",
                (time.time(), data, identifier, attempt.owner)).rowcount
            if not changed:
                raise AttemptExpired("attempt_expired")

    def interrupt(self, identifier, code, *, owner=None):
        """Finalize after process exit, never overwriting a winning result."""
        row = self.get(identifier)
        if row["terminal"] or owner != row["owner"]:
            return False
        draft = _read_json(row["draft"], list) if row["draft"] else None
        valid = (draft is not None and len(draft) == 2 and isinstance(draft[0], dict)
                 and isinstance(draft[0].get("outcome"), str) and type(draft[1]) is bool
                 and isinstance(draft[0].get("metrics", {}), dict))
        if valid:
            result, blocked = draft
            result.setdefault("metrics", {})["memory_warning"] = {
                "code": "finalization_interrupted", "diagnostic_id": f"task-{identifier}"}
            state = {"failed": "任务失败", "clarification_required": "等待澄清"}.get(
                result["outcome"], "任务完成")
        else:
            session = self.binding(row["session"])
            mode = session["runtime_mode"]
            preset = bool(row["payload"].get("quickCommandIds"))
            # Unknown write/dispatch evidence dominates missing or invalid
            # payloads, including a lost sim_vision shortcut request.
            blocked = bool(session["uncertain"] or code == "worker_stop_failed" or
                row["phase"] == "queued" and (row["owner"] or row["transaction_id"] or
                                              row["control_request_id"] or row["verified_receipts"]) or
                row["boundary"] not in {"clean", "changed"} or
                (mode == "sim_truth" or preset or not row["payload"]) and row["phase"] == "legacy")
            from .recovery import eligible, interrupted_source
            clean = (not blocked and self.intact(row) and row["boundary"] == "clean" and not row["draft"]
                     and not row["transaction_id"] and not row["control_request_id"]
                     and not row["verified_receipts"])
            source = interrupted_source(self, row) if clean else None
            can_retry = clean and (source is not None or eligible(row["payload"]))
            result = dict(outcome="failed", executed=False, dispatchable=False,
                          error={"code": code, "details": {"diagnostic_id": f"task-{identifier}"}},
                          recovery={"state": "reconciling" if blocked else
                                    "retryable" if can_retry else "waiting_user",
                                    "can_retry": can_retry, "stage": row["phase"]})
            if source:
                result["recovery"]["source_task"] = source
            if row["verified_receipts"]:
                result["commitReceipts"] = _read_json(row["verified_receipts"], list) or []
            if row["control_request_id"]:
                result["execution"] = {"request_id": row["control_request_id"], "effect": "unknown"}
            if blocked:
                result["recovery_context"] = {"lease_state": "unknown",
                    "write_attempted": bool(row["transaction_id"]) or row["phase"] == "legacy",
                    "transactionID": row["transaction_id"]}
            state = "service_restarted" if code == "service_restarted" else "任务失败"
        result = replies.render(result, row["response_language"], blocked=blocked)
        return self.update(identifier, state, result, uncertain=blocked, terminal=True,
                           owner=row["owner"])

    def preceding_semantics(self, session, task_id, key=None):
        """Read a private receipt only together with its original task and terminal result."""
        with self.lock:
            previous = self.db.execute(
                "SELECT t.id,s.body FROM tasks t LEFT JOIN semantic_receipts s ON t.id=s.task_id "
                "WHERE t.session=? AND t.id<? AND t.terminal=1 "
                + ("AND t.request_key=? " if key is not None else "") + "ORDER BY t.id DESC LIMIT 1",
                (session,task_id,key) if key is not None else (session,task_id),
            ).fetchone()
            if not previous or not previous["body"]:
                return None
            item = self.get(previous["id"])
            if not self.intact(item):
                return None
            data = _read_json(previous["body"],dict)
            return (item, data) if data else None

    def update(self, identifier, state, result=None, *, uncertain=False, terminal=None, owner=None,
               semantic_receipt=None):
        if not isinstance(state, str) or not state.strip():
            raise ValueError("invalid_task_state")
        if terminal is None:
            terminal = result is not None and isinstance(result, dict) and result.get("outcome") is not None
        attempt = current()
        if attempt is not None:
            if attempt.identifier != identifier or attempt.expired:
                raise AttemptExpired("attempt_expired")
            owner = attempt.owner
        with self.lock, self.db:
            changed = self.db.execute(
                "UPDATE tasks SET state=?,result=?,terminal=?,updated=?,"
                "phase=CASE WHEN ? THEN 'done' ELSE phase END, "
                "owner=CASE WHEN ? THEN NULL ELSE owner END, draft=NULL "
                "WHERE id=? AND terminal=0 AND owner IS ?", (state,
                json.dumps(result,ensure_ascii=False,allow_nan=False) if result is not None else None,
                int(bool(terminal)), time.time(), bool(terminal), bool(terminal), identifier, owner)).rowcount
            if changed and terminal and not uncertain and semantic_receipt is not None:
                # The task outcome is authoritative. If optional turn metadata
                # cannot be saved, lose reuse only, never a completed write.
                self.db.execute("SAVEPOINT semantic_note")
                try:
                    self.db.execute("INSERT INTO semantic_receipts(task_id,body) VALUES(?,?)",
                                    (identifier,semantic_receipt))
                except sqlite3.Error as exc:
                    if not self.db.in_transaction:
                        raise
                    self.db.execute("ROLLBACK TO semantic_note")
                    replies.diagnose(self.path.parent,identifier,"semantic_receipt_write",exc)
                self.db.execute("RELEASE semantic_note")
            if changed and uncertain:
                self.db.execute("UPDATE sessions SET uncertain=1 WHERE id=(SELECT session FROM tasks WHERE id=?)", (identifier,))
            if not changed and attempt is not None:
                raise AttemptExpired("attempt_expired")
            return bool(changed)

    def operation_memory(self, session, task_id):
        """Bound the number of goals, not the lifetime of a goal.

        Read newest first via tasks_session_id. A progress response should
        neither evict a question nor load its possibly large camera payload.
        Only the previous task's semantic slots may cross a frame boundary.
        """
        history = []
        with self.lock, closing(self.db.execute(
            "SELECT id,result FROM tasks WHERE session=? AND id<? AND terminal=1 ORDER BY id DESC",
            (session, task_id),
        )) as previous:
            for row in previous:
                result = _read_json(row["result"], dict)
                if not result or result.get("status") == "cancel":
                    break
                if result.get("status") == "progress":
                    continue
                raw = self.db.execute("SELECT payload FROM tasks WHERE id=?", (row["id"],)).fetchone()
                payload = _read_json(raw[0], dict) if raw else None
                if not payload or not isinstance(payload.get("command"), str):
                    break
                graph = result.get("world_id")
                if result.get("status") in {"ready", "clarify"} or (graph and result.get("status") == "review_required"):
                    history.append(dict(**({"world_id": graph, "request_id": result.get("request_id")} if graph else {}),
                                        goal=result.get("_resumed_goal") or payload["command"], executed=False,
                                        question=result.get("question"), steps=result.get("semantic_steps", [])))
                    if graph and result.get("question") and result.get("revision_of"):
                        history[-1]["revision_of"] = result["revision_of"]
                # A failed explicit new task must not bring the old goal back.
                if payload.get("new_task") or len(history) == 8:
                    break
        return list(reversed(history))

    def close(self):
        self.db.close()
        if self.process_lock is not None:
            self.process_lock.close()
