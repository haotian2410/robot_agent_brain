"""Keep a typed step addressable after repeated questions and a server restart."""

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_manifest_lifecycle import fresh
from test_reliability_r1_modes import envelope, terminal
from test_reliability_r1_supervision import create_session
from test_web_service import configured

from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.manifest import entry
from robot_agent_brain.context_v3.manifest.protocol import Manifest
from robot_agent_brain.session.conversation_memory import FailureChain
from robot_agent_brain.web.service import create_http_app


@pytest.mark.parametrize("en", [False, True])
def test_http_long_goal_cancel_then_new_edit_after_restart(tmp_path, monkeypatch, en):
    async def scenario():
        ask = "Which object?" if en else "要操作哪一个物体？"
        request = "Move an object" if en else "移动一个物体"
        independent = "Move the apple 10 cm right" if en else "把苹果向右移动10厘米"
        log = []

        def mock(provider, view):
            log.append(view.current)
            if view.current == independent:
                assert not view.pending
                return fresh(view, view.current)
            assert not view.blocked
            assert view.pending[0].instruction == request
            return Manifest(intent="clarify", question=ask)

        monkeypatch.setattr(entry, "read", mock)
        for round_no in range(2):
            svc, world = configured(tmp_path)
            svc.config.context_mode = svc.app.pipeline.context_mode = "v3.1"
            svc.app.provider.fusion_router = True
            svc.app.provider.decide_routes = lambda items: ["scene_edit"] * len(items)
            async with TestClient(TestServer(create_http_app(svc))) as client:
                if not round_no:
                    sid = await create_session(client, "sim_truth")
                    s = svc._bind(sid)
                    svc.app.accept_browser_scene(sid, world.scene)
                    mem = s.conversation_memory
                    mem.active_failure_chain = FailureChain(
                        chain_id="old",
                        root_failure_turn_id="first",
                        root_instruction=request,
                    )
                    mem.pending_context = [
                        Pending(key="p1", route="scene_edit", instruction=request)
                    ]
                    mem.goals.lifecycle = "waiting"
                    mem.goals.current_goal = request
                    mem.goals.goal_id = "first"
                    svc.app._save_session(sid)

                async def send(key, cmd):
                    return await terminal(
                        client, svc, envelope(sid, "sim_truth", world, key, cmd)
                    )

                for i in range(6):
                    res = await send(f"c{round_no}-{i}", "That one" if en else "那一个")
                    assert res["outcome"] == "clarification_required", res
                    assert res["reply"] == ask, res["reply"]
                assert not world.receipt
                assert len(log) == 6 * (round_no + 1)
                if round_no:
                    res = await send("status", "status" if en else "任务进度")
                    assert res["outcome"] == "answered"
                    res = await send("cancel", "cancel" if en else "取消")
                    assert res["outcome"] == "answered", res
                    assert not world.receipt and len(log) == 12
                    res = await send("new", independent)
                    assert res["outcome"] == "scene_updated", res
                    assert len(log) == 13
                    assert world.calls.count(("POST", "/commitWorld")) == 1

    asyncio.run(scenario())
