"""Use the frozen V4.8 simulation in a single, isolated process.

The private scene is not the published scene. Defer the single terminal SQL
write until the transaction has either published its receipt or rolled back.
Never load these experimental, process-wide hooks in the shared HTTP parent.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import ExitStack, contextmanager
from functools import partial
from unittest.mock import patch

from robot_agent_brain.reliability import Attempt, current, optional_probe, supervising

EMBED, CHAT = 18660, 18667


def endpoints(*, fast=False, isolated_http=None):
    allowed = {EMBED} if fast else {EMBED, CHAT}

    def allow(event, args):
        if event == "socket.connect":
            peer = args[1]
            if (
                not isinstance(peer, tuple)
                or peer[0] != "127.0.0.1"
                or peer[1] not in allowed
                and peer[1] not in (isolated_http or ())
            ):
                raise PermissionError("non-R1 connection refused")

    sys.addaudithook(allow)
    import paths46

    paths46.EMBED = f"http://127.0.0.1:{EMBED}/v1"
    paths46.CHAT = f"http://127.0.0.1:{CHAT}/v1"


class Publication:
    """Private transaction facade, scoped to a local sandbox's session lease."""

    def __init__(self, lab, stack):
        self.lab, self.stack = lab, stack
        self.db_store = lab.svc.tasks
        self.task_id = self.provisional = None
        self.blocked = False

    def __getattr__(self, name):
        return getattr(self.db_store, name)

    def submit(self, request, **kwargs):
        outer = current()
        if outer is not None and self.task_id is None:
            # In the HTTP integration harness the parent already admitted
            # and claimed this exact, fingerprint-checked request. The lab
            # must use that row rather than submit another copy.
            row = self.db_store.matching_request(request)
            assert row is not None and not row["terminal"] and row["owner"] == outer.owner
            assert row["id"] == outer.identifier and row["session"] == self.lab.sid
            self.task_id, self.attempt = row["id"], outer
            return row, True
        row, fresh = self.db_store.submit(request, enqueue=True, **kwargs)
        if fresh:
            assert self.task_id is None and row["session"] == self.lab.sid
            self.task_id = row["id"]
            owner = self.db_store.claim(self.task_id)
            assert owner
            self.attempt = self.stack.enter_context(
                supervising(
                    Attempt(
                        self.lab.svc.config.reliability,
                        self.task_id,
                        owner,
                        partial(self.db_store.advance, self.task_id, owner),
                    )
                )
            )
            self.attempt.advance("planning")
        return row, fresh

    def stage_result(self, identifier, result, *, uncertain=False):
        assert identifier == self.task_id and not result.get("executed")
        self.provisional = result
        self.blocked |= uncertain

    def update(self, identifier, state, result=None, *, terminal=None, uncertain=False, **kwargs):
        if terminal or result is not None and result.get("outcome"):
            self.stage_result(identifier, result, uncertain=uncertain)
            return True
        return self.db_store.update(
            identifier, state, result, terminal=terminal, uncertain=uncertain, **kwargs
        )

    def get(self, identifier):
        record = self.db_store.get(identifier)
        if identifier == self.task_id and self.provisional is not None and current() is self.attempt:
            assert not record["terminal"]
            # V4.8 inspects a *private* finished trial before it annotates
            # the receipt. Readers of the real queue still see an active job.
            record.update(result=json.loads(json.dumps(self.provisional, allow_nan=False)), terminal=True)
        return record

    def finish(self, row):
        from paths46 import digest, read

        existing = self.db_store.get(row["task_id"])
        published = read(self.lab.current)
        receipt = self.lab.current.parent / "requests" / digest(row["request"]) / "receipt.json"
        saved = read(receipt)
        assert row["session"] == self.lab.sid == existing["session"] == saved["session"]
        assert row["request"] == existing["request_key"] == saved["request"]
        assert saved["result"] == row["result"]
        result = saved["result"]
        assert not result.get("executed") and not self.lab.world.trajectories
        if self.task_id is None:
            assert existing["terminal"] and existing["result"] == result
            return
        assert self.task_id == row["task_id"] and not existing["terminal"]
        assert saved["after"] == published["scene"]
        assert saved["published_revision"] == published["revision"]
        state = {"failed": "任务失败", "clarification_required": "等待澄清"}.get(
            result["outcome"], "任务完成"
        )
        self.db_store.stage_result(self.task_id, result, uncertain=self.blocked)
        assert self.db_store.update(self.task_id, state, result, terminal=True, uncertain=self.blocked)
        assert self.db_store.get(self.task_id)["result"] == result


@contextmanager
def integration():
    import evidence48
    import runtime46
    import service46
    from stanza_slots import Abstain

    original = evidence48.APPLY
    original_parse = runtime46.Engine.parse

    def apply(lab, text, **options):
        if lab.svc.config.execution_enabled:
            raise RuntimeError("r1_experiment_requires_simulation_only")
        with ExitStack() as stack:
            tx = Publication(lab, stack)
            stack.enter_context(patch.object(lab.svc, "tasks", tx))
            row = original(lab, text, **options)
            tx.finish(row)
            return row

    def guarded_parse(engine, text, trace, **kwargs):
        job = current()
        if job is None:
            return original_parse(engine, text, trace, **kwargs)
        original_tokenize = engine.parser.parse
        engine.heads.client.timeout = job.settings.router_timeout

        def parse(phrase):
            tokens = optional_probe("stanza", original_tokenize, phrase)
            if tokens is None:
                raise Abstain("parser_unavailable")
            return tokens

        with patch.object(engine.parser, "parse", parse):
            return original_parse(engine, text, trace, **kwargs)

    # The private lab calls activate() once per dialogue. No shared state is
    # patched in the running installation, in the HTTP parent or in production.
    assert service46.EMBED.endswith(f":{EMBED}/v1") and service46.CHAT.endswith(f":{CHAT}/v1")
    with patch.object(evidence48, "APPLY", apply), patch.object(runtime46.Engine, "parse", guarded_parse):
        yield


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("quick", "quick49", "dialogue", "check"))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--shard", type=int, default=0)
    args = parser.parse_args()
    if not __debug__ or not os.environ.get("R1_RUN"):
        raise RuntimeError("source fixtures.sh in an isolated Python process")
    endpoints(fast=args.mode != "dialogue")
    if args.mode == "quick49":
        import fastreg49

        with integration():
            if not fastreg49.replay(list(fastreg49.inputs())):
                raise RuntimeError("fast path signature differences")
        return
    import fastreg48
    import replay48

    if args.mode == "check":
        print("fast", len(list(fastreg48.sample())), "dialogs", len(replay48.selected()))
        return
    with integration():
        if args.mode == "quick":
            if not fastreg48.replay(list(fastreg48.sample())):
                raise RuntimeError("signature differences")
        else:
            replay48.run(workers=args.workers, shard=args.shard)


if __name__ == "__main__":
    main()
