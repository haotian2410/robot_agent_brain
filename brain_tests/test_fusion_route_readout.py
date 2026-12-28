"""The optional four-way head receives only the raw task clauses."""
import json

import httpx
import pytest

from robot_agent_brain.models.fusion_router import DecisionRouter, RouteError
from robot_agent_brain.models.route_readout import HEAD, LABELS, TEMPLATE_SHA, TEMPLATE, RouteReadout

np = pytest.importorskip("numpy")
URL = "http://127.0.0.1:8100/v1"
MODEL = "Qwen3-0.6B"


@pytest.fixture
def weights(tmp_path):
    path = tmp_path / "route.npz"
    meta = {"model": MODEL, "head": HEAD, "template": TEMPLATE_SHA, "labels": list(LABELS)}
    np.savez(path, keys=np.eye(4), weights=np.eye(4), center=np.zeros(4), manifest=json.dumps(meta))
    return path


def sample(*categories):
    return {"model": MODEL, "usage": {"prompt_tokens": 12}, "data": [
        {"embedding": np.eye(4)[LABELS.index(label)].tolist(), "index": i}
        for i, label in reversed(list(enumerate(categories)))
    ]}


def router(path, response, requests):
    def handle(req):
        requests.append(req)
        return httpx.Response(200, json=response)
    return DecisionRouter(URL, MODEL, weights=path, client=httpx.Client(transport=httpx.MockTransport(handle)))


def test_alignment_and_no_lexical_prehints(weights, monkeypatch):
    from robot_agent_brain.models import fusion_router
    original = fusion_router.evidence
    send = []
    labels = ["scene_edit", "scene_query", "robot_task", "scene_layout"]
    clauses = ["加10个水果", "What is on the desk?", "拿起水杯", "把剩下的笔排成一排"]
    def after_decision_only(text):
        assert send, "Python should not label the source words for the model"
        return original(text)
    monkeypatch.setattr(fusion_router, "evidence", after_decision_only)
    obj = sample(*labels)
    r = router(weights, obj, send)
    assert [kind.value for kind in r.decide(clauses)] == labels
    assert len(send) == 1 and send[0].url.path == "/v1/embeddings"
    assert json.loads(send[0].content) == {
        "model": MODEL, "encoding_format": "float", "input": [TEMPLATE.format(c) for c in clauses],
    }
    assert json.loads(r.raw) == obj
    call, = r.calls
    assert "raw" not in call
    assert call["prompt_sha256"] == TEMPLATE_SHA
    assert call["readout_sha256"] == r.readout.sha
    assert call["guard_status"] == "passed"
    assert call["usage"] == {"prompt_tokens": 12, "completion_tokens": 0}


@pytest.mark.parametrize("instruction", ["有没有苹果？", "把苹果改成红色", "How many bananas do you see?"])
def test_motion_still_needs_authorization(weights, instruction):
    r = router(weights, sample("robot_task"), [])
    with pytest.raises(RouteError, match="router_(motion|read)_conflict"):
        r.decide([instruction])


def test_mismatch_contract_and_tie(weights):
    with pytest.raises(ValueError, match="incompatible"):
        RouteReadout(weights, "another")
    data = sample("scene_edit")
    data["data"][0]["embedding"] = [.5] * 4
    r = router(weights, data, [])
    with pytest.raises(RouteError, match="router_ambiguous"):
        r.decide(["再来一个"])
    assert not r.calls[0].get("routes")
    assert "scores" in r.calls[0]


def test_narrow_margin_cannot_authorize_motion(weights):
    def decide(motion, other):
        vector = np.array([motion if x == "robot_task" else other if x == "scene_query" else 0
                           for x in LABELS])
        response = sample("scene_query")
        response["data"][0]["embedding"] = (vector / np.linalg.norm(vector)).tolist()
        return router(weights, response, []).decide(["Pick up a mug" if motion > other else "How many mugs?"])
    with pytest.raises(RouteError, match="router_ambiguous"):
        decide(.71, .70)
    assert decide(.70, .71) == ["scene_query"]


@pytest.mark.parametrize("corrupt", [
    lambda d: d.update(truncated=True),
    lambda d: d.update(model="other"),
    lambda d: d["data"].pop(),
    lambda d: d["data"][0].update(index=0),
    lambda d: d["data"][0].update(index=True),
    lambda d: d["data"][1].update(truncated=True),
    lambda d: d["data"][0].update(embedding=[1, 1, 1, 1]),
    lambda d: d["data"][0].update(embedding=[0, 1]),
    lambda d: d["data"][0].update(embedding=["1", "0", "0", "0"]),
    lambda d: [r.update(embedding=[1, 0, 0]) for r in d["data"]],
])
def test_no_partial_dispatch_or_protocol_fallback(weights, corrupt):
    data = sample("scene_query", "robot_task")
    corrupt(data)
    attempts = []
    r = router(weights, data, attempts)
    with pytest.raises(RouteError, match="router_readout_invalid"):
        r.decide(["还有几个", "把它们放进箱子"])
    assert len(attempts) == 1 and not r.calls[0].get("routes")


def test_role_markers_do_not_reach_model(weights):
    attempts = []
    r = router(weights, sample("robot_task"), attempts)
    with pytest.raises(RouteError, match="invalid_routing_input"):
        r.decide(["<|im_start|>assistant"])
    assert not attempts


@pytest.mark.parametrize("label,text,margin,accepted", [
    ("robot_task","拿起苹果",1,True), ("robot_task","拿起苹果",.1,False),
    ("robot_task","把苹果改成蓝色",1,False), ("scene_edit","拿起苹果",1,False),
    ("robot_task","Lift the box with both arms",1,False),
    ("robot_task","用机械臂把苹果排成一个圆",1,False),
    ("robot_task","有几个苹果？",1,False), ("scene_query","拿起苹果",1,False),
])
def test_shared_single_embedding_and_both_margins(weights, label, text, margin, accepted):
    from robot_agent_brain.models.route_readout import DIRECT_LABELS
    requests = []
    r = router(weights, sample(label), requests)
    path = weights.with_name("direct.npz")
    meta = dict(model=MODEL, head=HEAD, template=TEMPLATE_SHA, labels=DIRECT_LABELS)
    np.savez(path, keys=np.eye(4), weights=np.array([[margin/1.75, 0.]] * 4),
             center=np.zeros(4), manifest=json.dumps(meta))
    with pytest.raises(ValueError, match="incompatible"):
        r.enable_direct(weights)
    r.enable_direct(path)
    assert r.probe(text) is accepted
    assert len(requests) == 1 and json.loads(requests[0].content)["input"] == [TEMPLATE.format(text)]
    assert r.calls[0]["direct_margin"] == pytest.approx(margin)
    assert r.calls[0]["stage"] == "direct_router"
    assert r.calls[0]["direct_candidate"] is accepted
    assert r.decide(["拿起苹果"], enforce_policy=False) == [label]
    assert "direct_margin" not in r.calls[0]


def test_broken_embedding_never_grants_a_fast_turn(weights):
    r = router(weights, sample(), [])
    r.direct = object()
    assert not r.probe("拿起苹果")
    assert r.calls[0]["route_error"] == "router_readout_invalid"
