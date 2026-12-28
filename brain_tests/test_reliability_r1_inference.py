"""60 independent dependency-outage scenarios. No external ports or GPUs."""

import json
from threading import Event

import httpx
import pytest

from robot_agent_brain.models.qwen_http import QwenHTTPProvider, QwenProviderError
from robot_agent_brain.models.task_decomposition import DecompositionClarification
from robot_agent_brain.reliability import (
    Attempt,
    ReliabilityConfig,
    optional_probe,
    supervising,
)


def attempt(**settings):
    phases = []
    return Attempt(
        ReliabilityConfig(**settings), 1, "claim", lambda stage, **info: phases.append((stage, info))
    ), phases


def response(text):
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": "stop", "message": {"content": text}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        },
    )


def bad(kind, request):
    if kind == "timeout":
        raise httpx.ReadTimeout("internal", request=request)
    if kind == "offline":
        raise httpx.ConnectError("internal", request=request)
    if kind == "truncated_body":
        return httpx.Response(200, content=b"{")
    if kind == "bad_json":
        return response("{missing")
    if kind == "empty_choices":
        return httpx.Response(200, json={"choices": []})
    if kind == "wrong_type":
        return httpx.Response(200, json={"choices": [{"message": {"content": None}}]})
    return httpx.Response(int(kind), json={"error": "unavailable"})


@pytest.mark.parametrize("stage", ["task_understanding", "visual_observation"])
@pytest.mark.parametrize(
    "fault", ["timeout", "offline", "429", "502", "truncated_body", "bad_json", "empty_choices", "wrong_type"]
)
@pytest.mark.parametrize("restored", [False, True])
def test_inference_retry_once_before_effects(stage, fault, restored):
    seen = []

    def serve(req):
        seen.append((json.loads(req.content), req.extensions["timeout"]["read"]))
        if len(seen) == 2 and restored:
            return response('{"plan":"ok"}')
        return bad(fault, req)

    job, phases = attempt(model_timeout=4, complex_timeout=8)
    planner = QwenHTTPProvider("http://localhost/v1", "mock", transport=httpx.MockTransport(serve))

    def call():
        return planner._call(stage, "rules", "text", {"type": "object"})

    with supervising(job):
        if restored:
            assert call() == {"plan": "ok"}
        else:
            with pytest.raises(QwenProviderError) as failure:
                call()
            assert failure.value.code in {
                "model_timeout",
                "model_unavailable",
                "model_output_not_json",
                "model_envelope_invalid",
            }
    assert len(seen) == 2 and seen[0] == seen[1]
    assert seen[0][1] == (8 if stage == "visual_observation" else 4)
    assert len(job.events) == 1 and [p for p, _ in phases[-2:]] == ["retry", "planning"]
    assert phases[-1][1]["timeout"] is None
    assert planner.calls[1]["retry_index"] == 1
    assert all(not info["effect"] for _, info in phases)


@pytest.mark.parametrize("fault", ["offline", "503", "bad_json", "timeout"])
@pytest.mark.parametrize("backup", ["ok", "unavailable", "ambiguous", "conflict", "disable"])
def test_jev_downgrade_constrained_and_fail_closed(fault, backup):
    calls = []

    def serve(req):
        calls.append((req.url.port, json.loads(req.content), req.extensions["timeout"]["read"]))
        if req.url.port == 19101:
            assert "authorization" not in req.headers
            return bad(fault, req)
        assert req.headers.get("authorization") == "Bearer secret"
        if backup == "unavailable":
            return bad("offline", req)
        route = {"ok": "1Q2E", "ambiguous": "1?2E", "conflict": "1R2E"}[backup]
        return response(json.dumps({"r": route}))

    job, phases = attempt(router_fallback=backup != "disable", router_timeout=0.75)
    with httpx.Client(transport=httpx.MockTransport(serve)) as client, supervising(job):
        model = QwenHTTPProvider(
            "http://localhost:19100/v1",
            "planner-27b",
            api_key="secret",
            client=client,
            fusion_router_url="http://localhost:19101/v1",
        )
        model.fusion_router.client = client
        clauses = ["桌上有几个苹果？", "新增一个苹果"]
        if backup == "ok":
            assert [d.value for d in model.decide_routes(clauses)] == ["scene_query", "scene_edit"]
        else:
            exc = DecompositionClarification if backup in {"ambiguous", "conflict"} else QwenProviderError
            with pytest.raises(exc):
                model.decide_routes(clauses)
    assert [p for p, *_ in calls] == [19101, 19101] + ([] if backup == "disable" else [19100])
    assert len(model.fusion_router.calls) == len(model.calls) == len(calls)
    assert calls[0][2] == calls[1][2] == 0.75
    if backup != "disable":
        assert [p for p, _ in phases[-2:]] == ["fallback", "planning"]
        assert phases[-1][1]["timeout"] is None
        body = calls[-1][1]
        assert body["model"] == "planner-27b"
        assert body["response_format"]["json_schema"]["strict"] is True
        assert all(label in body["messages"][1]["content"] for label in clauses)
        assert not any(k in str(body) for k in ("sceneDigest", "sessionID", "image_base64"))


@pytest.mark.parametrize(
    "fault", ["missing", "hang", "decode", "offline", "restart", "memory", "parse", "uninitialized"]
)
def test_optional_parser_outage_cannot_select_an_action(fault):
    job, _ = attempt(parse_timeout=0.08)
    done, calls = Event(), []

    def parse(text):
        calls.append(text)
        if fault == "hang":
            done.wait(3)
            return ("late",)
        if fault == "restart" and len(calls) == 2:
            return ("source",)
        raise {
            "missing": ImportError,
            "decode": ValueError,
            "offline": ConnectionError,
            "restart": TimeoutError,
            "memory": MemoryError,
            "parse": KeyError,
            "uninitialized": RuntimeError,
        }[fault]("internal")

    try:
        with supervising(job):
            result = optional_probe("stanza", parse, "which object")
        assert result == (("source",) if fault == "restart" else None)
        assert len(calls) == (2 if fault in {"restart", "offline"} else 1)
        assert job.retire_worker == (fault == "hang")
        if fault != "restart":
            assert job.events[-1]["action"] == "standard"
    finally:
        done.set()
