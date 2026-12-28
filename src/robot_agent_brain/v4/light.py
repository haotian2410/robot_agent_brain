"""V4.2 opt-in, frame-local single-task proposals. This module cannot dispatch."""

import json
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from jsonschema import Draft202012Validator, ValidationError

from ..models.fusion_router import _unique_fields
from ..models.route_readout import RouteReadout, features
from ..semantic_context import VISUAL
from .catalog import TaskSkillCatalog
from .task_head import TASK_LABELS, classify, embedding_request, template_sha
from .vision import NUMBER, TEXT, compile_preview, obj

FALLBACK = obj({"status": {"const": "fallback"}}, "status")
RULE = """只填一项独立机器人任务。s=搬运源或操作对象编号，d=目的地编号。仅按本轮指令和对象表，不猜测，不颠倒源与目标。单臂用arm1，双臂左arm1右arm2。距离用米，角度用度。
存在指代上下文、多物体、未指定的同类歧义、条件不符、额外动作、非操作要求、否定或无法完整表达时只返回{"status":"fallback"}。"""
TRANSFER = """r=放置关系，m=relation表示普通容器、表面、左右前后。需要特定区域、层板、格位或空位时m=visual，desc保留用户限制，指定层数用layer。多层未指定时自主选可用层。"""


def parameter_schema(task, arms):
    if arms not in (1, 2) or task not in TASK_LABELS[:-1] + (None,):
        raise ValueError("light_task_unsupported")
    variants = []
    for name in [task] if task else TASK_LABELS[:-1]:
        props = {} if task else {"task": {"const": name}}
        props.update(s=NUMBER)
        if name == "PickAndPlace":
            props.update(
                d=NUMBER,
                r={"enum": ["inside", "on", "left", "right", "front", "behind"]},
                m={"enum": ["relation", "visual"]},
            )
        if arms == 2:
            props.update(arm={"enum": ["arm1", "arm2"]})
        required = list(props)
        if arms == 1:
            props.update(arm={"const": "arm1"})
        if name != "PickUp":
            props.update(
                layer=NUMBER,
                distance_m={"type": "number", "exclusiveMinimum": 0, "maximum": 2},
            )
            if name == "PickAndPlace":
                props.update(desc=TEXT)
            else:
                props.update(
                    angle_deg={"type": "number", "exclusiveMinimum": 0, "maximum": 360}
                )
        if name == "PickAndPlace":
            # Separate grammars: a visual proposal must retain its description.
            ordinary = {k: v for k, v in props.items() if k not in ("desc", "layer")}
            variants.append(obj({**ordinary, "m": {"const": "relation"}}, *required))
            if VISUAL.get() is not None:
                point = {k:v for k,v in props.items() if k not in {"layer","r","distance_m"}}
                variants.append(obj({**point,"m":{"const":"visual"}},
                                    *(k for k in required if k!="r"), "desc"))
                continue
            variants.append(
                obj(
                    {
                        **{k: v for k, v in props.items() if k != "distance_m"},
                        "m": {"const": "visual"},
                    },
                    *required,
                    "desc",
                )
            )
        else:
            variants.append(obj(props, *required))
    return {"anyOf": [*variants, FALLBACK]}


def field_names(skill):
    return dict(
        s="target_id" if skill in ("Open", "Close") else "source_id",
        d="destination_id",
        r="relation",
        m="placement_mode",
        desc="placement_description",
    )


def explicit_schema(schema, task):
    variants = []
    for variant in schema["anyOf"][:-1]:
        props = variant["properties"]
        skill = task or props["task"]["const"]
        keys = field_names(skill)
        fields = {"status": {"const": "ready"}, "task": {"const": skill}}
        fields.update({keys.get(k, k): v for k, v in props.items() if k != "task"})
        required = [keys.get(k, k) for k in variant["required"] if k != "task"]
        variants.append(obj(fields, "status", "task", *required))
    return {"anyOf": [*variants, FALLBACK]}


def unpack(values, task, schema, version):
    if version != "P2":
        return values
    Draft202012Validator(schema).validate(values)
    if values["status"] == "fallback":
        return values
    keys = {v: k for k, v in field_names(values["task"]).items()}
    return {
        keys.get(k, k): v
        for k, v in values.items()
        if k != "status" and not (k == "task" and task)
    }


def parameters(text, task, objects, arms, model, version="P0"):
    schema = parameter_schema(task, arms)
    prompt = (
        RULE
        + "\n"
        + "\n".join(
            n + " " + TaskSkillCatalog.by_name[n].rule
            for n in ([task] if task else TASK_LABELS[:-1])
        )
    )
    if task in (None, "PickAndPlace"):
        prompt += "\n" + (TRANSFER if VISUAL.get() is None else
            "普通抓放填 m=relation 和关系 r。特定层板、分格、区域、空位填 m=visual 和原句 desc，具体位置由视觉决定。")
    if task in ("Open", "Close"):
        prompt += (
            "\n只选可开合的机构。用户明确给出层号才填layer。无行程要求省略距离和角度。"
        )
    if task == "PickAndPlace":
        prompt += "\n默认 m=relation。仅在需要具体二维点时改用visual并提供desc。禁止将普通容器、方向改成visual。"
    prompt += "\n输出 JSON。根据输入表定位物体的实际id，只有不能确定时才使用fallback。"
    if task:
        demo = {
            "PickUp": {"s": 9},
            "PickAndPlace": {"s": 9, "d": 6, "r": "inside", "m": "relation"},
            "Open": {"s": 9},
            "Close": {"s": 9},
        }[task]
        if arms == 2:
            demo["arm"] = "arm1"
        prompt += "\n成功格式示意(编号必须替换为实际值) " + json.dumps(
            demo, separators=(",", ":")
        )
    if version in ("P1", "P2"):
        prompt = prompt.split("成功格式示意")[0].rstrip()
        prompt += "\n按对象属性和本帧 id 匹配。搬运源随手移动，目的地保持原位。关系表示移动后的源相对目标的位置。指定手臂严格按左右选，未指定可选任意可用手。机构 id 与层号相互独立，open 是从上到下的开合列表，用户指定层时必须单独输出 layer，从1开始。"
        if version == "P2":
            schema = explicit_schema(schema, task)
            prompt = prompt.replace(
                "s=搬运源或操作对象编号，d=目的地编号",
                "source_id=搬运源，destination_id=目的地，target_id=开合机构",
            )
            for old, new in (
                ("r=", "relation="),
                ("m=", "placement_mode="),
                ("desc", "placement_description"),
            ):
                prompt = prompt.replace(old, new)
            prompt += " 独立可完成时 status=ready。"
    elif version != "P0":
        raise ValueError("unknown_prompt_version")
    data = dict(task=task or "select", arms=arms, objects=objects, instruction=text)
    return dict(
        model=model,
        temperature=0,
        seed=42,
        max_tokens=192,
        stream=False,
        chat_template_kwargs={"enable_thinking": False},
        messages=[
            dict(role="system", content=prompt),
            dict(
                role="user",
                content=json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            ),
        ],
        response_format={
            "type": "json_schema",
            "json_schema": dict(name="single_task", strict=True, schema=schema),
        },
    )


def _visual_parameters(values, task, objects, arms, text):
    if (
        task not in (None, "PickAndPlace")
        or not Draft202012Validator(parameter_schema(task, arms)).is_valid(values)
        or not values["desc"].strip()
        or not text.strip()
    ):
        raise ValueError("invalid_visual_output")
    step = {
        "step": 1,
        "skill": "PickAndPlace",
        "item": values["s"],
        "target": values["d"],
        "arm": values.get("arm", "arm1"),
        "relation": "visual_placement",
        "group_id": "position-1",
        "description": text,
    }
    plan = {"status": "ready", "skills": [step]}
    if arms==2 and "arm" not in values:
        raise ValueError("arm_required")
    compile_preview(plan, objects, arms)
    return plan


def normalize(values, task, objects, arms, text):
    """One IR accepted by preview compilation and the simulation turn adapter."""
    if VISUAL.get() is not None and isinstance(values,dict) and values.get("m")=="visual":
        return _visual_parameters(values,task,objects,arms,text)
    if not Draft202012Validator(parameter_schema(task, arms)).is_valid(values):
        raise ValueError("invalid_light_output")
    if "status" in values:
        raise ValueError("model_abstained")
    task = task or values["task"]
    ids = {o["id"]: o for o in objects}
    s, d = values["s"], values.get("d")
    if (
        len(ids) != len(objects)
        or s not in ids
        or d == s
        or (d is not None and d not in ids)
    ):
        raise ValueError("invalid_light_binding")
    if arms == 2 and "arm" not in values:
        raise ValueError("arm_required")
    op = dict(step=1, skill=task, item=s, arm=values.get("arm", "arm1"))
    for field in ("distance_m", "angle_deg", "layer"):
        if field in values:
            op[field] = values[field]
    if d is not None:
        dest = ids[d]
        if (dest.get("open") and dest["open"] != [True]) or dest.get("open_state") in (
            "closed",
            "unknown",
        ):
            raise ValueError("access_requires_planning")
        op.update(target=d, relation=values["r"])
        if values["m"] == "visual":
            if not values.get("desc", "").strip() or "distance_m" in op:
                raise ValueError("visual_constraints_missing")
            op.update(
                relation="visual_placement",
                group_id="position-1",
                description=text + " / " + values["desc"],
                base_relation=values["r"],
            )
        elif (
            "desc" in values
            or "layer" in values
            or dest.get("support") in ("multiple_surfaces", "compartments")
        ):
            raise ValueError("visual_required")
    elif task in ("Open", "Close"):
        if "open" not in ids[s] and "open_state" not in ids[s]:
            raise ValueError("mechanism_not_observed")
        levels = ids[s].get("open")
        if levels is not None and (
            not levels
            or len(levels) > 1
            and "layer" not in op
            or op.get("layer", 1) > len(levels)
        ):
            raise ValueError("mechanism_layer_unresolved")
        if levels and levels[op.get("layer", 1) - 1] is (task == "Open"):
            raise ValueError("already_satisfied")
        if "distance_m" in op and "angle_deg" in op:
            raise ValueError("mechanism_unit_conflict")
    plan = dict(status="ready", skills=[op])
    rows, _, _ = compile_preview(plan, objects, arms)
    if len(rows) != 1:
        raise ValueError("single_task_not_applicable")
    return plan


class LightPlanner:
    def __init__(self, cfg, router):
        self.cfg, self.router = cfg, router
        url = urlsplit(cfg.light_url)
        if (
            url.scheme != "http"
            or url.hostname not in ("127.0.0.1", "localhost", "::1")
            or url.username
        ):
            raise ValueError("light_endpoint_must_be_local")
        self.heads = {}
        for visual, path in enumerate((cfg.light_weights, cfg.light_visual_weights)):
            if path:
                self.heads[visual] = RouteReadout(
                    path,
                    router.name,
                    labels=TASK_LABELS,
                    template_sha=template_sha(visual),
                )

    @staticmethod
    def _run(stage, endpoint, body, decode):
        from ..reliability import current
        attempt = current()
        start = perf_counter()
        log = dict(
            stage=stage, request_id=uuid4().hex, model=body["model"], status="failed"
        )
        raw = None
        value = None
        try:
            timeout = 20
            if attempt:
                timeout = min(timeout, attempt.settings.router_timeout if stage == "task_router"
                              else attempt.settings.model_timeout)
                attempt.advance("routing" if stage == "task_router" else "model", timeout=timeout + 1)
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                res = client.post(endpoint, json=body).raise_for_status().json()
            if not isinstance(res, dict) or not isinstance(res.get("usage", {}), dict):
                raise ValueError("invalid_light_response")
            usage = res.get("usage", {})
            log.update(
                {
                    k: usage.get(k, 0)
                    for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                }
            )
            log["timings"] = res.get("timings", {})
            if stage == "task_parameters":
                if res.get("model") != body["model"]:
                    raise ValueError("light_model_mismatch")
                choice = res["choices"][0]
                raw = choice["message"]["content"]
                if choice["finish_reason"] != "stop" or res.get("truncated"):
                    raise ValueError("incomplete_parameters")
                value = decode(json.loads(raw, object_pairs_hook=_unique_fields), log)
            else:
                value = decode(res, log)
                raw = json.dumps({k: v for k, v in log.items() if k != "request_id"})
            log["status"] = "succeeded"
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            ValidationError,
        ) as exc:
            if str(exc) == "model_abstained":
                log.update(status="succeeded", reason="model_abstained")
            else:
                log.update(error=type(exc).__name__, reason=str(exc)[:220])
                if attempt:
                    if stage == "task_router" and isinstance(exc, httpx.HTTPError):
                        attempt.route_down = True
                    attempt.events.append(dict(component=stage, action="standard", reason=type(exc).__name__))
        finally:
            if attempt:
                attempt.advance("planning")
        log["elapsed_seconds"] = perf_counter() - start
        return value, (log, body, raw)

    def probe(self, text, visual):
        router = self.router
        if (
            visual not in self.heads
            or "<|" in text
            or not visual
            and router.readout is None
        ):
            return "standard", None

        def decode(res, log):
            matrix = features(res, router.name, 1)
            info = classify(
                matrix,
                self.heads[visual],
                self.cfg.light_margin,
                None if visual else router.readout,
                self.cfg.direct_router_domain_margin,
            )[0]
            log.update(info)
            if info["task"] != "standard" and not visual:
                from ..contracts.decomposition import SubtaskKind
                from ..models.fusion_router import protect_actions
                from ..semantics.action_language import robot_arrangement
                from ..semantics.task_domain_policy import explicit_dual_arm

                protect_actions([text], [SubtaskKind.ROBOT_TASK])
                if explicit_dual_arm(text) or robot_arrangement(text):
                    return "standard"
            return info["task"]

        value, event = self._run(
            "task_router",
            router.url + "/embeddings",
            embedding_request(router.name, [text], visual),
            decode,
        )
        return value or "standard", event

    def fill(self, text, task, objects, arms):
        version = getattr(self.cfg, "light_prompt", "P0")
        body = parameters(text, task, objects, arms, self.cfg.light_model, version)
        schema = body["response_format"]["json_schema"]["schema"]
        return self._run(
            "task_parameters",
            self.cfg.light_url.rstrip("/") + "/chat/completions",
            body,
            lambda values, log: normalize(
                unpack(values, task, schema, version), task, objects, arms, text
            ),
        )


def record(provider, event):
    if event:
        log, body, raw = event
        provider.calls.append(log)
        provider._record_evidence(log, body, raw)
