import json
import hashlib
import re
from pathlib import Path
from importlib.resources import files
from ..contracts.asset_catalog import AssetCatalogSnapshot


def _load_prompt(filename: str) -> str:
    content = files("robot_agent_brain.models.prompt_templates").joinpath(filename).read_text(encoding="utf-8")
    if not content.strip():
        raise RuntimeError(f"prompt template is empty: {filename}")
    return content


def _join(values) -> str:
    return "、".join(str(value) for value in values)


def _literal_values(annotation):
    """Collect nested ``Literal`` members so value lists never drift from a contract."""
    from typing import Literal, get_args, get_origin
    if get_origin(annotation) is Literal:
        return list(get_args(annotation))
    return [value for item in get_args(annotation) for value in _literal_values(item)]


def build_spatial_reference_tables() -> str:
    """Render the spatial vocabulary straight from the live contracts.

    Spatial wording is shared by every route, so the accepted values must not
    be copied by hand into one route's section: a hand-maintained list is how
    the robot route lost region and extremum vocabulary in the first place.
    """
    from ..contracts.spatial import (BINARY_SPATIAL_RELATIONS, EXTREME_SPATIAL_RELATIONS,
                                     HALF_SPATIAL_RELATIONS, PLACEMENT_HINTS,
                                     PLACEMENT_TARGET_KINDS, RelationScope, SpatialRelationType,
                                     TABLETOP_REGIONS)
    from ..contracts.turn import SceneQueryIntent
    from ..semantics import spatial_phrases
    from ..semantics.domain_policy_registry import DomainPolicyRegistry
    from ..semantics.robot_interactions import RobotInteractionLexicon

    registry = DomainPolicyRegistry()
    aliases_by_region: dict[str, list[str]] = {}
    for phrases, region in spatial_phrases.TABLETOP_REGION_PHRASES:
        aliases_by_region.setdefault(region, []).extend(phrases)
    ordered = list(SpatialRelationType)
    halves = _join(item.value for item in ordered if item in HALF_SPATIAL_RELATIONS)
    extremes = _join(item.value for item in ordered if item in EXTREME_SPATIAL_RELATIONS)
    binary = _join(item.value for item in ordered if item in BINARY_SPATIAL_RELATIONS)
    query_predicates = _join(_literal_values(SceneQueryIntent.model_fields["predicate"].annotation))
    lines = ["\n## 附录：空间语义取值表（由 Python 契约生成，请勿手改）",
             "",
             "`relations` 数组的条目形状对 `scene_edit`、`robot_task`、`scene_query` 完全相同：",
             "```text",
             '{"scope":"selection","subject":"<entity_id>","relation":"<关系取值>","reference":null}',
             "```",
             f"- `scope`：{_join(item.value for item in RelationScope)}；缺省 `selection`。"
             "`goal` 只是提示，`state` 本期没有消费者，不要输出。",
             "- `subject` 必须是本轮已声明的 `entity_id`；`reference` 是另一个实体或已注册环境引用，"
             "不得等于 `subject`。",
             f"- 半区关系（筛选候选；`reference` 可选，为 null 时按世界原点切分，写支撑面时按该面中心切分）：{halves}。",
             f"- 极值关系（筛选候选；解析器不使用 `reference`，必须为 null）：{extremes}。",
             f"- 二元关系（必须带 `reference`）：{binary}。",
             f"- `scene_query.predicate` 取值：{query_predicates}。",
             "  `predicate` 只与 `query_type=relation` 同时出现，其它查询类型必须为 null，"
             "空间约束写进 `scene_query.relations`。",
             f"- `scene_edit.operations[].relation` 取值：{_join(sorted(registry.supported_scene_relations()))}；"
             "与 `reference` 同时出现或同时为 null。",
             "- 桌面区域对 `scene_edit.operations[].placement_region` 和 "
             "`robot_task.operations[].placement_target.region` 使用同一组取值："]
    for region in TABLETOP_REGIONS:
        lines.append(f"  - `{region}`：{_join(aliases_by_region.get(region, []))}")
    lines += [f"- `scene_edit.operations[].placement_hint` 取值：{_join(PLACEMENT_HINTS)}；"
              "“中间/正中央/中心位置”用 `placement_hint=center`，机器人落点本期没有中心字段。",
              f"- `placement_target.kind` 取值：{_join(PLACEMENT_TARGET_KINDS)}；"
              "`relative_object` 必须同时给 `reference` 和 `relation`，`free_space` 的 `relation` 必须为 null。",
              f"- 机器人能力名称：{_join(sorted(registry.supported_robot_actions()))}。",
              "",
              RobotInteractionLexicon.prompt_rules()]
    return "\n".join(lines) + "\n"


def cooperative_understanding_rules(compact):
    from .understanding_wire import FIELDS
    # Show operation fragments in the actual wire dialect. Actor names in
    # examples are semantic variables and do not prescribe a scene instance.
    examples = [
        ("A臂帮B臂把X转到公共区Z，让B臂抓起", "pick_transmit",
         {"source": "X", "reference": "Z"}, "B"),
        ("A臂把手里的X放在Z，由B臂接着送到Y", "put_transmit",
         {"source": "X", "reference": "Z", "destination": "Y"}, "A"),
        ("A臂直接把持有的X递给B臂", "hold_transmit", {"source": "X"}, "A"),
        ("A臂持杯Y，B臂持瓶X向杯里倒水并归位", "pour_water",
         {"source": "X", "destination": "Y"}, "B"),
    ]
    lines = ["双臂协作句的每个完整目标只输出一个操作。即使句中写了公共区、协助臂和最终抓放，"
             "它们仍是同一目标的角色。只有独立的新目标才另列一项。"
             "A、B、X、Y、Z仅表示原句中的角色，请换成原句指定的臂和当前场景实体。"
             "物体有唯一名称时，中文名可作为别名，臂的职责或持物状态不要写进物体标签。"]
    for description, kind, roles, arm in examples:
        row = {"operation": kind, "depends_on": [], **roles, "arm": arm}
        if compact:
            row = {FIELDS[key]: value for key, value in row.items()}
        lines.append(description + " → " + json.dumps(row, ensure_ascii=False))
    example = {"operation": "put_transmit", "depends_on": [], "source": "apple", "destination": "basket",
               "reference": "tray", "arm": "right"}
    if compact:
        example = {FIELDS[key]: value for key, value in example.items()}
    lines.append("例如“右臂把手里的苹果放到中转托盘，再由左臂送到篮子”是一次协作放置。"
                 "中转托盘是中间位置，篮子才是最终目的地。后一只手的抓放已经包含在配方里。整句操作数组为 "
                 + json.dumps([example], ensure_ascii=False))
    lines.append("倒水任务中的“最后各自放回原位”由 Control 提供两个起始放置点。"
                 "U 只绑定原句提到的容器。用户没有点名具体放回物体时，省略两个放回位置字段。"
                 "任何显式引用的位置都必须在本轮实体数组中声明。")
    return "\n" + "\n".join(lines)


def _atomic_parameter_surface(model) -> str:
    parts = []
    for name, field in model.model_fields.items():
        if field.is_required():
            parts.append(name)
        elif field.default is not None:
            parts.append(f"{name}={field.default!r}")
        else:
            parts.append(f"{name}?")
    return ", ".join(parts)


def build_atomic_skill_reference_tables() -> str:
    """Machine-checked parameter surface; the validator below rejects anything else.

    The control specification above explains what each skill does.  This appendix is
    generated from the same contract the Brain validates with, so a control-side
    parameter change cannot leave the prompt silently agreeing with an old dialect.
    """
    from ..contracts.commands_atomic import AtomicSkillName, PARAMETER_TYPES
    lines = ["", "## 附录：Brain 校验器实际接受的参数表（与上面的规范同源）",
             ""]
    for skill in AtomicSkillName:
        lines.append(f"- `{skill.value}`：{_atomic_parameter_surface(PARAMETER_TYPES[skill])}。")
    lines += ["",
              "- `move_to.target` 可以是整数场景 ID，也可以是命名目标 `home` 或 `end_effector`；其余技能的 `target` 只能是整数场景 ID。",
              "- `lift_up`、`pull`、`push` 没有 `target`。",
              "- `approach.search` 和 `retreat.search` 默认 0.03～0.08 m、步长 0.01 m；省略即取默认。",
              "- `pick.hold_force` 默认 10.0 N；`lift_up.distance` 默认 0.02 m，必须大于 0。",
              "- `put.relation` 只能是 `at`、`front`、`behind`、`left`、`right`、`above`、`below`，省略等价于 `at`；"
              "`front`/`behind`/`left`/`right` 是目的地水平外侧、需要可见支撑面，`above`/`below` 是沿世界 Z 轴的空间释放点、可悬空。"
              "偏移的距离由 Brain 按任务统一回填，任务没有要求相对落点时不要写 `relation` 或 `distance_m`。",
              "- `pull`/`push` 的 `distance` 必填且大于 0；不要输出已废弃的 `frame` 或 `arc_center_offset` 字段；"
              "`direction` 省略时由控制端依据开始运动时的标定推拉坐标系决定，写出时须为非零三维向量。",
              "- `move_to.distance_m` 必须与 `relation` 同时出现；`end_effector` 目标只能用 `linear`。",
              ""]
    return "\n".join(lines)


# There is one runtime source of truth for first-stage understanding.  The
# historical v2 file and route/lexicon fragments remain in the package as
# migration/reference material, but are deliberately not concatenated here:
# fragment order previously made duplicate rules compete and caused Qwen to
# emit a legacy scene_edit envelope.
from ..contracts.measured_length import unit_table

TASK_UNDERSTANDING_PROMPT = (_load_prompt("task_understanding_clean_v3.txt")
                             + "\n" + unit_table() + "\n" + build_spatial_reference_tables())
LAYOUT_CENTERS_PROMPT = _load_prompt("layout_centers_v2.txt")
LAYOUT_PLANNING_PROMPT = _load_prompt("layout_planning_v1.txt")
ARM_ASSIGNMENT_PROMPT = _load_prompt("arm_assignment_v1.txt")
ATOMIC_MULTI_ARM_RULES_PROMPT = _load_prompt("atomic_multi_arm_rules_v1.txt")
VISION_GROUNDING_PROMPT = _load_prompt("vision_grounding_v1.txt")
SKILL_PLANNING_PROMPT = _load_prompt("skill_planning_v2.txt")
def build_atomic_draft_output_rules(*, fusion=False) -> str:
    """Separate the model's draft envelope from the Control file envelope."""
    instructions = """

## Brain 规划阶段专用输出格式
上面的 Control 文档定义技能语义，不要求本次模型生成完整控制请求文件。
本次只返回 AtomicCommandDraft：一个 JSON 对象，顶层唯一字段是 commands，值为非空命令数组。
禁止顶层出现 schema_version、request_id、scene_id、scene_version、metadata、explanation 或其他字段。
文件级身份和版本字段由 Python 在校验后填写；不要从上下文复制这些字段到输出顶层。
本次单臂草稿只生成 command_id、skill_name、parameters。Python 在导出时填 arm=single 和空依赖数组。
草稿使用子任务技能表达各阶段，导出器将普通连续搬运编排为 PickAndPlace。按 Brain 当前 operation 顺序和已知持物规划，任务图由 Brain 维护。只使用附录列出的可执行技能。
mechanism_state 按关节名给出当前场景实测的 current 和行程 limits（同一关节单位一致）。缺少 current 表示未知。
按已绑定的操作与机构实际状态规划。已有开口可供放置时直接抓放；仅把可动机构作为放置目的地，不代表用户要求操作把手。
pick_and_place 中只 pick 已绑定的 source，只 put 到 destination。行程上限不是目标开度；不得因尚有剩余行程而补拉到上限。
独立的机构开合操作按 operations 顺序执行。需要先开机构再搬运时，先完成把手操作、释放并撤离，再抓取搬运物。
"""
    if not fusion:
        instructions += "抓放动作保留相应的 retreat。\n"
    instructions += """\
推拉成功后仍夹持同一把手，release 的 target 是该把手。
不要输出 Markdown、解释文字或完整请求文件。不要因为省略文件级字段而省略必要动作。
"""
    if fusion:
        return instructions + """
operation 表示最终任务。grasp 对应持物抬起的 PickUp。图里的 Pick 只是抓住的中间阶段。pick_and_place 对应完整搬运图，保留抓放各自的 retreat。若已持有源物，直接展开 PlaceOn。
空手接到 grasp、目标编号 17 时的完整草稿：
{"commands":[{"command_id":"1","skill_name":"approach","parameters":{"target":17}},{"command_id":"2","skill_name":"pick","parameters":{"target":17}},{"command_id":"3","skill_name":"lift_up","parameters":{}}]}
"""
    return instructions + """\
格式示例：{"commands":[{"command_id":"1","skill_name":"approach","parameters":{"target":17}}]}。
此例只说明格式，17不是默认目标，也不是完整任务计划；实际目标和完整动作序列必须来自本次任务。
"""


def _atomic_skill_interface(source_path):
    path = Path(source_path).expanduser().resolve() if source_path else None
    if path is None or not path.is_file():
        source = _load_prompt("skill_planning_atomic_v1.txt")
        sha = None
    else:
        raw = path.read_bytes()
        source = raw.decode("utf-8").replace("\r\n", "\n")
        if not source.strip():
            raise RuntimeError(f"control_skill_prompt_empty: {path}")
        sha = hashlib.sha256(raw).hexdigest()
    # Section 4 of the handoff illustrates task graphs. The active graphs
    # and their revision come from Brain, independently of Control releases.
    return source.partition("\n## 4. 常用任务级 Skill Graph")[0], sha


def build_atomic_skill_prompt(source_path: str | Path | None = None, *, fusion=False) -> tuple[str, str | None]:
    from ..contracts.task_recipes import load_task_graphs
    interface, sha = _atomic_skill_interface(source_path)
    # Control documents both arm modes. Keep shared skill definitions and
    # remove dual-arm example sections only from the single-arm projection.
    interface = re.sub(r"^### 双臂示例[^\n]*\n.*?(?=^#{1,3} |\Z)", "", interface, flags=re.M | re.S)
    catalog = load_task_graphs()
    recipes = [f"{name} = " + " → ".join(step.skill for step in graph.steps)
               for name, graph in catalog.graphs.items() if graph.mode == "single"]
    return (interface + "\nBrain 任务图 " + catalog.revision + "\n" + "\n".join(recipes)
            + build_atomic_skill_reference_tables() + build_atomic_draft_output_rules(fusion=fusion), sha)


def build_dual_atomic_skill_prompt(source_path: str | Path | None = None) -> tuple[str, str | None]:
    interface, sha = _atomic_skill_interface(source_path)
    return interface + "\n" + _load_prompt("atomic_multi_arm_rules_v1.txt"), sha


ATOMIC_SKILL_PLANNING_PROMPT, ATOMIC_SKILL_SOURCE_SHA256 = build_atomic_skill_prompt()
DUAL_SKILL_PLANNING_PROMPT, _ = build_dual_atomic_skill_prompt()
TASK_DECOMPOSITION_PROMPT = _load_prompt("task_decomposition_v1.txt")


def prompt_payload(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _snapshot_for_assets(assets, aliases=None, registered_profiles=None):
    """Obtain a public catalog snapshot; never inspect adapter private maps."""
    if isinstance(assets, AssetCatalogSnapshot):
        return assets
    if hasattr(assets, "catalog_snapshot"):
        # Generic/direct callers and live Brain requests both use aliases
        # attached to the exact adapter revision when no override is passed.
        # Production adapters reserve canonical names (for example a real
        # ``cup`` entry) before exposing aliases, so this is catalog data and
        # not a process-wide cup->mug replacement rule.
        return assets.catalog_snapshot(
            aliases=aliases if aliases is not None else getattr(assets, "catalog_aliases", {}),
            registered_profiles=registered_profiles or ())
    # Small legacy fakes may only expose a serialized configuration payload.
    # This fallback is intentionally read-only and is not used by production
    # adapters, which all implement catalog_snapshot().
    rows = []
    payload = assets.configuration_payload() if hasattr(assets, "configuration_payload") else {}
    for item in payload.get("assets", []):
        if not isinstance(item, dict):
            continue
        kind = item.get("asset_type", "model")
        identifier = item.get("library_asset_id")
        if identifier is None:
            continue
        rows.append({"asset_key": f"{kind}:{identifier}", "name": item.get("semantic_name", ""),
                     "display_name": item.get("semantic_name", ""), "aliases": (),
                     "tags": tuple(item.get("tags") or ()), "category": item.get("category"),
                     "asset_type": kind, "metadata_ref": item.get("metadata_ref"),
                     "selectable_for_add": kind == "model"})
    from ..contracts.asset_catalog import CatalogAsset
    models = [CatalogAsset.model_validate(x) for x in rows if x["asset_type"] == "model"]
    robots = [CatalogAsset.model_validate(x) for x in rows if x["asset_type"] == "robot"]
    return AssetCatalogSnapshot.from_items(models, robots)


def build_asset_catalog_prompt(assets, aliases=None, *, snapshot=None, registered_profiles=None, compact=False) -> tuple[str, str]:
    """Build deterministic path-free OLS vocabulary from one catalog revision."""
    snapshot = snapshot or _snapshot_for_assets(assets, aliases, registered_profiles)
    rows = []
    for item in sorted((*snapshot.models, *snapshot.robots), key=lambda item: item.asset_key):
        # Keep the complete OLS directory visible to the model while making
        # the safety boundary explicit.  ``category`` is an asset taxonomy,
        # not an instruction about whether the object can be added to a
        # tabletop scene; passive URDF mechanisms and robot platforms need a
        # distinct usage label so Qwen does not treat every catalog row as a
        # normal scene-edit candidate.
        if item.availability_reason == "passive_scene_model":
            usage = "scene_object_without_joint_control"
        elif item.availability_reason == "passive_mechanism_only":
            usage = "passive_mechanism_capability_boundary"
        elif item.asset_type == "robot" or item.availability_reason == "robot_platform_only":
            usage = "robot_platform_capability_boundary"
        elif (item.category or "").casefold() in {"surface", "support_surface", "table"}:
            usage = "support_surface"
        elif (item.category or "").casefold() in {"container", "receptacle"}:
            usage = "container"
        else:
            usage = "ordinary_scene_object"
        rows.append({"asset_key": item.asset_key, "semantic_name": item.name,
                     "display_name": item.display_name or item.name,
                     "display_name_chinese": item.display_name_chinese or "",
                     "aliases": list(item.aliases), "tags": list(item.tags),
                     "category": item.category or "object",
                     "scope": "robot" if item.asset_type == "robot" else "scene_model",
                     "selectable_for_add": item.selectable_for_add,
                     "availability_reason": item.availability_reason,
                     "usage": usage,
                     "can_place": item.can_place})
        rows[-1].update(scalable=item.scalable, scale_range=item.scale_range)
    lines = ["\n当前 OLS 资产目录（revision=%s）。新建/替换只能选择其中真实存在的 asset_key；不要输出目录外名称、数字实例ID或本地路径：" % snapshot.revision]
    lines.append("tags 是目录的语义标签，用于匹配用户描述。对象属性只填指令中明确指定的颜色、材质或款式。")
    if compact and rows:
        # One shared header avoids repeating the same field names on every
        # asset. JSON arrays preserve nulls, booleans and every OLS alias.
        columns = tuple(rows[0])
        lines.append("下列资产逐行按此列序读取：" + ",".join(columns))
        lines.extend(json.dumps([row[key] for key in columns], ensure_ascii=False, separators=(",", ":"))
                     for row in rows)
    else:
        for row in rows:
            aliases_text = ", ".join(row["aliases"]) or "-"
            tags = ", ".join(row["tags"]) or "-"
            reason = row["availability_reason"] or "available"
            chinese = row["display_name_chinese"]
            display = f'{row["display_name"]}/{chinese}' if chinese else row["display_name"]
            can_place = str(row["can_place"]).lower()
            lines.append(f"- {row['asset_key']} | semantic_name={row['semantic_name']} | display={display} | aliases={aliases_text} | category={row['category']} | tags={tags} | usage={row['usage']} | availability={reason} | add={str(row['selectable_for_add']).lower()} | can_place={can_place} | scope={row['scope']} | scalable={row['scalable']} | scale_range={row['scale_range']}")
    lines.append("registered_profiles=" + ",".join(sorted(snapshot.registered_profiles)))
    if snapshot.scenes:
        lines.append("当前 OLS 场景模板（仅用于场景上下文/预设选择，不可作为 scene_edit.add 的物体）：")
        for item in sorted(snapshot.scenes, key=lambda item: item.scene_key):
            lines.append(f"- {item.scene_key} | scene_name={item.name} | display={item.display_name or item.name} | availability={item.availability_reason or 'available'}")
    assembly_catalog = getattr(assets, "robot_assembly_catalog", None)
    if callable(assembly_catalog):
        lines.append("OLS 机器人/配件装配目录（只用于语义选择；是否能规划仍由 RobotProfile 决定）：")
        try:
            assembly_items = assembly_catalog(registered_profiles or ())
        except TypeError:
            assembly_items = assembly_catalog()
        for item in assembly_items:
            aliases_text = ", ".join(item.get("aliases") or ()) or "-"
            lines.append("- {asset_key} | semantic_name={semantic_name} | role={role} | aliases={aliases} | "
                         "connect_joints={connect_joints} | connect_links={connect_links} | child_link={child_link} | "
                         "profile_registered={profile_registered}".format(
                             asset_key=item.get("asset_key"), semantic_name=item.get("semantic_name"),
                             role=item.get("role"), aliases=aliases_text,
                             connect_joints=",".join(item.get("connect_joints") or ()) or "-",
                             connect_links=",".join(item.get("connect_links") or ()) or "-",
                             child_link=item.get("child_link") or "-",
                             profile_registered=str(bool(item.get("profile_registered"))).lower()))
    lines.append("目录中的 mug 与 cup 是两个不同资产；只有当当前目录实际列出 cup 时才选择 cup。不要自行做名称替换。")
    lines.append("场景编辑统一在主桌面工作域解释：右/东=+X，前/北=+Y，上=+Z；角落和中间不表示桌外地面。")
    return "\n".join(lines), snapshot.revision.removeprefix("sha256:")
