"""Per-request deadlines and durable boundaries. Never infer an action from prose."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Thread

from pydantic import BaseModel, ConfigDict, Field


class ReliabilityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    # Production HTTP runs in supervised, replaceable processes. Injected test
    # platforms are process-local and always use a single cooperative runner.
    workers: int = Field(default=2, ge=1, le=8)
    request_timeout: float = Field(default=30, gt=0)
    queue_limit: int = Field(default=32, ge=1, le=1024)
    queue_timeout: float = Field(default=120, gt=0)
    startup_timeout: float = Field(default=60, gt=0)
    stall_timeout: float = Field(default=120, gt=0)
    # Also bound a buggy loop which reports progress forever. Independent
    # of the number of steps and longer than a full controller timeout.
    task_timeout: float = Field(default=7200, gt=0)
    router_timeout: float = Field(default=3, gt=0)
    parse_timeout: float = Field(default=3, gt=0)
    model_timeout: float = Field(default=45, gt=0)
    complex_timeout: float = Field(default=90, gt=0)
    shutdown_grace: float = Field(default=15, ge=0)
    playback_timeout: float = Field(default=15, gt=0)
    reconciliation_timeout: float = Field(default=25, gt=0)
    progress_interval: float = Field(default=4, gt=0)
    router_fallback: bool = True


class AttemptExpired(RuntimeError):
    """The supervising worker no longer owns this task."""


@dataclass
class Attempt:
    settings: ReliabilityConfig
    identifier: int
    owner: str
    notify: Callable
    retried: set[str] = field(default_factory=set)
    events: list[dict] = field(default_factory=list)
    route_down: bool = False
    last_progress: float = field(default_factory=time.monotonic)
    stage: str = "planning"
    deadline: float | None = None
    expired: bool = False
    retire_worker: bool = False

    def advance(self, stage, *, effect=None, timeout=None, detail=None, **evidence):
        if self.expired:
            raise AttemptExpired("attempt_expired")
        self.notify(stage, effect=effect, detail=detail, timeout=timeout, **evidence)
        self.last_progress = time.monotonic()
        self.stage = stage
        self.deadline = timeout

    def retry(self, component, reason):
        if component in self.retried:
            return False
        self.retried.add(component)
        self.events.append({"component": component, "action": "retry", "reason": reason})
        return True

    def model_limit(self, stage):
        extended = (
            "vision",
            "visual",
            "observation",
            "layout",
            "placement",
            "decomposition",
            "manifest",
            "skill",
            "planning",
        )
        return (
            self.settings.complex_timeout
            if any(x in stage for x in extended)
            else self.settings.model_timeout
        )


_current: ContextVar[Attempt | None] = ContextVar("brain_attempt", default=None)


def current():
    return _current.get()


@contextmanager
def supervising(attempt):
    saved = _current.set(attempt)
    try:
        yield attempt
    finally:
        _current.reset(saved)


def advance(stage, **kwargs):
    attempt = current()
    if attempt is not None:
        attempt.advance(stage, **kwargs)


def optional_probe(component, read, *inputs, default=None, timeout=None):
    """Run an optional, pure text probe such as Stanza without commit authority.

    The callable must have no session, gateway or storage side effects. A
    late parse cannot enter the task pipeline. Retire a worker with a stuck
    parser after its *normal* planner has returned the current result.
    """
    attempt = current()
    if not attempt:
        return read(*inputs)
    limit = timeout or attempt.settings.parse_timeout
    while True:
        future = Future()

        def invoke(output):
            try:
                output.set_result(read(*inputs))
            except BaseException as exc:
                output.set_exception(exc)

        thread = Thread(target=invoke, args=(future,), daemon=True, name="brain-probe")
        thread.start()
        try:
            return future.result(timeout=limit)
        except Exception as exc:
            if not future.done():
                attempt.retire_worker = True
            elif isinstance(exc, OSError) and attempt.retry(component, type(exc).__name__):
                continue
            attempt.events.append(
                {"component": component, "action": "standard", "reason": type(exc).__name__}
            )
            if component == "jev":
                attempt.route_down = True
            return default
