"""Unfulfilled edits and observations in the session's own atomic receipt.

Single client only. A negative observation can justify another lookup but
never, by itself, authorizes a write or a motion.
"""

from __future__ import annotations

from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

from atomic46 import publish
from guard_r3 import LocalLab
from paths46 import digest, read
from slots46 import key

from robot_agent_brain.context_v3 import manifest_safety as safety
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.web.protocol import digest as scene_digest
from robot_agent_brain.web.protocol import validate_web_scene

_CALL = QwenHTTPProvider._call_request
_NOTE = LocalLab.annotate_receipt
APPLY = LocalLab._apply
ACTIVE = ContextVar("context48_frame", default=None)
MISSING = "grounding_missing"
UNSUPPORTED = "capability_recolor_unsupported"
EDIT_OPS = {"remove", "update_properties"}


@dataclass
class Frame:
    hook: object
    previous: dict | None
    enabled: bool = False
    session: object = None
    missing: str | None = None
    missing_action: str | None = None
    selection: object = None
    expected_id: int | None = None
    revision: tuple | None = None
    retry: bool = False
    stack: object = None

    @property
    def trace(self):
        return self.hook.trace.setdefault("context48", {})


def last_receipt(lab):
    root = lab.current.parent
    index = root / "dialogue48.json"
    if not index.exists():
        return None
    pointer = read(index)
    path = root / "requests" / digest(pointer["key"]) / "receipt.json"
    if not path.is_file():
        return None
    receipt = read(path)
    if (
        receipt["session"] != lab.sid
        or receipt["request"] != pointer["key"]
        or receipt["published_revision"] != read(lab.current)["revision"]
        or receipt["after"] != lab.world.world()
        or receipt["result"].get("executed")
        or receipt["commits"]
        or receipt["before"] != receipt["after"]
        or receipt.get("staged_writes")
    ):
        return None
    prior = receipt.get("dialogue48")
    if not prior or digest(prior) != pointer["hash"]:
        return None
    return prior


def apply(lab, text, *, hook, new, retry, request_id):
    if hook is None:
        return APPLY(lab, text, hook=hook, new=new, retry=retry, request_id=request_id)
    # _apply runs inside the per-session transaction lock.
    token = ACTIVE.set(Frame(hook, None if new else last_receipt(lab)))
    try:
        return APPLY(lab, text, hook=hook, new=new, retry=retry, request_id=request_id)
    finally:
        ACTIVE.reset(token)


def call(provider, request, parse=None, **kwargs):
    ctx = ACTIVE.get()
    if not (
        ctx
        and ctx.enabled
        and request.stage == "task_understanding"
        and request.understanding_domain == "scene_edit"
        and parse
    ):
        return _CALL(provider, request, parse, **kwargs)
    # Keep the existing edit grammar. Explicitly distinguish a missing
    # target from a choice between existing objects and a capability error.
    schema = deepcopy(request.schema)
    choices = schema.get("anyOf", [])
    blocked = next((c for c in choices if "q" in c.get("properties", {})), None)
    if not blocked:
        return _CALL(provider, request, parse, **kwargs)
    missing = deepcopy(blocked)
    missing["properties"].update(
        s={"const": "target_missing", "type": "string"},
        name={"type": "string", "minLength": 1},
        operation={"type": "string", "enum": [*sorted(EDIT_OPS), "other"]},
    )
    missing["required"] = ["v", "s", "k", "name", "operation", "q"]
    choices.insert(0, missing)
    hints = """
若编辑要求的已有目标在当前场景没有实例，使用专门的 s=target_missing，name 逐字摘录目标物体名称（不带动词、指示词、量词），operation 填明确请求的删除 remove、修改属性 update_properties 或其他 other，q 说明缺少该物体并请指定新目标。即使资产目录中也不存在，仍用 target_missing。
多个实例同名时，只要动作和物名确定，必须用 accepted 的单个语义编辑，保留用户指定条件。未指定筛选时 cl=null、by=any、ct=1。让后续绑定器保留候选并提问，不代选、不自行反问。只有角色或动作本身不清楚才用 clarification_required。新增无需事先存在。
若已有已授权的历史角色，按传入的角色名绑定，用当前实体名称表示；use 索引只用于本轮确已产生的步骤结果。
"""
    ctx.missing = ctx.missing_action = None

    def parse_typed(value):
        if isinstance(value, dict) and value.get("s") == "target_missing":
            item = value.copy()
            name = item.pop("name", "").strip()
            action = item.pop("operation", None)
            item["s"] = "clarification_required"
            turn = parse(item)
            if name and len(name) <= 96:
                ctx.missing = name
                ctx.missing_action = action
            return turn
        return parse(value)

    return _CALL(
        provider,
        replace(request, schema=schema, prompt=request.prompt + hints),
        parse_typed,
        **kwargs,
    )


def can_change(text, operation):
    if operation not in EDIT_OPS:
        return False
    if operation == "remove" and safety._allowed(text) != {"remove"}:
        return False
    if safety._vetoes(text) or safety._NEGATIVE_SCOPE.search(text):
        return False
    try:
        safety.check_step(quote=text, instruction=text, route="scene_edit")
    except ValueError:
        return False
    return True


def literal_operand(text, name):
    # A span is not a new instruction and cannot swallow a predicate.
    return bool(
        name
        and len(name) <= 96
        and text.count(name) == 1
        and not safety._allowed(name)
        and not any(ch in name for ch in ",，。;；!?！？\n")
    )


def absent(names, doc, name):
    """A verbal assertion cannot establish absence over a live instance."""
    if not name or not doc:
        return False
    index = SceneIndex(validate_web_scene(doc))
    refs = {entry.metadata_ref for entry in names.options(name)}
    for obj in index.semantic_objects():
        oid = obj.object_id_in_scene
        if index.metadata_ref(oid) in refs or key(name) in {
            key(obj.object_name_in_scene or ""),
            key(index.semantic(oid).semantic_name or ""),
        }:
            return False
    return True


def pending(row, ctx):
    result = row["result"]
    trace = ctx.hook.trace
    cd = (result.get("metrics") or {}).get("context_decomposition") or {}
    steps = cd.get("steps") or []
    if len(steps) > 1 or any(s.get("route") != "scene_edit" for s in steps):
        return
    if ctx.retry:
        return ctx.previous
    if (
        ctx.previous
        and ctx.trace.get("clarify_edit")
        and result.get("clarification_question")
    ):
        return ctx.previous
    code = (result.get("error") or {}).get("code")
    gate = trace.get("gate", {})
    slots = trace.get("slots") or {}
    operation = slots.get("operation") or gate.get("operation")
    if ctx.missing_action:
        if operation and ctx.missing_action != operation:
            return
        operation = ctx.missing_action
    if code not in (MISSING, UNSUPPORTED) or gate.get("domain") != "scene_edit":
        return
    text = row["text"]
    name = ctx.missing or (slots.get("target") or {}).get("name")
    if code == MISSING and not absent(ctx.hook.engine.names, row["before"], name):
        return
    if not literal_operand(text, name) or not can_change(text, operation):
        return
    if steps and (
        steps[0].get("instruction") != text or steps[0].get("origin") != "current"
    ):
        return
    return {
        "kind": code,
        "operation": operation,
        "instruction": text,
        "name": name,
        "step": steps[0]["step_uid"] if steps else None,
        "catalog": ctx.hook.engine.names.revision,
    }


def stamp(lab, row, hook):
    _NOTE(lab, row, hook)
    ctx = ACTIVE.get()
    if not ctx or not ctx.enabled:
        return
    r = row["result"]
    receipt = None
    if (
        not row["commits"]
        and row["before"] == row["after"]
        and not row.get("staged_writes")
        and not r.get("executed")
    ):
        doc = row["after"]
        # Older direct replies carry no scene envelope. Complete it from the
        # committed snapshot. Never fabricate a commit or overwrite a conflict.
        for k, x in {
            "scene_id": doc["scene_id"],
            "scene_version": doc["scene_version"],
            "sceneDigest": scene_digest(doc),
        }.items():
            if r.get(k) is None:
                r[k] = x
        name = ctx.missing
        if (
            name
            and (ctx.retry or literal_operand(row["text"], name))
            and r.get("outcome") == "clarification_required"
            and (
                not r.get("error")
                or (
                    ctx.retry
                    and r["error"].get("code") == "context_needs_clarification"
                )
            )
            and absent(hook.engine.names, doc, name)
        ):
            r["error"] = {
                "code": MISSING,
                "message": r.get("reply"),
                "stage": "grounding",
                "target": name,
            }
        receipt = pending(row, ctx)
    if receipt:
        row["dialogue48"] = receipt
    # The sandbox issues its typed diagnostics after the local service
    # has finalized the task. Reconcile inside the same session lock,
    # before publishing the replayable receipt or clearing in_flight.
    store = lab.svc.tasks
    current = store.get(row["task_id"])
    if current["session"] != row["session"] or not current["terminal"]:
        raise RuntimeError("context_receipt_mismatch")
    if current["result"] != r:
        store.update(row["task_id"], current["state"], r, terminal=True)
        if store.get(row["task_id"])["result"] != r:
            raise RuntimeError("context_receipt_mismatch")
    # Publish pointer while still under the request lease. Recovery also
    # requires the matching immutable receipt and an unchanged scene.
    publish(
        Path(lab.current.parent) / "dialogue48.json",
        {"key": row["request"], "hash": digest(receipt)},
    )
