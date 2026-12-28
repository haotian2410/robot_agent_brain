"""Send each measured LocalLab turn through aiohttp before verifying its trace.

This driver runs in one isolated interpreter and has no robot control port.
Generation is intercepted by the exact-input tape in paired49. Every activation,
submission and poll here crosses a real loopback socket.
"""

import asyncio
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.service import create_http_app


def through_http(base, ports):
    class Wire(base):
        client = runner = previous = after_restart = None

        async def _start(self):
            import service46

            svc = self.lab.svc
            assert not svc.supervisor.spec and not svc.config.execution_enabled
            self.client = TestClient(TestServer(create_http_app(svc)))
            # Startup also warms the OLS cache. Bind the frozen local catalog
            # before the background reader starts, not just during the turn.
            with patch.object(service46.service, "check_ols", self.lab.catalog.check):
                await self.client.start_server()
                async with asyncio.timeout(10):
                    while svc.assets_refreshing:
                        await asyncio.sleep(.01)
            ports.add(self.client.server.port)

        async def _request(self, method, path, body=None):
            resp = await self.client.request(method, path, json=body)
            assert resp.status == 200, (path, resp.status, await resp.text())
            return await resp.json()

        async def _submit(self, text, call, hook, kwargs):
            import service46

            lab = self.lab
            svc = lab.svc
            original = svc.execute
            returned = {}

            def execute(identifier):
                import integrated

                if isinstance(svc.tasks, integrated.Publication):
                    return original(identifier)
                row = svc.tasks.get(identifier)
                assert row["payload"]["command"] == text
                assert row["session"] == lab.sid
                returned[identifier] = call(text, hook=hook, **kwargs)
                return []

            if self.client is None:
                await self._start()
            restart_read = False
            if self.after_restart:
                item, last = self.after_restart
                receipt = await self._request("POST", "/startTask", item)
                assert receipt["taskID"] == last["taskID"] and receipt["terminal"]
                assert (
                    await self._request(
                        "GET", f"/queryTaskResult?taskID={last['taskID']}"
                    )
                ) == last
                self.after_restart = None
                restart_read = True
            before = lab.world.world()
            payload = {
                "sessionID": lab.sid,
                "browserID": "b",
                "command": text,
                "scene": before,
                "language": "zh-CN"
                if any("\u4e00" <= x <= "\u9fff" for x in text)
                else "en-US",
                "sceneDigest": digest(before),
                "clientRequestID": kwargs["request_id"],
                "new_task": kwargs["new"],
            }
            with (
                patch.object(svc, "execute", execute),
                patch.object(service46.service, "check_ols", lab.catalog.check),
            ):
                if self.previous is None or self.previous[0]["sessionID"] != lab.sid:
                    active = await self._request(
                        "POST", "/sessions", {"browserID": "b", "sessionID": lab.sid}
                    )
                    assert active["sessionID"] == lab.sid
                submitted = await self._request("POST", "/startTask", payload)
                i = submitted["taskID"]
                assert (await self._request("POST", "/startTask", payload))[
                    "taskID"
                ] == i
                polls = 0
                async with asyncio.timeout(120):
                    while True:
                        state = await self._request(
                            "GET", f"/queryTaskState?taskID={i}"
                        )
                        polls += 1
                        if state["terminal"]:
                            break
                        await asyncio.sleep(0.012)
                    await svc.queue.join()
                res = await self._request("GET", f"/queryTaskResult?taskID={i}")
                assert i in returned, (text, res.get("error"), res.get("reply"))
                trial = returned.pop(i)
                again = await self._request("POST", "/startTask", payload)
                assert again["taskID"] == i and again["terminal"]
                assert res == await self._request("GET", f"/queryTaskResult?taskID={i}")
                assert not svc.supervisor.failures and not lab.world.trajectories
                assert trial["task_id"] == i and trial["session"] == res["sessionID"]
                assert res.get("reply") and not res.get("executed")
                assert res["outcome"] == trial["result"]["outcome"]
                assert (
                    trial["commits"] <= 1 and trial["fresh"] and trial["retry_checked"]
                )
                assert not trial["commits"] or res["outcome"] == "scene_updated"
                self.previous = (payload, res)
                self.exchange = {
                    "task": i,
                    "session": lab.sid,
                    "request": kwargs["request_id"],
                    "reply": res["reply"],
                    "outcome": res["outcome"],
                    "digest": digest(res),
                    "duplicate_checks": 2,
                    "polls": polls,
                    "restart_read": restart_read,
                    "commits": trial["commits"],
                    "executed": False,
                }
                return trial

        def measure(self, text, new, sid, before):
            if self.runner is None:
                self.runner = asyncio.Runner()
            original = self.lab.turn

            def handle(user, *, hook=None, **kw):
                if hook is None:
                    return original(user, **kw)
                return self.runner.run(self._submit(user, original, hook, kw))

            with patch.object(self.lab, "turn", handle):
                row = super().measure(text, new, sid, before)
            if hasattr(self, "tape"):
                self.tape.results[-1]["http"] = self.exchange
            else:
                self.exchanges.append(self.exchange)
            return row

        def _stop(self):
            if self.runner is not None:
                try:
                    if self.client is not None:
                        ports.discard(self.client.server.port)
                        self.runner.run(self.client.close())
                finally:
                    self.runner.close()
                    self.runner = self.client = None

        def restart(self):
            self.after_restart = self.previous
            self.previous = None
            self._stop()
            super().restart()

        def close(self):
            self._stop()
            super().close()

    return Wire
