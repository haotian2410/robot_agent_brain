"""The CLI writer contract and the supervised web contract have distinct deliverables."""

import asyncio
import json

import pytest
from test_application_artifacts import Provider, robot
from test_reliability_r1_store import claimed, payload
from test_web_service import configured

from robot_agent_brain.application import BrainApplication
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.reliability import supervising
from robot_agent_brain.session.publication_store import PublicationStore
from robot_agent_brain.web.protocol import SessionRequest, StartTask, digest
from robot_agent_brain.web.task_store import TaskStore


@pytest.mark.parametrize("fault", ["report", "last_log"])
@pytest.mark.parametrize(
    "instruction", ["把苹果向右移动10厘米", "Move the apple 10 cm right"]
)
def test_durable_edit_does_not_depend_on_copy(
    tmp_path, monkeypatch, fault, instruction
):
    async def scenario():
        svc, browser = configured(tmp_path)
        sid = svc.activate(SessionRequest(browserID="b"))["sessionID"]
        before = browser.world()
        task = StartTask(
            sessionID=sid,
            browserID="b",
            clientRequestID="saved",
            scene=before,
            sceneDigest=digest(before),
            command=instruction,
        )

        def fail(*args, **kwargs):
            raise OSError("/tmp/sensitive disk error")

        if fault == "report":
            monkeypatch.setattr(svc.app.writer, "publish", fail)
        else:
            write = PublicationStore.write

            def log(self, record):
                if record["publication_status"] == "published":
                    fail()
                return write(self, record)

            monkeypatch.setattr(PublicationStore, "write", log)

        i = svc.admit(task)["id"]
        svc.worker = asyncio.create_task(svc.work())
        try:
            await asyncio.wait_for(svc.queue.join(), 6)
            result = svc.tasks.get(i)["result"]
            assert result["outcome"] == "scene_updated", result
            assert result["recovery"] == {"state": "completed", "can_retry": False}
            assert result["metrics"]["publication_warning"] == "artifact_write_failed"
            assert (
                result["commitReceipts"][-1]["transactionID"]
                == browser.receipt["transactionID"]
            )
            assert not result["artifacts"]
            assert "/tmp/sensitive" not in json.dumps(result)
            assert not svc.tasks.binding(sid)["uncertain"]
            assert svc.admit(task)["id"] == i
            assert browser.calls.count(("POST", "/commitWorld")) == 1
            assert (
                svc.app.store.load(sid).scene.scene_version
                == before["scene_version"] + 1
            )
        finally:
            await svc.supervisor.close()
            svc.tasks.close()
            svc.catalog_client.close()
            svc.probe_client.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["checkpoint", "commands"])
def test_mandatory_files_still_fail_closed(tmp_path, monkeypatch, failure):
    store = TaskStore(tmp_path / "queue")
    try:
        sid = store.activate("user")
        attempt = claimed(store, payload(sid))
        app = BrainApplication(
            BrainConfig(
                provider="replay", planner="recipe", output_dir=str(tmp_path / "out")
            ),
            provider=Provider(robot()),
        )

        def fail(*args, **kwargs):
            raise OSError("mandatory write failed")

        if failure == "checkpoint":
            monkeypatch.setattr(app, "_save_session", fail)
        else:
            monkeypatch.setattr(app.writer, "publish", fail)
        with supervising(attempt):
            report = app.handle("把两个苹果放进篮子")
        assert report.run_status == "failed" and report.delivery_status == "none"
        assert report.error.code == "artifact_write_failed"
        assert not report.artifacts and not report.preview
    finally:
        store.close()
