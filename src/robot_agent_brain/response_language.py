"""Request-local rendering. Machine codes, metrics and raw diagnostics stay intact."""
from contextlib import contextmanager
from contextvars import ContextVar
import re

_active = ContextVar("brain_response_language", default=None)


@contextmanager
def responding_in(language):
    if language not in {None, "zh-CN", "en-US"}:
        raise ValueError("response_language_invalid")
    token = _active.set(language or _active.get() or "zh-CN")
    try:
        yield
    finally:
        _active.reset(token)


def language():
    return _active.get() or "zh-CN"


def turn_language(command, fallback):
    """The V3 display language belongs to the submitted turn, before C+D.

    A quoted inscription, unit, serial number or lone model ID doesn't
    determine the language. Retain the caller's locale for such replies.
    """
    plain = re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"', ' ', command)
    if re.search(r"[\u3400-\u9fff]", plain):
        return "zh-CN"
    if any(w.lower() not in {"mm","cm","rad","kg","deg","id","rgb","rgbd","ur","aabb"}
           for w in re.findall(r"\b[A-Za-z]{2,}\b", plain)):
        return "en-US"
    return fallback


STATE = {
    "已创建": ("created", "Created"), "已进入队列": ("queued", "Queued"),
    "进行中": ("running", "Running"), "等待澄清": ("clarification_required", "Waiting for clarification"),
    "任务完成": ("complete", "Complete"), "任务失败": ("failed", "Failed"),
    "service_restarted": ("interrupted", "Interrupted by service restart"),
}


def state_text(state, locale):
    code, english = STATE.get(state, (state, state))
    return {"state_code": code, "state_text": english if locale == "en-US" else state}


def query_reply(query):
    if getattr(query, "query_type", None) == "position":
        from .scene.query import position_reply
        return position_reply(query, english=True)
    if getattr(query, "query_type", None) == "state":
        from .scene.query import state_reply
        return state_reply(query, english=True)
    if query.count is not None:
        return f"Matching objects: {query.count}."
    if query.exists is not None:
        return "Yes, a matching object is present." if query.exists else "No matching object is present."
    if query.relation_holds is not None:
        return "Yes, the relation holds." if query.relation_holds else "No, the relation does not hold."
    if query.distances_m:
        return ", ".join(f"{query.names.get(i, 'Object')} (#{i}): {v:g} m" for i, v in query.distances_m.items())
    values = query.positions or query.states or query.names
    if values:
        return "; ".join(f"{query.names.get(i, 'Object')} (#{i}): {v}" for i, v in values.items())
    return "Matching object IDs: " + ", ".join(map(str, query.object_ids)) if query.object_ids else "No matching objects."


def english_reply(data):
    error = data.get("error") or {}
    code = error.get("code", "")
    if "unknown" in {data.get("scene_commit_status"), data.get("execution_status"),
                     (data.get("execution") or {}).get("effect")} or "reconciliation" in code:
        return "The final state is unknown. Verify the scene and execution report before continuing."
    if not code and (data.get("metrics") or {}).get("task_graph_drafts"):
        return "A draft task graph is available. Its control skills are unbound. No robot motion was executed."
    if not code and data.get("handoff_status") == "prepared":
        return "The dual-arm plan and 4.1 handoff package are ready. No robot motion was executed."
    if data.get("outcome") == "clarification_required" or data.get("turn_status") == "clarification_required":
        question = data.get("clarification_question") or error.get("clarification_question") or data.get("reply", "")
        if question and not re.search(r"[\u3400-\u9fff]", question):
            return question
        ids = (error.get("details") or {}).get("candidate_ids", [])
        if ids:
            return "Which object do you mean? Candidate IDs: " + ", ".join(map(str, ids)) + "."
        if "reference" in code:
            return "Which object or position should serve as the reference?"
        return "Which object, action or reference should I use?"
    if code:
        if code == "service_restarted":
            return "The service restarted before this task finished. Check its state before retrying."
        if "grounding_missing" in code or "unresolved" in code:
            return f"I could not find the requested object in this scene ({code})."
        if "unsupported" in code:
            return f"This operation is unavailable for the current scene or platform ({code})."
        return f"The task stopped ({code})."
    if data.get("executed") is True:
        return "The controller reports that the task executed."
    delivery = data.get("delivery_status")
    if delivery == "commands_exported" or data.get("outcome") == "plan_ready":
        return "The plan is ready. No robot motion was executed."
    if delivery == "scene_updated" or data.get("outcome") == "scene_updated":
        return "The layout was applied." if data.get("turn_kind") == "scene_layout" else "The scene was updated."
    if delivery == "robot_configured":
        return "The robot configuration is ready. No robot motion was executed."
    if delivery == "session_controlled":
        return "The session state was updated."
    return data.get("reply", "")


def localize_public(data, locale):
    data["response_language"] = locale
    if locale == "en-US":
        data["reply"] = english_reply(data)
        steps = (data.get("metrics") or {}).get("steps") or []
        if steps:
            completed = sum(s.get("state") == "completed" for s in steps)
            stopped = next((s for s in steps if s.get("state") == "stopped"), None)
            text = f"{completed} of {len(steps)} steps completed."
            for step in steps:
                if step.get("state") == "completed" and step.get("answer"):
                    text += f" Step {step['step']} — {step['answer']}"
            if stopped:
                text += f" Stopped at step {stopped.get('step') or steps.index(stopped) + 1} ({stopped.get('stop_reason') or stopped.get('outcome')})."
            # The default composite reply is written in Chinese. Query-only
            # turns already have their results in each localized step above.
            data["reply"] = (text if data.get("outcome") == "answered" and not stopped
                             else text + " " + data["reply"])

        if data.get("clarification_question"):
            data["clarification_question"] = data["reply"]
        if data.get("error"):
            error = dict(data["error"])
            error.setdefault("diagnostic_message", error.get("message"))
            error["message"] = data["reply"]
            if error.get("clarification_question"):
                error["clarification_question"] = data["reply"]
            data["error"] = error
    return data
