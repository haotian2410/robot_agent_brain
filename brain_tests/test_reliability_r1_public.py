"""60 user-facing failures and questions, 40 malformed HTTP envelopes."""

import asyncio
import json
import re

import pytest

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from test_web_service import configured

from robot_agent_brain.web.replies import category, render
from robot_agent_brain.web.service import create_http_app

SECRET = "QwenProviderError: schema_bad /tmp/internal Bearer raw-token\nTraceback"
LOCALES = ["zh-CN", "en-US"]
FAILURES = {
    "task_busy": "busy",
    "task_scene_digest_or_command_invalid": "stale",
    "asset_not_found": "missing",
    "grounding_missing": "missing",
    "workspace_bounds": "space",
    "object_overlap": "space",
    "execution_capability_unsupported": "unsupported",
    "robot_unregistered": "unsupported",
    "session_browser_not_active": "binding",
    "image_invalid": "image",
    "camera_binding_invalid": "image",
    "session_reconciliation_required": "unknown",
    "gateway_commit_unknown": "unknown",
    "model_timeout": "timeout",
    "worker_timeout": "timeout",
    "service_restarted": "restart",
    "service_storage_unavailable": "storage",
    "model_unavailable": "offline",
    "router_unavailable": "offline",
    "task_result_missing": "system",
    "idempotency_conflict": "conflict",
    "context_snapshot_changed": "stale",
    "runtime_input_mismatch": "mode",
    "context_schema_invalid": "planning",
}
QUESTIONS = {
    "scene_reference_unresolved": "reference",
    "context_candidates_not_selected": "reference",
    "router_ambiguous": "intent",
    "router_motion_conflict": "intent",
    "context_goal_ambiguous": "reference",
    "context_needs_clarification": "intent",
}


def assert_locale(text, lang):
    assert isinstance(text, str) and text.strip()
    assert bool(re.search("[一-龥]", text)) == (lang == "zh-CN")
    assert all(x not in text for x in ("QwenProvider", "raw-token", "Traceback", "/tmp/", "schema_bad"))


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("code,tag", list({**FAILURES, **QUESTIONS}.items()))
def test_response_is_stable_and_diagnostic_free(lang, code, tag):
    assert category(code) == tag
    waiting = code in QUESTIONS
    result = {
        "outcome": "clarification_required" if waiting else "failed",
        "reply": SECRET,
        "executed": False,
        "metrics": {"steps": [{"state": "completed"}, {"state": "stopped"}]},
        "error": {
            "code": code,
            "message": SECRET,
            "diagnostic_message": SECRET,
            "details": {"diagnostic_id": "task-3", "reason": SECRET, "text": SECRET},
        },
    }
    if waiting:
        result["question"] = result["clarification_question"] = SECRET
    output = render(result, lang)
    assert output == render(output, lang)
    assert output["error"]["code"] == code
    assert output["error"]["message"] == output["reply"]
    assert output["error"]["details"]["diagnostic_id"] == "task-3"
    assert "raw-token" not in json.dumps(output)
    assert_locale(output["reply"], lang)
    if waiting:
        assert output["clarification_question"] == output["reply"]
    assert result["reply"] == SECRET


INVALID = [
    ("clientRequestID", None),
    ("command", ""),
    ("command", ["bad"]),
    ("command", "A" * 20001),
    ("command", "   "),
    ("command", False),
    ("runtime_mode", "fake"),
    ("runtime_mode", "real"),
    ("language", "fr"),
    ("sceneDigest", "INVALID"),
    ("sceneDigest", "a" * 64),
    ("browserID", "wrong"),
    ("scene", {}),
    ("scene", ["bad"]),
    ("scene_version", -4),
    ("scene_id", 900000),
    ("scene_sub_version", -1),
    ("change_kind", "untrusted"),
    ("quickCommandIds", ["t"]),
    ("secret_extra_field", SECRET),
]


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("param,value", INVALID, ids=[f"{n}-{k}" for n, (k, _) in enumerate(INVALID)])
def test_invalid_submission_is_rejected_without_poisoning_session(tmp_path, lang, param, value):
    async def scenario():
        service, browser = configured(tmp_path)
        async with TestClient(TestServer(create_http_app(service))) as client:
            session = await (await client.post("/sessions", json={"browserID": "b"})).json()
            from robot_agent_brain.web.protocol import digest

            command = "Move the apple 10 cm right" if lang == "en-US" else "把苹果向右移动10厘米"
            original = {
                "sessionID": session["sessionID"],
                "clientRequestID": "r1",
                "browserID": "b",
                "scene": browser.world(),
                "sceneDigest": digest(browser.world()),
                "language": lang,
                "command": command,
            }
            payload = {**original, param: value}
            if param == "command" and isinstance(value, str) and len(value) > 20000 and lang == "zh-CN":
                payload[param] = "放" * len(value)
            response = await client.post("/startTask", json=payload)
            assert response.status in {400, 404, 409, 422}, await response.text()
            result = await response.json()
            assert not service.tasks.busy()
            assert_locale(result["error"]["message"], lang)
            assert SECRET not in str(result)
            assert client and not browser.receipt
            # The rejected payload never owns the request key, session or lease.
            good = await client.post("/startTask", json=original)
            assert good.status == 200, await good.text()
            identifier = (await good.json())["taskID"]
            await asyncio.wait_for(service.queue.join(), 5)
            final = service.tasks.get(identifier)
            assert final["terminal"] and final["result"]["outcome"] == "scene_updated", final["result"]
            assert browser.calls.count(("POST", "/commitWorld")) == 1

    asyncio.run(scenario())
