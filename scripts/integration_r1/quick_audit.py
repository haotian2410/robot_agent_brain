"""Read and compile the deployed OLS menu without executing any commands."""

import json
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from robot_agent_brain.adapters.ols_index import index_by_id
from robot_agent_brain.web.quick_tasks import read_preset, validate_sequence


def main(root):
    data = root / "stack/ols-live/data"
    index = index_by_id(json.loads((data / "scenes/scene_index.json").read_bytes()))
    output = []
    for path in sorted(
        data.glob("scenes/*/quick_tasks.json"), key=lambda p: int(p.parent.name)
    ):
        doc = json.loads(
            (path.parent / (index[int(path.parent.name)] + ".json")).read_bytes()
        )
        for row in doc["quick_commands"]:
            result = {"scene": doc["scene_id"], **row}
            try:
                zh, en = [
                    read_preset(
                        data,
                        SimpleNamespace(
                            scene=doc, quickCommandIds=[row["id"]], language=lang
                        ),
                    )
                    for lang in ["zh-CN", "en-US"]
                ]
                validate_sequence(zh.commands)
                assert (
                    zh.commands == en.commands
                    and zh.label == row["command_zh"]
                    and en.label == row["command_en"]
                )
                result.update(
                    skills=[c["skill_name"] for c in zh.commands],
                    status="compiled",
                    source_digest=zh.source_digest,
                )
            except (KeyError, ValueError, AssertionError) as err:
                result.update(status=str(err) or type(err).__name__)
            output.append(result)
    audit = {
        "entries": len(output),
        "outcomes": dict(Counter(o["status"] for o in output)),
        "rows": output,
    }
    (root / "tests/quick.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2)
    )
    print(len(output), audit["outcomes"])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
