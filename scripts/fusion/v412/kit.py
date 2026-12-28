"""Export public contracts, checked fixtures and a portable offline receiver."""

import json
import shutil
import sys
import zipfile
from pathlib import Path

from jsonschema import Draft202012Validator

from robot_agent_brain.v4.vision import mark, write
from robot_agent_brain.world.handoff import HANDOFF_SCHEMA, validate_handoff
from robot_agent_brain.world.perception import saved_image, visible
from robot_agent_brain.world.store import WorldEvent, WorldSnapshot


def bundle(out):
    examples = out / "control_examples"
    mock = out / "mock_controller"
    mock.mkdir(exist_ok=True)

    def read(name):
        return json.loads((examples / name).read_text())

    schemas = {
        "world_graph": WorldSnapshot.model_json_schema(),
        "world_event": WorldEvent.json_schema(),
        "task_handoff": HANDOFF_SCHEMA,
    }
    for name, schema in schemas.items():
        schema.setdefault("$schema", "https://json-schema.org/draft/2020-12/schema")
        Draft202012Validator.check_schema(schema)
        write(out / f"{name}.schema.json", schema)
    for file in examples.glob("*.task.json"):
        validate_handoff(json.loads(file.read_text()))
    for file in examples.glob("[0-9]*.request.json"):
        val = json.loads(file.read_text())
        Draft202012Validator(schemas["world_event"]).validate(val)
        WorldEvent.validate_python(val)
    for tag in ("before", "held", "arrived", "placed"):
        state = read(tag + ".json")
        WorldSnapshot.model_validate(state)
        Draft202012Validator(schemas["world_graph"]).validate(state)
    state = read("arrived.json")
    proposal = read("placement.result.json")
    photo = saved_image(
        out / ".isolated/world.media",
        state["world_id"],
        proposal["placements"][0]["image_sha256"],
    )
    mark(photo, visible(state, "robot-01"), proposal["placements"]).save(
        examples / "suggested.png"
    )
    for name in ("turn1", "turn1b", "turn2", "missing"):
        row = read(name + ".result.json")
        src = out / ".isolated/brain" / row["sessionID"] / row["request_id"]
        for f in src.iterdir():
            if f.name in (
                "operation_memory.json",
                "task_skills-0.json",
                "inventory-0.json",
                "semantic.json",
            ) or (f.name == "numbered.png" and name == "turn1"):
                shutil.copyfile(f, examples / (name + "." + f.name))
    for name in ("world_graph_api.md", "task_handoff_api.md"):
        shutil.copyfile(Path("docs/v4") / name, out / name)
    shutil.copyfile(
        Path(__file__).with_name("mock_controller.py"), mock / "mock_controller.py"
    )
    (mock / "README.md").write_text("""# 模拟控制端

从交付包根目录运行。需要 Python 3.11 及以上，依赖 aiohttp、httpx 和 jsonschema。模拟接收端仅监听本机，使用包内的 Task Schema，按授权读取图。手部反馈、导航和选点示例由联调脚本驱动。

配置文件保存在本机私有目录，字段为 `token`、`receiver_token`、`robot`。分别填写控制端访问状态图的令牌、模拟接口的独立接收令牌和授权机器人 ID。接收端在配置文件旁保存 mock.sqlite3 以支持去重。请使用隔离的测试实例。

```bash
python mock_controller/mock_controller.py "$LAB/controller.json" --port 18842 --base http://127.0.0.1:18841
```

先阅读 [交接契约](../task_handoff_api.md) 和 [状态服务](../world_graph_api.md)。目录下的 JSON 是实测记录，依赖对应图版本，不能将归档的任务直接投递给当前版本。两次观测的示例请求未内嵌原图，复跑时由脚本以 image_base64 传入。联调过程不会下发运动。
""")
    dest = out / "control_kit.zip"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        for p in sorted(
            [
                *out.glob("*.schema.json"),
                *out.glob("*_api.md"),
                *mock.glob("*.py"),
                mock / "README.md",
                *examples.glob("*.json"),
                out / "architecture.svg",
            ]
        ):
            # Keep the exchange and graph snapshots, never private configs or raw tracing.
            if p.name.endswith("semantic.json"):
                continue
            b = p.read_bytes()
            if any(k in b for k in [b"/home/", b"Bearer sk-", b"base64,"]):
                raise ValueError(p)
            archive.writestr(p.relative_to(out).as_posix(), b)
    print(dest, dest.stat().st_size)


if __name__ == "__main__":
    bundle(Path(sys.argv[1]))
