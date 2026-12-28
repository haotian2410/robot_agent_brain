"""Supervision of the persistent web queue.

A production slot owns a separate Python interpreter, including its model,
session cache and Gateway clients. The parent owns admission and the queue.
An injected in-process testing adapter is never pickled or run concurrently.
"""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing as mp
import os
import threading
import time
from concurrent.futures import Future
from functools import partial

from ..perf_trace import attached_trace, interval
from ..reliability import Attempt, supervising
from .replies import diagnose, msg


class BoundedProbes:
    """At most one outstanding read per dependency, even with a trickling peer.

    Timeouts on a thread-pool waiter alone would leave a stuck job behind
    on every health poll and make Python wait for those jobs at shutdown.
    These jobs cannot publish state or call a planner.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def start(self, key, read, *, identity=None):
        with self.lock:
            if key in self.pending:
                previous, future = self.pending[key]
                if not future.done():
                    if identity != previous:
                        raise TimeoutError("probe_busy")
                    return future
            future = Future()
            future.set_running_or_notify_cancel()
            self.pending[key] = (identity, future)

        def run():
            try:
                future.set_result(read())
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                with self.lock:
                    if self.pending.get(key, (None, None))[1] is future:
                        self.pending.pop(key)

        try:
            threading.Thread(target=run, name="brain-" + key, daemon=True).start()
        except Exception as exc:
            future.set_exception(exc)
        return future


def _run(service, identifier, owner, trace=None, *, attempt=None):
    """All mutating work belongs to the claim. Playback is strictly downstream."""
    if attempt is None:
        attempt = Attempt(
            service.config.reliability, identifier, owner, partial(service.tasks.advance, identifier, owner)
        )
    with attached_trace(trace):
        with supervising(attempt):
            attempt.advance("planning")
            trajs = service.execute(identifier)
        if not service.tasks.status(identifier)["terminal"]:
            raise RuntimeError("missing_task_result")
        try:
            service.play(identifier, trajs)
        except Exception as exc:
            diagnose(service.output, identifier, "playback", exc)
    return attempt.retire_worker


def _orphan_guard():
    # A child must not keep processing after an unexpected HTTP parent exit.
    parent = mp.parent_process()
    if parent:
        parent.join()
        os._exit(1)


def _child(connection, spec):
    from .service import AgentService

    threading.Thread(target=_orphan_guard, daemon=True).start()
    service = AgentService(**spec, worker_store=True)
    try:
        while True:
            try:
                command = connection.recv()
            except EOFError:
                return
            if command is None:
                return
            identifier, owner, session, camera, elapsed = command
            try:
                service.task_timing[identifier] = {"enqueued": time.perf_counter() - elapsed}
                service.camera_bindings[session] = camera
                retire = _run(service, identifier, owner)
            except Exception as exc:
                diagnose(service.output, identifier, "child", exc)
                connection.send("error")
                return  # discard potentially corrupted provider/session state
            finally:
                service.task_timing.pop(identifier, None)
                service.progress.pop(identifier, None)
                service.camera_bindings.pop(session, None)
                previous = service.app.sessions.pop(session, None)
                service.app.revisions.pop(session, None)
                if previous is not None:
                    with contextlib.suppress(Exception):
                        previous.platform.client.close()
            connection.send("retire" if retire else "done")
            if retire:
                return
    finally:
        connection.close()
        service.tasks.close()
        service.catalog_client.close()
        service.probe_client.close()
        if getattr(service, "semantic_planner", None):
            service.semantic_planner.close()


class ProcessSlot:
    """Warm replacement unit. Never abandon a process that could still commit."""

    def __init__(self, spec):
        self.spec = spec
        self.process = self.conn = None

    def start(self, command):
        if self.process is None or not self.process.is_alive():
            self.stop()
            ctx = mp.get_context("spawn")
            self.conn, worker = ctx.Pipe()
            self.process = ctx.Process(target=_child, args=(worker, self.spec), name="brain-task-worker")
            try:
                self.process.start()
            finally:
                worker.close()
        self.conn.send(command)

    def finished(self):
        if self.conn.poll():
            status = self.conn.recv()
            if status not in {"retire", "done"}:
                raise RuntimeError("worker_failed")
            return status
        if not self.process.is_alive():
            raise RuntimeError("worker_exited")
        return False

    def stop(self, *, graceful=False):
        process, conn = self.process, self.conn
        if conn is not None:
            if graceful:
                with contextlib.suppress(OSError):
                    conn.send(None)
            with contextlib.suppress(OSError):
                conn.close()
        if process is not None and process.pid is not None:
            if graceful:
                process.join(0.5)
            if process.is_alive():
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                process.join(1)
            if process.is_alive():
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                process.join(1)
            if process.is_alive():
                raise TimeoutError("worker_stop_failed")
            process.close()
        self.conn = self.process = None


class Supervisor:
    def __init__(self, service, spec):
        self.service = service
        self.policy = service.config.reliability
        self.spec = spec
        self.live = {}
        self.scheduled = set()
        self.loops = []
        self.pending_writes = {}
        self.failures = 0
        self.stopping = False
        self.storage_ok = True

    def start(self):
        """Restart a failed monitor as well as its individual worker loops."""
        if self.stopping:
            return
        self.service.worker = asyncio.create_task(self.service.work(), name="brain-queue")
        self.service.worker.add_done_callback(self._monitor_done)

    def _monitor_done(self, task):
        exc = None if task.cancelled() else task.exception()
        if self.stopping or task is not self.service.worker:
            return
        self.failures += 1
        if exc is not None:
            diagnose(self.service.output, 0, "queue_monitor", exc)
        # run() cancels and collects its old consumers before this callback.
        self.loops.clear()
        asyncio.get_running_loop().call_later(0.1, self.start)

    def offer(self, identifier):
        if identifier not in self.scheduled and not self.stopping:
            self.scheduled.add(identifier)
            self.service.queue.put_nowait(identifier)

    def health(self):
        return {
            "workers": sum(not w.done() for w in self.loops),
            "isolation": "process" if self.spec else "injected",
            "active_ids": sorted(self.live),
            "queued": self.service.queue.qsize(),
            "supervisor_failures": self.failures,
            "storage": "ok" if self.storage_ok and not self.pending_writes else "degraded",
        }

    def _rescue(self, identifier, code, owner):
        # If SQLite is briefly unavailable, keep polling/recovering this row.
        # A new task for this session cannot pass the durable busy gate.
        try:
            self.service.tasks.interrupt(identifier, code, owner=owner)
            self.pending_writes.pop(identifier, None)
            return True
        except Exception as exc:
            if identifier not in self.pending_writes:
                diagnose(self.service.output, identifier, "recovery", exc)
            self.pending_writes[identifier] = (code, owner)
            return False

    def _scan(self):
        # One blocked writer must not turn a full queue into N consecutive
        # SQLite busy timeouts on the HTTP loop. Retry on the next scan.
        for identifier, (code, owner) in list(self.pending_writes.items()):
            if not self._rescue(identifier, code, owner):
                return False
        # claim() commits before it returns. An error in that gap or a lost
        # consumer must not strand a row outside both the queue and live set.
        # There is no await between a successful claim and setting live[id].
        for identifier, owner in self.service.tasks.claims():
            if self.live.get(identifier) != owner:
                if not self._rescue(identifier, "worker_failed", owner):
                    return False
        for identifier in self.service.tasks.overdue(self.policy.queue_timeout):
            if not self._rescue(identifier, "queue_timeout", None):
                return False
        for identifier in self.service.tasks.queued():
            self.offer(identifier)
        return True

    async def run(self):
        slots = self.policy.workers if self.spec else 1
        try:
            while not self.stopping:
                # A failed recovery, a killed task loop and a submit/enqueue
                # gap must all be recoverable without restarting the service.
                for task in list(self.loops):
                    if task.done():
                        self.loops.remove(task)
                        self.failures += 1
                        if not task.cancelled():
                            task.exception()
                while len(self.loops) < slots:
                    self.loops.append(asyncio.create_task(self._consume()))
                try:
                    self.storage_ok = self._scan()
                except Exception as exc:
                    if self.storage_ok:
                        diagnose(self.service.output, 0, "queue_scan", exc)
                    self.storage_ok = False
                await asyncio.sleep(0.25)
        finally:
            for task in self.loops:
                task.cancel()
            await asyncio.gather(*self.loops, return_exceptions=True)

    async def _consume(self):
        slot = ProcessSlot(self.spec) if self.spec else None
        svc = self.service
        try:
            while True:
                identifier = await svc.queue.get()
                trace, owner = None, None
                try:
                    diagnostic = svc.perf_pending.pop(identifier, None)
                    if diagnostic:
                        trace, timestamp = diagnostic
                        try:
                            interval(
                                trace,
                                "web.queue.wait",
                                timestamp,
                                source="web/service.py:AgentService.work",
                                task_id=identifier,
                                wait_kind="queue",
                            )
                        except Exception as exc:
                            diagnose(svc.output, identifier, "queue_trace", exc)
                            trace = None
                    row = svc.tasks.status(identifier)
                    if row["terminal"] or row["phase"] != "queued" or identifier in self.pending_writes:
                        continue
                    if time.time() - row["created"] > self.policy.queue_timeout:
                        self._rescue(identifier, "queue_timeout", None)
                        continue
                    owner = svc.tasks.claim(identifier)
                    if not owner:
                        continue
                    self.live[identifier] = owner
                    await self._supervise(identifier, owner, row, slot, trace)
                except (Exception, asyncio.CancelledError) as exc:
                    code = "worker_timeout" if isinstance(exc, TimeoutError) else "worker_failed"
                    if slot:
                        try:
                            await asyncio.to_thread(slot.stop)
                        except Exception as stop_error:
                            # Never reuse this IPC channel. CAS-fence the old
                            # owner and quarantine any unfinished interaction.
                            code = "worker_stop_failed"
                            diagnose(svc.output, identifier, "worker_stop", stop_error)
                            slot = ProcessSlot(self.spec)
                    self.failures += 1
                    diagnose(svc.output, identifier, "worker", exc)
                    if owner:
                        self._rescue(identifier, code, owner)
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                finally:
                    self.live.pop(identifier, None)
                    self.scheduled.discard(identifier)
                    svc.queue.task_done()
                    svc.task_timing.pop(identifier, None)
                    svc.progress.pop(identifier, None)
                    if trace is not None:
                        try:
                            trace.flush()
                        except Exception as exc:
                            diagnose(svc.output, identifier, "trace", exc)
        finally:
            if slot:
                await asyncio.to_thread(slot.stop, graceful=True)

    async def _supervise(self, identifier, owner, row, slot, trace):
        svc = self.service
        settings = self.policy
        if slot:
            command = (
                identifier,
                owner,
                row["session"],
                svc.camera_bindings.get(row["session"], svc.camera_id),
                max(0.0, time.time() - row["created"]),
            )
            slot.start(command)
            future = attempt = None
        else:
            attempt = Attempt(settings, identifier, owner, partial(svc.tasks.advance, identifier, owner))
            future = asyncio.create_task(
                asyncio.to_thread(_run, svc, identifier, owner, trace, attempt=attempt)
            )
        try:
            observed, since = None, time.monotonic()
            expires = since + settings.task_timeout
            while True:
                finished = slot and slot.finished()
                if finished:
                    if finished == "retire":
                        await asyncio.to_thread(slot.stop, graceful=True)
                    return
                if future and future.done():
                    return future.result()
                status = svc.tasks.status(identifier)
                marker = status["updated"], status["phase"]
                if observed != marker:
                    since, observed = time.monotonic(), marker
                if status["terminal"]:
                    limit = settings.playback_timeout
                elif status["phase"] == "starting":
                    limit = settings.startup_timeout
                else:
                    limit = status["stage_limit"] or settings.stall_timeout
                now = time.monotonic()
                if now - since >= limit or (not status["terminal"] and now >= expires):
                    raise TimeoutError(status["phase"])
                if future:
                    await asyncio.wait({future}, timeout=0.035)
                else:
                    await asyncio.sleep(0.035)
        finally:
            if future and not future.done():
                attempt.expired = True
                future.add_done_callback(lambda f: None if f.cancelled() else f.exception())

    async def close(self):
        try:
            await asyncio.wait_for(self.service.queue.join(), self.policy.shutdown_grace)
        except TimeoutError:
            pass  # unclaimed rows stay recoverable in SQLite
        self.stopping = True
        self.service.worker.cancel()
        await asyncio.gather(self.service.worker, return_exceptions=True)


def progress_text(status, policy):
    if status["terminal"]:
        return None
    phase = status["phase"]
    zh, en = {
        "queued": ("等待处理", "Waiting in queue"),
        "starting": ("准备处理任务", "Preparing the task"),
        "planning": ("正在理解任务", "Understanding the request"),
        "routing": ("正在判断任务类型", "Routing the request"),
        "fallback": ("正在使用备用规划服务", "Using the backup planner"),
        "model": ("正在规划", "Planning"),
        "retry": ("正在重新规划", "Retrying the planning step"),
        "vision": ("正在识别现场", "Observing the scene"),
        "lease": ("正在核对场景", "Checking the scene"),
        "step": ("正在处理步骤", "Processing step"),
        "dispatch": ("正在等待执行反馈", "Waiting for execution feedback"),
        "commit": ("正在提交场景", "Saving scene changes"),
        "saving": ("正在保存结果", "Saving the result"),
    }.get(phase, ("正在处理", "Processing"))
    elapsed = max(0.0, time.time() - status["updated"])
    age = int(elapsed // policy.progress_interval * policy.progress_interval)
    detail = status["detail"] or ""
    if detail and phase in {"step", "dispatch"}:
        zh += " " + detail
        en += " " + detail
    return msg(
        status["response_language"], zh + (f" · {age} 秒" if age else ""), en + (f" · {age}s" if age else "")
    )
