"""Bridge a frame-local task to the existing authorized V3.1 turn and V4 compiler."""

from copy import deepcopy
from math import isclose

from ..asset_name_normalization import canonical_name
from ..contracts.measured_length import ALIASES, LENGTH, MeasuredLength, number
from ..contracts.turn import BrainTurn
from ..scene.component_access import SceneIndex
from ..semantic_context import VISUAL
from .catalog import TaskSkillCatalog
from .truth import SimulationTruthProvider


def object_table(scene):
    index = SceneIndex(scene)
    ids = [
        o.object_id_in_scene
        for o in scene.objects
        if index.metadata_type(o.object_id_in_scene) == "model"
    ]
    evidence = SimulationTruthProvider(scene).evidence("B")
    table = []
    for i, row in enumerate(evidence["objects"].values(), 1):
        table.append(
            dict(id=i, **{k: v for k, v in row.items() if v is not None and v != []})
        )
    return table, dict(enumerate(ids, 1)), evidence["arms"]


def measurement(text, op, field):
    matches = list(LENGTH.finditer(text))
    if not matches and "distance_m" not in op:
        return None
    if len(matches) != 1 or "distance_m" not in op:
        raise ValueError("distance_requires_planning")
    m = matches[0]
    value = MeasuredLength(
        operation_id="op-1",
        field=field,
        clause=text,
        phrase=m[0],
        value=number(m["number"].lower()),
        unit=ALIASES[m["unit"].lower()],
    )
    if not isclose(value.metres, op["distance_m"]):
        raise ValueError("distance_mismatch")
    return value


def _point_turn(text, plan, objects, ids, arms):
    step=plan["skills"][0]
    bound, entities = deepcopy(plan), []
    for field, role in (("item", "a"), ("target", "b")):
        i = step[field]
        obj = objects[i - 1]
        if obj["id"] != i:
            raise ValueError("bad_view_index")
        bound["skills"][0][field] = ids[i]
        entities.append(
            {
                "entity_id": role,
                "semantic_name": canonical_name(obj["name"]),
                "category": "object",
                "view_index": i - 1,
            }
        )
    op = {
        "operation_id": "op-1",
        "task_type": "pick_and_place",
        "source": "a",
        "destination": "b",
        "placement_target": {"kind": "free_space", "reference": "b"},
        "visual_target": {"group_id": step["group_id"], "description": text},
    }
    if arms == 2:
        op["arm"] = {"arm1": "left", "arm2": "right"}[step["arm"]]
    return BrainTurn(
        protocol_version="task_understanding.v3.1",
        status="accepted",
        turn_kind="robot_task",
        instruction=text,
        task_intent={"instruction": text, "entities": entities, "operations": [op]},
    ), bound


def as_turn(text, plan, objects, ids, arms):
    step = plan["skills"][0]
    if VISUAL.get() is not None and step.get("relation")=="visual_placement":
        return _point_turn(text,plan,objects,ids,arms)
    task = TaskSkillCatalog.by_name[step["skill"]]
    entities = []
    bound = deepcopy(plan)
    for key, role in zip(task.roles, ("a", "b")):
        local = step[key]
        obj = objects[local - 1]
        if obj["id"] != local:
            raise ValueError("bad_view_index")
        name = canonical_name(obj["name"])
        entities.append(
            dict(
                entity_id=role,
                semantic_name=name,
                category="object",
                view_index=local - 1,
            )
        )
        bound["skills"][0][key] = ids[local]
    op = dict(operation_id="op-1", task_type=task.operation)
    if arms == 2:
        op.update(arm={"arm1": "left", "arm2": "right"}[step["arm"]])
    if task.name == "PickAndPlace":
        relation = step.get("base_relation", step["relation"])
        kind = {"inside": "container_interior", "on": "support_surface"}.get(
            relation, "relative_object"
        )
        site = dict(reference="b", kind=kind, relation=relation)
        offset = measurement(text, step, "placement_offset")
        if offset:
            site.update(offset=dict(measurement=offset))
        op.update(source="a", destination="b", placement_target=site)
    else:
        op.update(
            target="a",
            mechanism_layer=step.get("layer"),
            measurement=measurement(text, step, "distance_m"),
        )
    turn = BrainTurn(
        protocol_version="task_understanding.v3.1",
        status="accepted",
        turn_kind="robot_task",
        instruction=text,
        task_intent=dict(instruction=text, entities=entities, operations=[op]),
    )
    return turn, bound


def verify_compiled(preview, plan):
    step = plan["skills"][0]
    if not preview or preview["arm"] != step["arm"]:
        raise ValueError("arm_or_command_unresolved")
    params = preview["parameters"]
    if params.get("PickUp", params).get("target") != step["item"]:
        raise ValueError("light_item_changed")
    if "target" in step and params["PlaceOn"]["target"] != step["target"]:
        raise ValueError("light_destination_changed")
    if "target" in step:
        side = step["relation"]
        if params["PlaceOn"].get("relation") != (
            None if side in {"on", "inside"} else side
        ):
            raise ValueError("light_relation_changed")
    if "angle_deg" in step and not isclose(
        abs(params.get("angle_deg", 0)), step["angle_deg"]
    ):
        raise ValueError("angle_not_represented")


def verify_mentions(pipeline, scene, text, bound):
    """Never grant an arbitrary in-scene ID. Reuse the catalog's registered senses."""
    from ..asset_name_normalization import asset_name_for_object
    from ..semantics.noun_index import named_assets

    names = named_assets(text, getattr(pipeline, "asset_catalog", None))
    options = [{canonical_name(s) for s in senses} for senses in names.values()]
    index = SceneIndex(scene)
    op = bound["skills"][0]
    selected = {
        asset_name_for_object(index.object(op[role]), index, pipeline.assets)
        for role in TaskSkillCatalog.by_name[op["skill"]].roles
    }
    if (
        not options
        or any(not (selected & group) for group in options)
        or not selected.issubset(set().union(*options))
    ):
        raise ValueError("light_operand_unverified")
