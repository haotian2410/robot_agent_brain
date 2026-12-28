"""Second development cycle for 4B. A description cannot be a generated location or a new constraint."""

import json

from robot_agent_brain.v4.vision import NUMBER


def typed(body, task, text, arms, version):
    if version == "P1" or task == "PickUp":
        return body
    body["messages"][0]["content"] += (
        " 只有原话明确要求选择层时layer为正整数，从下数或从上数的约束保留在原文中。没有指定层则layer=null。特殊区域的描述直接使用原指令，不猜测坐标。"
    )
    for x in body["response_format"]["json_schema"]["schema"]["anyOf"]:
        if "status" in x["properties"]:
            continue
        obj = x["properties"].get("placement", x)
        props = obj["properties"]
        if "layer" in props:
            props["layer"] = {"anyOf": [{"type": "null"}, NUMBER]}
            obj["required"].append("layer")
        if "placement_description" in props:
            props["placement_description"] = {"const": text}
    for i, m in enumerate(body["messages"]):
        if m["role"] != "assistant":
            continue
        answer = json.loads(m["content"])
        vals = answer.get("placement", answer)
        if "placement_description" in vals:
            vals["placement_description"] = body["messages"][i - 1][
                "content"
            ].splitlines()[-1]
            vals["layer"] = None
        if task in ("Open", "Close"):
            vals["layer"] = None
        m["content"] = json.dumps(answer, ensure_ascii=False)
    return body
