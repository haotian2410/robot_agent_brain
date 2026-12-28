"""RGB-only providers and a frame-local task protocol. No simulator imports."""

import base64
import hashlib
import json
from io import BytesIO
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from jsonschema import Draft202012Validator
from PIL import Image, ImageDraw

from ..semantic_context import VISUAL
from .catalog import TaskSkillCatalog as Catalog


def obj(props, *required):
    return dict(
        type="object",
        properties=props,
        additionalProperties=False,
        required=list(required),
    )


def array(item, **kwargs):
    return dict(type="array", items=item, **kwargs)


TEXT = {"type": "string", "minLength": 1}
NUMBER = {"type": "integer", "minimum": 1}
AXIS = {"type": "integer", "minimum": 0, "maximum": 1000}
BOX = array(AXIS, minItems=4, maxItems=4)
OBJECT = obj(
    dict(
        ref=TEXT,
        label=TEXT,
        kind=TEXT,
        bbox_2d=BOX,
        color=TEXT,
        support={"enum": ["surface", "multiple_surfaces", "compartments", "unknown"]},
        surfaces=array(obj(dict(layer=NUMBER, bbox_2d=BOX), "bbox_2d")),
        open_state={"enum": ["open", "closed", "unknown"]},
    ),
    "ref",
    "kind",
    "label",
    "bbox_2d",
)
DETECTION = obj(dict(objects=array(OBJECT)), "objects")
RELATIONS = ["inside", "on", "left", "right", "front", "behind", "visual_placement"]


class ObservationProvider(Protocol):
    def evidence(self, *args, **kwargs) -> dict: ...


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def px(xy, size):
    return [round(axis * (length - 1) / 1000) for axis, length in zip(xy, size)]


def mark(image, objects, points=()):
    image = image.copy()
    draw = ImageDraw.Draw(image)
    for row in objects:
        box = row["bbox_2d"]
        pt = px(box[:2], image.size)
        draw.rectangle(pt + px(box[2:], image.size), outline="#009cff", width=2)
        draw.text(
            pt, str(row["id"]), fill="white", stroke_width=2, stroke_fill="#0053a0"
        )
    for row in points:
        x, y = row["pixel_xy"]
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill="#ff4820", outline="white")
        draw.text(
            (x + 6, y), str(row["item_id"]), stroke_width=2, stroke_fill="#892500"
        )
    return image


def ask(model, folder, stage, prompt, data, images, schema, retry=0, *, reminder=None):
    parts = [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
    for image in images:
        buf = BytesIO()
        image.save(buf, "PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        parts.append({"type": "image_url", "image_url": {"url": url}})
    if reminder:
        parts.append({"type": "text", "text": reminder})
    if stage == "task_skills" and data.get("operation_memory"):
        # End with the actual user turn, not a prior proposal or an image.
        parts.append(
            {
                "type": "text",
                "text": "本轮用户唯一指令（先判断是否撤销、修订或继续）\n"
                + data["instruction"],
            }
        )
    result = model._call(
        stage,
        prompt,
        parts,
        schema,
        response_format="json_schema",
        max_completion_tokens=4096,
        retry_index=retry,
    )
    write(folder / f"{stage}-{retry}.json", result)
    Draft202012Validator(schema).validate(result)
    return result


def _observation_view(image):
    """Give small foreground items sufficient visual tokens in the RGB pass.

    Use an isotropic resize only. All normalized boxes still refer to the
    uncropped source, whose bytes, dimensions and identity stay authoritative.
    """
    scale = min(2.0, 1280 / max(image.size))
    if scale <= 1:
        return image
    size = tuple(max(1, round(axis * scale)) for axis in image.size)
    return image.resize(size, Image.Resampling.LANCZOS)


class RealVisionProvider:
    def __init__(self, rgb, camera_id):
        if not rgb or camera_id is None:
            raise ValueError("rgb_or_camera_missing")
        self.image = Image.open(BytesIO(rgb))
        if self.image.width * self.image.height > 24000000:
            raise ValueError("image_too_large")
        self.image = self.image.convert("RGB")
        self.rgb = rgb
        self.meta = dict(
            observation_id=uuid4().hex,
            camera_id=camera_id,
            image_size=list(self.image.size),
            image_sha256=hashlib.sha256(rgb).hexdigest(),
        )

    @classmethod
    def notification(cls, event, camera_id=None):
        data = event["data"]
        frames = [
            f
            for f in data["images"]
            if camera_id is None or str(f["id"]) == str(camera_id)
        ]
        if len(frames) != 1:
            raise ValueError("select_one_primary_camera")
        f = frames[0]
        return cls(base64.b64decode(f["rgb"]["data_base64"], validate=True), f["id"])

    def evidence(self, model, folder, instruction, memory):
        prompt = Path(__file__).with_name("observation_v8.txt").read_text()
        schema=DETECTION
        if VISUAL.get() is not None:
            from copy import deepcopy
            schema=deepcopy(DETECTION)
            schema["properties"]["objects"]["items"]["properties"].pop("surfaces")
            prompt += "\n可辨时报告颜色color。多层或分格支撑物标为support=multiple_surfaces或compartments。需要排布时同时识别可见支撑面和占用物。记忆只用于明确寻找目标，不证明当前物体可见。"
            prompt += "\n放置目标有固定的内部分区或多个承载面时，用一个编号框住整个支撑物并注明 support 类型。固定分区留给后续选点，不单独编号。独立开合的机构仍按开合目标识别。"
        else:
            prompt += "\n可辨时报告颜色color。多层或分格支撑物标为support=multiple_surfaces或compartments，surfaces列出实际可见承载区bbox_2d、已知层号layer，勿用整体框代替层板。需要排布时同时识别可见支撑面、指定区域和占用物。记忆只用于明确寻找目标，不证明当前物体可见。"
        raw = ask(
            model,
            folder,
            "observation_v8",
            prompt,
            dict(instruction=instruction, memory=memory),
            [_observation_view(self.image) if VISUAL.get() is not None else self.image],
            schema,
        )
        objects = []
        refs = set()
        for row in raw["objects"]:
            x, y, r, b = row["bbox_2d"]
            if x >= r or y >= b or row["ref"] in refs:
                raise ValueError("observation_box_or_reference_invalid")
            refs.add(row["ref"])
            objects.append(dict(row, id=len(objects) + 1))
        return dict(self.meta, objects=objects)


class SimulationVisionProvider(RealVisionProvider):
    @classmethod
    def from_frame(cls, frame):
        # Discard projection boxes, depth, scene IDs and segmentation before deriving evidence.
        camera = frame.camera_id
        if isinstance(camera, str) and camera.isascii() and camera.isdecimal():
            camera = int(camera)  # Gateway serializes numeric camera IDs as strings.
        return cls(frame.rgb, camera)


def plan_schema(arms):
    variants = []
    for skill in Catalog.available(arms):
        props = dict(
            skill={"const": skill.name},
            arm={"enum": ["arm1", "arm2"][:arms]},
            item=NUMBER,
            step=NUMBER,
        )
        required = ["skill", "step", "arm", *skill.roles]
        if skill.effect in {"open", "close"}:
            props.update(
                layer=NUMBER,
                angle_deg={"type": "number", "exclusiveMinimum": 0, "maximum": 360},
                distance_m={"type": "number", "exclusiveMinimum": 0, "maximum": 2},
            )
        if "target" in skill.roles:
            props["target"] = NUMBER
        if skill.effect in {"release", "transfer"}:
            if VISUAL.get() is not None:
                target = props.pop("target")
                variants.append(obj(dict(props,relation={"const":"visual_placement"},target=target,
                                         group_id=TEXT,description=TEXT),
                                    *required,"relation","group_id","description"))
                variants.append(obj(dict(props,relation={"enum":RELATIONS[:-1]},target=target,
                                         distance_m={"type":"number","minimum":0}),
                                    *required,"relation"))
                continue
            props.update(
                layer=NUMBER,
                base_relation={"enum": RELATIONS[:-1]},
                relation={"enum": RELATIONS},
                distance_m={"type": "number", "minimum": 0},
                group_id=TEXT,
                description=TEXT,
            )
            required.append("relation")
        variants.append(obj(props, *required))
    # Do not force a canceled or ambiguous turn to produce a dummy skill.
    return {
        "anyOf": [
            obj(
                dict(status={"const": "cancel"}, skills={"const": []}),
                "status",
                "skills",
            ),
            obj(
                dict(
                    status={"const": "ready"},
                    skills=array({"anyOf": variants}, minItems=1),
                ),
                "status",
                "skills",
            ),
            obj(
                dict(status={"const": "clarify"}, skills={"const": []}, question=TEXT),
                "status",
                "skills",
                "question",
            ),
            obj(
                dict(
                    status={"const": "unsupported"}, skills={"const": []}, question=TEXT
                ),
                "status",
                "skills",
            ),
        ]
    }


def mechanism_state(row):
    if row.get("open_state"):
        return row["open_state"]
    if str(row.get("kind", "")).casefold() in {
        "cabinet", "drawer", "microwave", "door", "oven", "fridge", "refrigerator"
    }:
        return "unknown"
    return None


def compile_preview(plan, objects, arms, hands=None):
    """Check state and build a non-dispatchable preview. No arm state is committed."""
    table = {row["id"]: row for row in objects}
    opened = {k: state for k, v in table.items() if (state := mechanism_state(v))}
    if VISUAL.get() is not None:
        for o in objects:
            if o.get("open"):
                opened[o["id"]]="open" if o["open"]==[True] else "unknown"
    held = dict(hands or {})
    if arms not in (1, 2) or not set(held).issubset(("arm1", "arm2")[:arms]):
        raise ValueError("invalid_arm_state")
    occupied = [item for item in held.values() if item is not None]
    if (
        len(table) != len(objects)
        or len(set(occupied)) != len(occupied)
        or not set(occupied) <= table.keys()
    ):
        raise ValueError("unresolved_observation_identity")
    rows, groups, locations = [], {}, {}
    if (plan["status"] == "ready") != bool(plan["skills"]):
        raise ValueError("inconsistent_plan_status")

    def append(name, arm, params, step):
        rows.append(
            dict(
                command_id=str(len(rows) + 1),
                skill_name=name,
                arm=arm,
                parameters=params,
                source_step=step,
                depends_on=[rows[-1]["command_id"]]
                if rows and rows[-1]["arm"] != arm
                else [],
            )
        )

    previous = 0
    Draft202012Validator(plan_schema(arms)).validate(plan)
    for op in plan["skills"]:
        skill = Catalog.by_name[op["skill"]]
        item, arm, target = op["item"], op["arm"], op.get("target")
        other = "arm2" if arm == "arm1" else "arm1"
        if (
            not previous <= op["step"] <= previous + 1
            or skill.arms > arms
            or any(op[k] not in table for k in skill.roles)
        ):
            raise ValueError("unbound_or_unordered_skill")
        previous = op["step"]
        if item == target or held.get(other) == item:
            raise ValueError("invalid_item_role")
        name = skill.name
        params = {"target": item}
        if skill.effect in {"open", "close"}:
            if held.get(arm):
                raise ValueError("mechanism_or_hand_invalid")
            state = "open" if skill.effect == "open" else "closed"
            if opened.get(item, "unknown") == state:
                continue
            if "angle_deg" in op and "distance_m" in op:
                raise ValueError("mechanism_unit_conflict")
            params.update(
                {k: op[k] for k in ("layer", "distance_m", "angle_deg") if k in op}
            )
            opened[item] = state
        elif held.get(arm) not in (None, item):
            raise ValueError("hand_occupied")
        elif skill.effect == "acquire":
            if held.get(arm) == item:
                continue
            held[arm] = item
        elif skill.effect in {"release", "transfer"}:
            if skill.effect == "release" and held.get(arm) != item:
                raise ValueError("empty_hand")
            rel = op["relation"]
            if (
                op.get("base_relation", rel) == "inside"
                and opened.get(target, "open") != "open"
            ):
                raise ValueError("open_required")
            if rel in {"inside", "on"} and table[target].get("support") in {
                "multiple_surfaces",
                "compartments",
            }:
                raise ValueError("visual_required")
            place = {"target": target}
            if rel == "visual_placement":
                if (
                    not op.get("group_id")
                    or not op.get("description")
                    or "distance_m" in op
                ):
                    raise ValueError("visual_intent_required")
                if op.get("base_relation"):
                    place["relation"] = op["base_relation"]
                groups.setdefault(op["group_id"], []).append((op, place))
            else:
                if any(
                    k in op
                    for k in ("group_id", "description", "layer", "base_relation")
                ):
                    raise ValueError("unexpected_visual_intent")
                place["relation"] = rel
                if "distance_m" in op:
                    place["distance_m"] = op["distance_m"]
            if held.get(arm) == item:
                name, params = "PlaceOn", place
            else:
                params = {"PickUp": params, "PlaceOn": place}
            locations[item] = [rel, target]
            held[arm] = None
        elif skill.effect == "handover":
            if held.get(arm) != item or held.get(other):
                raise ValueError("handover_state_invalid")
            held[other], held[arm] = item, None
            params = {"source": item, "target": target}
        else:
            if skill.effect == "cooperate":
                if held.get(other) not in (None, target):
                    raise ValueError("receiving_hand_occupied")
                for side, oid in ((arm, item), (other, target)):
                    if held.get(side) is None:
                        append(
                            Catalog.by_operation["grasp"].name,
                            side,
                            {"target": oid},
                            op["step"],
                        )
                name = skill.control
                held[other] = target
            held[arm] = item
            params = {"source": item, "target": target}
        append(name, arm, params, op["step"])
    return rows, groups, dict(hands=held, open_state=opened, locations=locations)


def _task_plan(model, folder, numbered, obs, instruction, memory, arms, hands):
    prompt = """从本帧编号图规划全部有序任务技能。只用当前物体编号。记忆中的历史计划没有执行，新图重新定位，修订时保留未修改的目标。
充分利用可见物体，当前图中存在来源和目标就规划完整搬运，不需要标定、把手或抓取点等底层证据。
返回 JSON，成功时 status=ready，skills 是有序列表，每个条目的 skill 用目录名称，item 和 target 是表中的整数 id。
一次搬运用 PickAndPlace，不要额外抓取。保持用户的目标关系。只有无法唯一确认操作对象时才提问并填写 question。
逐个实例列全，step 从1开始表示原句步骤，同一子句可多个技能。arm1为第一臂，双臂按持物和可达方位分配。
放入可开合机构前，closed或unknown先Open，已经open直接使用。按画面左右，前方是画面下方，后方是上方。
""" + ("""单件放到多层、分格、边缘、特定区域等也用visual_placement，按原句保留层号layer，未限定时自行选可见空位。普通放置用inside/on/left/right/front/behind。只有排列、分区、特定图案等无法用普通关系表达的操作才用visual_placement，
""" if VISUAL.get() is None else """放置任务先区分用户指定的是完整物体，还是物体上的某个位置。
1. 目标是整体物体的某个区域、分格、层面、边角或空位，或目标有多个可用承载面，或需要整体图案布局，统一填 relation=visual_placement。target 选择整体支撑物编号，description 照录放置要求，给出 group_id。即使局部区域在图里单独编号，它也只是位置提示。禁止将局部区域当成单独容器。具体位置由下一步看图决定。
2. 普通整件容器、单一表面或物体外部相对方位用 inside/on/left/right/front/behind。独立开合机构仍以该机构为目标。
""") + """对于可见的物体集合和确定的布局要求，所有成员逐一列出；具体点位、间距、形状细节和顺序交给下一步统一规划，不需要用户指定坐标或确认摆法。
每个成员填写相同group_id，description保留整体要求，target是可见支撑面编号。缺目标或有歧义时clarify，
取消用cancel，无法表达用unsupported，这些情况skills为空。\n""" + Catalog.describe(arms)
    if memory:
        prompt += (
            "\n先判断当前轮的目的。operation_memory 只记录历史，不能独立触发搬运。"
            "若撤回待办且没有替代目标，只输出 cancel 和空列表。"
            "若修改或追加，才结合未执行的相关目标规划。以最后的 instruction 为准。"
        )
    if hands:
        prompt += "\nconfirmed_hands 是本帧已核验的持物编号。直接复用，另一只空闲手可用于独立任务。"
    data = dict(
        operation_memory=memory,
        observation=obs,
        arms=arms,
        confirmed_hands=hands,
        instruction=instruction,
    )
    if VISUAL.get() is not None:
        multi=[o["id"] for o in obs["objects"] if o.get("support") in
               {"compartments","multiple_surfaces","region_required"}]
        if multi:
            data["visual_support_ids"]=multi
            prompt+="\nvisual_support_ids 是可承载多个区域的整体目标。放到其中任一区域的任务必须使用 visual_placement。"
    schema = plan_schema(arms)
    # A constrained echo anchors short follow-ups on the user's turn rather
    # than on the last proposal. Do not double the output for long programs.
    anchor = bool(memory) and len(instruction.encode("utf-8")) <= 512
    if anchor:
        schema = obj(
            dict(user_turn={"const": instruction}, decision=schema),
            "user_turn",
            "decision",
        )
        prompt = (
            "先原样抄录本轮用户指令到 user_turn，按该指令的目的填写 decision。"
            "取消或撤销整个任务时 decision.status 为 cancel，skills 为空。\n" + prompt
        )
    raw = ask(model, folder, "task_skills", prompt, data, [numbered], schema)
    plan = raw["decision"] if anchor else raw
    if VISUAL.get() is not None:
        groups={}
        for step in plan["skills"]:
            if step.get("relation")=="visual_placement":
                step["group_id"]=groups.setdefault(step["group_id"],f"position-{len(groups)+1}")
    return plan


def preview(
    model,
    folder,
    provider,
    instruction,
    *,
    memory=None,
    arms=1,
    mode="real",
    observation=None,
    confirmed_hands=None,
    plan_override=None,
):
    """Only manifest.json makes a bundle complete. Never publish dispatchable commands."""
    from .placement import VisualPlacementPlanner

    if arms not in (1, 2):
        raise ValueError("unsupported_arm_count")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    start = len(model.calls)
    try:
        (folder / "original.rgb").write_bytes(provider.rgb)
        provider.image.save(folder / "rgb.png")
        from concurrent.futures import ThreadPoolExecutor

        from .light import record

        light = getattr(model, "light", None)
        camera = None
        engine = getattr(VISUAL.get(), "engine", None)
        if engine and mode in ("sim_vision", "real"):
            from ..semantic_planning.camera import CameraProbe
            camera = CameraProbe(engine, provider.meta)
        if mode != "sim_truth" and (
            observation is not None or plan_override is not None
        ):
            raise ValueError("vision_requires_frame_detection")
        if plan_override and not observation:
            raise ValueError("override_requires_projection")
        eligible = (
            (light or camera)
            and mode in ("sim_vision", "real")
            and not memory
            and confirmed_hands is not None
            and confirmed_hands.get("observation_id") == provider.meta["observation_id"]
            and confirmed_hands.get("hands")
            == {f"arm{i + 1}": None for i in range(arms)}
        )
        task = "standard"
        if eligible and getattr(getattr(light,"cfg",None),"light_route","jev")=="joint":
            task = None
            obs = provider.evidence(model, folder, instruction, memory)
        elif eligible:
            from contextvars import copy_context
            with ThreadPoolExecutor(max_workers=1) as pool:
                probe = (pool.submit(copy_context().run, camera.probe, instruction) if camera else
                         pool.submit(copy_context().run, light.probe, instruction, True))
                try:
                    obs = provider.evidence(model, folder, instruction, memory)
                finally:
                    if camera:
                        task = probe.result()
                    else:
                        task, event = probe.result()
                        record(model, event)
        else:
            obs = observation or provider.evidence(model, folder, instruction, memory)
        if obs.get("observation_id") != provider.meta["observation_id"]:
            raise ValueError("stale_observation")
        hands = {}
        if confirmed_hands is not None:
            # Only trusted feedback already aligned with this exact frame.
            if confirmed_hands.get("observation_id") != obs["observation_id"]:
                raise ValueError("stale_hand_evidence")
            hands = confirmed_hands["hands"]
        write(folder / "objects.json", obs)
        numbered = mark(provider.image, obs["objects"])
        numbered.save(folder / "numbered.png")
        from .layout import compile_layout, direct_layout, layout_candidate

        planner_type=VisualPlacementPlanner
        if VISUAL.get() is not None:
            from ..semantic_planning.points import PointPlanner
            planner_type=PointPlanner
        planner=planner_type(model,folder,provider,obs,numbered)
        fast = None
        if (
            task != "standard"
            and (camera or obs["objects"])
            and not layout_candidate(instruction, mode)
        ):
            if camera:
                fast = camera.fill(instruction, task, obs, arms)
                if camera.unlocated:
                    _debug_file(folder/"semantic.json", camera.trace)
                    return camera.review(mode,planner)
            else:
                fast, event = light.fill(instruction, task, obs["objects"], arms)
                record(model, event)
        if camera:
            if not eligible:
                camera.trace["reason"] = "pending_goal" if memory else "hand_state_unconfirmed"
            _debug_file(folder/"semantic.json", camera.trace)
        layout = (
            direct_layout(planner, instruction, memory, arms, hands)
            if not plan_override and layout_candidate(instruction, mode)
            else None
        )
        if layout is not None:
            plan, rows, groups, predicted = compile_layout(planner, layout, arms, hands)
        else:
            plan = (
                plan_override
                or fast
                or _task_plan(
                    model, folder, numbered, obs, instruction, memory, arms, hands
                )
            )
            rows, groups, predicted = compile_preview(plan, obs["objects"], arms, hands)
            if groups:
                planner.plan(groups, instruction)
        result = dict(
            runtime_mode=mode,
            catalog=Catalog.version,
            **provider.meta,
            executed=False,
            dispatchable=False,
            status=plan["status"],
            visual_placement=bool(groups),
            light_task=bool(fast),
            predicted=predicted,
            task_skills=plan["skills"],
            question=plan.get("question"),
        )
        # A revision summary never publishes a frame identifier as a stable object identity.
        index = {o["id"]: o for o in obs["objects"]}
        result["semantic_steps"] = [
            {
                **{
                    k: op[k]
                    for k in (
                        "skill",
                        "step",
                        "arm",
                        "description",
                        "relation",
                        "distance_m",
                        "layer",
                        "angle_deg",
                        "base_relation",
                    )
                    if k in op
                },
                **{
                    key: {field: index[op[key]][field] for field in ("label", "kind")}
                    for key in ("item", "target")
                    if key in op
                },
            }
            for op in plan["skills"]
        ]
        write(folder / "commands.preview.json", {**result, "commands": rows})
        write(folder / "manifest.tmp", result)
        (folder / "manifest.tmp").replace(folder / "manifest.json")
        return result
    except Exception as exc:
        _debug_file(folder / "diagnostic.json",
                    dict(error=type(exc).__name__, executed=False, dispatchable=False))
        raise
    finally:
        _debug_file(folder / "calls.json", model.calls[start:])


def _debug_file(path, value):
    try:
        write(path, value)
    except (OSError, ValueError, TypeError) as exc:
        from ..reliability import current
        if current():
            current().events.append(dict(component="vision_log", action="warning",
                                         reason=type(exc).__name__))
