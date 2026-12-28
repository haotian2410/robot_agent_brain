from __future__ import annotations

import re
from .planning.scene_arm_tasks import dual_bindings
from collections.abc import Callable
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts.camera import CameraFrame
from .contracts.commands import CommandsFile
from .contracts.commands_atomic import AtomicCommandsFile
from .contracts.commands_dag_v4 import CommandsFileV4
from .contracts.robot_setup import RobotSetup
from .contracts.grounded_task import GroundedTask
from .contracts.scene import SceneConfig, ScenePatch, SceneId
from .contracts.skill_plan import SkillPlan
from .contracts.task_intent import TaskIntent
from .asset_name_normalization import canonical_name, asset_name_for_object
from .contracts.turn import BrainTurn, SceneQueryIntent, SessionControlIntent, TurnKind, TurnStatus, SceneEditPlan, SceneEditIntent
from .contracts.task_intent import TaskEntity
from .contracts.arrangement import LayoutPlan, LayoutResolution
from .scene.query import SceneQueryEngine, SceneQueryResult
from .scene.editor import SceneEditor
from .grounding.scene_grounder import SceneGrounder, GroundingAmbiguous
from .grounding.vision_fallback import VisionFallbackGrounder
from .models.vision_grounding import VisionEntity
from .models.task_understanding import TaskUnderstandingRequest, normalize_motion_language
from .planning.command_exporter import CommandExporter
from .planning.motion_scale import MotionScaleResolver
from .planning.recipe_planner import RecipePlanner
from .planning.skill_planner_router import SkillPlannerRouter
from .skills.registry import REGISTRY
from .planning.task_expander import TaskExpander
from .semantics.task_domain_policy import TaskDomainPolicy
from .errors import BrainError
from .scene.component_access import SceneIndex
from .adapters.ols_robot_assembly import normalize_robot_platform_name


_QUERY_MARKERS = (
    "有没有", "是否存在", "是否有", "有几个", "多少个", "多少只", "多少件",
    "哪些", "查询", "查一下", "查查", "数一数", "场景中有", "场景里有",
)
_EDIT_MARKERS = (
    "增加", "添加", "生成", "放置", "摆放", "移动", "挪", "删除", "改成",
    "换成", "渲染成", "画成", "旋转", "缩放", "放大", "缩小", "替换", "放进",
    "放到", "移到", "调整",
)


def _canonicalize_query_route(turn: BrainTurn, instruction: str) -> BrainTurn:
    """Prevent an accepted scene-edit payload from mutating a query.

    The model is still the source of the structured entities and relations,
    but the short, unambiguous Chinese query verbs are a protocol safety
    boundary.  This only rewrites an *accepted* scene-edit response when the
    user did not express an edit verb; mixed query/edit sentences remain on
    the model route and are allowed to clarify instead of guessing.
    """
    if turn.status != TurnStatus.ACCEPTED:
        return turn
    text = (instruction or "").casefold()
    is_query = any(marker in text for marker in _QUERY_MARKERS) or re.search(
        r"\b(?:how many|are there|is there|where (?:is|are)|what colou?r|which (?:one|object|apple)|do (?:we|you) have|does .+ exist)\b", text)
    is_edit = any(marker in text for marker in _EDIT_MARKERS) or re.search(
        r"\b(?:add|delete|remove|place|move|rotate|resize|paint|recolor|replace|pick|put)\b", text)
    if not is_query or is_edit:
        return turn
    if turn.turn_kind == TurnKind.SCENE_EDIT and turn.scene_edit is not None:
        entities = turn.scene_edit.entities
        relations = [relation for relation in turn.scene_edit.relations if relation.scope == "selection"]
    elif turn.turn_kind == TurnKind.ROBOT_TASK and turn.task_intent is not None:
        entities = turn.task_intent.entities
        relations = [relation for relation in turn.task_intent.spatial_relations if relation.scope == "selection"]
    elif turn.turn_kind == TurnKind.SCENE_LAYOUT:
        entities, relations = [], []
    else:
        return turn
    if len(entities) != 1 or not any(marker in text for marker in (
            "有几个", "多少个", "多少只", "多少件", "有没有", "是否存在", "是否有",
            "how many", "are there", "is there", "do we have", "do you have", "exist")):
        return BrainTurn(protocol_version=turn.protocol_version,
                         status=TurnStatus.CLARIFICATION_REQUIRED,
                         turn_kind=TurnKind.SCENE_QUERY,
                         instruction=instruction,
                         clarification_question="请明确要查询哪些物体或属性。")
    query_type = "count" if any(marker in text for marker in ("有几个", "多少个", "多少只", "多少件", "how many")) else "existence"
    # Preserve only query-compatible selection relations.  A layout relation
    # in a wrongly-routed edit is not evidence for a query and must not be
    # silently reinterpreted.
    try:
        query = SceneQueryIntent(query_type=query_type,
                                 entities=entities,
                                 relations=relations,
                                 target=entities[0].entity_id,
                                 evidence_source="scene")
    except Exception:
        return BrainTurn(protocol_version=turn.protocol_version,
                         status=TurnStatus.CLARIFICATION_REQUIRED,
                         turn_kind=TurnKind.SCENE_QUERY,
                         instruction=instruction,
                         clarification_question="请明确要查询的对象、数量或存在性。")
    return turn.model_copy(update={"turn_kind": TurnKind.SCENE_QUERY,
                                   "scene_edit": None,
                                   "scene_query": query,
                                   "task_intent": None,
                                   "session_control": None,
                                   "robot_setup_request": None})

def _action_route_hint(instruction):
    """Only resolve unambiguous product defaults; do not parse mixed tasks."""
    import re
    if any(marker in instruction for marker in _QUERY_MARKERS):
        return None
    if re.search(r"然后|接着|随后|并且|并把|再把|增加|新增|添加|生成|创建|查询|几个|是否", instruction):
        return None
    if re.search(r"\b(?:then|afterwards|add|create|how many|are there|is there|query)\b", instruction, re.I):
        return None
    if re.search(r"编辑场景|修改场景|直接修改|\b(?:edit the scene|directly edit)\b", instruction, re.I):
        return "scene_edit"
    if re.search(r"摆放|排列|布置|排成|围成一圈|交替", instruction) and not re.search(r"机械臂|机器人|抓|搬运|释放", instruction):
        return "scene_layout"
    if re.search(r"机械臂|机器人|[左右双]臂|放到|放进|放入|\b(?:left arm|right arm|both arms|robot|put|pick up)\b", instruction, re.I):
        return "robot_task"
    if re.search(r"移动|挪到|移到|\bmove\b", instruction,re.I):
        return "scene_edit"
    return None


def _check_action_route(turn, instruction, route_hint):
    if (getattr(turn, "protocol_version", None) == "task_understanding.v3.1"
            and route_hint and turn.status == "accepted"
            and turn.turn_kind in {"scene_edit", "scene_layout", "robot_task"} and turn.turn_kind != route_hint):
        action = ("机器人搬运" if route_hint == "robot_task" else
                  "场景布局" if route_hint == "scene_layout" else
                  "场景查询" if route_hint == "scene_query" else "场景编辑")
        return BrainTurn(status="clarification_required", turn_kind=route_hint,
                         instruction=instruction,
                         clarification_question=f"这条指令要求{action}，但模型解析成了另一种操作，本轮未执行。请明确操作方式。")
    return turn


class BrainResult(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    status: TurnStatus = TurnStatus.ACCEPTED
    turn_kind: TurnKind = TurnKind.ROBOT_TASK
    task_intent: TaskIntent | None = Field(default=None, alias="intent")
    grounded_task: GroundedTask | None = None
    skill_plan: SkillPlan | None = None
    commands: CommandsFile | AtomicCommandsFile | CommandsFileV4 | None = None
    scene_patch: ScenePatch | None = None
    edit_bindings: dict[str, list[SceneId]] = Field(default_factory=dict, exclude=True)
    expansion_origins: dict[str, dict[str,str]] = Field(default_factory=dict, exclude=True)
    scene_replacement: SceneConfig | None = None
    scene_source_snapshot: str | None = None
    scene_id_remap: dict[int, int] | None = None
    robot_setup_changed: RobotSetup | None = None
    platform_rebind: dict | None = None
    robot_setup_was_changed: bool = False
    scene_query_result: SceneQueryResult | None = None
    layout_plan: LayoutPlan | None = None
    layout_resolution: LayoutResolution | None = None
    session_action: SessionControlIntent | None = None
    focus_object_ids: list[SceneId] | None = None
    deleted_object_ids: list[SceneId] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    # Durable evidence for opt-in deterministic ambiguity resolution.  Kept as
    # plain JSON here so BrainResult remains independent of session storage.
    selection_decisions: list[dict] = Field(default_factory=list)
    planner_used: Literal["recipe", "qwen"] | None = None
    planner_trace: dict | None = Field(default=None, exclude=True)

    @property
    def intent(self):
        return self.task_intent

    @model_validator(mode="after")
    def turn_payload(self):
        robot_config_payload = self.robot_setup_changed if self.robot_setup_changed is not None else self.platform_rebind
        groups = {
            TurnKind.ROBOT_CONFIG: (robot_config_payload,),
            TurnKind.ROBOT_TASK: (self.task_intent, self.grounded_task, self.skill_plan, self.commands),
            TurnKind.SCENE_EDIT: (self.scene_patch,),
            TurnKind.SCENE_QUERY: (self.scene_query_result,),
            TurnKind.SCENE_LAYOUT: (self.layout_plan, self.layout_resolution),
            TurnKind.SESSION_CONTROL: (self.session_action,),
        }
        if isinstance(self.commands, (AtomicCommandsFile, CommandsFileV4)):
            # Atomic and per-arm sequence output bypass the legacy SkillPlan.
            groups[TurnKind.ROBOT_TASK] = (self.task_intent, self.grounded_task, self.commands)
        if self.turn_kind == TurnKind.ROBOT_TASK and self.robot_setup_changed is not None:
            groups[TurnKind.ROBOT_TASK] = (*groups[TurnKind.ROBOT_TASK], self.robot_setup_changed)
            groups[TurnKind.ROBOT_CONFIG] = ()
        if self.scene_replacement is not None:
            if self.scene_patch is not None:
                raise ValueError("brain_result_patch_and_replacement_exclusive")
            groups[TurnKind.SCENE_EDIT] = (self.scene_replacement,)
        if self.status != TurnStatus.ACCEPTED:
            if any(v is not None for values in groups.values() for v in values):
                raise ValueError("brain_result_rejected_payload")
            return self
        if self.turn_kind not in groups or any(v is None for v in groups[self.turn_kind]):
            raise ValueError("brain_result_payload_missing")
        if any(v is not None for kind, values in groups.items() if kind != self.turn_kind
               and not (self.turn_kind == TurnKind.SCENE_LAYOUT and kind == TurnKind.SCENE_EDIT)
               for v in values):
            raise ValueError("brain_result_payload_mismatch")
        return self

class BrainPipeline:
    def __init__(self, understanding, assets, scene_editor=None, vision_provider=None,
                 skill_planning_provider=None, planner_mode="recipe", robot="ur5e", aliases=None,
                 query_near_distance_m=.2, registered_profiles=None,
                 primary_table_metadata_ref=None, workspace_center_m=None,
                 placement_policy_version="grid-v2", motion_policy_version="motion-v1",
                 scene_reference_catalog=None, catalog_for_provider: bool = True, layout_fonts=None,
                 control_skill_contract=None, dual_skill_recipe=None, cooperation_facts_path=None,
                 context_mode: Literal["v2", "v3", "v3.1"] = "v2"):
        self.understanding = understanding
        self.context_mode = context_mode
        self.assets = assets
        # This is the configured command/export profile, not a guess from the
        # scene image.  A scene may declare another arm platform; before an
        # explicit RobotProfile is bound we must refuse to export commands
        # rather than silently serializing them as UR5e commands.
        self.robot = robot
        self.layout_fonts = dict(layout_fonts or {})
        # Trusted adapter-supplied capability snapshot, never a model field.
        self.control_skill_contract = control_skill_contract
        self.cooperation_facts_path = cooperation_facts_path
        from .contracts.task_recipes import load_task_graphs
        self.task_graphs = load_task_graphs()
        self.dual_skill_recipe = dual_skill_recipe
        self.query_near_distance_m = query_near_distance_m
        self.aliases = getattr(getattr(assets, "metadata", None), "aliases", {})
        if aliases is not None:
            self.aliases = aliases
        self.registered_profiles = tuple(sorted(set(registered_profiles or ())))
        self.catalog_for_provider = bool(catalog_for_provider)
        # The live provider must see the current adapter-owned catalog data,
        # including human-language aliases that are valid for this exact OLS
        # revision.  ``FinalModelsLibraryAdapter`` reserves canonical names,
        # so a future real ``cup`` asset cannot inherit the mug-only ``cup``
        # alias.  Keep ``self.aliases`` for deterministic grounding of
        # existing scene instances and old replay inputs only.
        # Only the live Qwen transport receives the request-scoped OLS
        # catalog automatically.  Injected HTTP transports are explicit
        # replay/test boundaries and retain the pre-v3 compatibility path;
        # tests that exercise the live contract pass a catalog on the request
        # (or construct the provider with ``live_catalog=True``).
        self.asset_catalog = (assets.catalog_snapshot(aliases=None,
                                                      registered_profiles=self.registered_profiles)
                              if hasattr(assets, "catalog_snapshot") else None)
        from .contracts.workspace import WorkspaceSemanticPolicy
        self.workspace_context = WorkspaceSemanticPolicy(
            primary_table_metadata_ref=primary_table_metadata_ref,
            workspace_center_m=workspace_center_m,
            placement_policy_version=placement_policy_version,
            motion_policy_version=motion_policy_version)
        self.category_aliases = getattr(getattr(assets, "metadata", None), "category_aliases", {})
        self.grounder = SceneGrounder(aliases=self.aliases, category_aliases=self.category_aliases, assets=assets,
                                      legacy_transfers=getattr(understanding, "fusion_router", None) is None,
                                      scene_reference_catalog=scene_reference_catalog,
                                      table_metadata_ref=primary_table_metadata_ref)
        self.motion = MotionScaleResolver(assets)
        self.planner = RecipePlanner()
        self.skill_planner = SkillPlannerRouter(assets=assets, mode=planner_mode, recipe_planner=self.planner,
                                               model_provider=skill_planning_provider, registry=REGISTRY)
        self.expander = TaskExpander(assets=self.assets, aliases=self.aliases)
        self.scene_editor = scene_editor or SceneEditor(assets, aliases=self.aliases, category_aliases=self.category_aliases)
        self.exporter = CommandExporter(robot=robot)
        self.vision_provider = vision_provider
        self.vision_fallback = VisionFallbackGrounder()
        self.domain_policy = TaskDomainPolicy()

    def _understanding_scene_context(self, scene, arrangement_index=None, *, dialogue=None):
        """Build the bounded, read-only scene context sent to Qwen.

        The first-stage model must receive more than an object count when a
        turn refers to an existing object (or to the primary tabletop).  Keep
        this summary semantic and path-free: geometry, mesh data and absolute
        metadata paths remain Python-only.  Object IDs are included solely as
        stable selectors in the input context; the prompt still forbids the
        model from inventing or emitting them in its semantic payload.
        """
        if scene is None:
            # A missing session scene is a bootstrap request.  The configured
            # tabletop policy supplies the primary support that the bootstrap
            # stage will materialize; an uploaded *empty* SceneConfig below is
            # deliberately different and has no implicit table.
            return {
                "basis": "bootstrap",
                "create_task_objects": True,
                "primary_table_available": True,
                "primary_table_object_id": None,
                "object_count": 0,
                "objects": [],
                "catalog_revision": self.asset_catalog.revision if self.asset_catalog is not None else None,
            }

        index = SceneIndex(scene)
        # Only the configured OLS identity is a verified primary table in a
        # production scene.  A fallback to the canonical semantic name is
        # retained for small in-memory/unit fixtures that intentionally do
        # not carry a deployment configuration.  ``coffee_table`` and an
        # arbitrary surface are never promoted to primary implicitly.
        configured_ref = self.workspace_context.primary_table_metadata_ref
        table_aliases = {"table", "desk", "desktop", "work_table", "桌子", "桌面", "台面"}
        objects = []
        table_ids = []
        for item in sorted(scene.objects, key=lambda value: value.object_id_in_scene):
            oid = item.object_id_in_scene
            semantic = index.semantic(oid)
            transform = index.transform(oid)
            renderer = index.properties(oid, "MeshRenderer")
            semantic_name = semantic.semantic_name if semantic is not None else ""
            category = semantic.category if semantic is not None else ""
            canonical_asset_name = canonical_name(semantic_name, self.aliases)
            metadata_ref = index.metadata_ref(oid)
            metadata_type = index.metadata_type(oid)
            # Stale Scene labels may name a different model after an OLS
            # upgrade. Use the same catalogue identity as grounding. Robot
            # labels still describe the deployment role (left/right/wrist).
            if metadata_type == "model" and getattr(self.assets, "typed_namespaces", False):
                canonical_asset_name = asset_name_for_object(item, index, self.assets, self.aliases)
            if configured_ref is not None:
                is_table = (metadata_ref == configured_ref and metadata_type == "model"
                            and (canonical_asset_name in table_aliases
                            or category.casefold() in {"surface", "support_surface", "table"}))
                # An explicitly configured table must also be resolvable by
                # the read-only asset adapter; otherwise do not advertise a
                # usable support plane to Qwen.
                if is_table:
                    try:
                        self.assets.resolve(metadata_ref, asset_type="model")
                    except Exception:
                        is_table = False
            else:
                is_table = canonical_asset_name in table_aliases and category.casefold() in {
                    "surface", "support_surface", "table", "furniture", ""
                }
            if is_table:
                table_ids.append(oid)
            # Resolve asset tags for scene context so Qwen can distinguish
            # objects by their semantic tags (e.g., "花纹" vs "浮雕纹")
            asset_tags = []
            if metadata_ref and self.assets is not None:
                try:
                    asset = self.assets.resolve(metadata_ref, metadata_type) if metadata_type else self.assets.resolve(metadata_ref)
                    asset_tags = list(asset.tags) if asset else []
                except (LookupError, ValueError, AttributeError):
                    # Tags are optional understanding context, not authorization
                    # to edit an unresolved asset. Binding/geometry still validates it.
                    pass
            objects.append({
                "object_id": oid,
                "object_name": item.object_name_in_scene,
                "semantic_name": canonical_asset_name,
                "category": category,
                "support": semantic.support if semantic is not None else None,
                "parent": transform.parent if transform is not None else None,
                "color_override": renderer.forceOverrideColor if renderer is not None else None,
                "tags": asset_tags,
            })
        return {
            **({"task_recipes": sorted(self.task_graphs.graphs)} if self.control_skill_contract or
               len(index.arm_root_ids()) >= 2 else {}),
            "basis": "current",
            "scene_identity": [scene.scene_id, scene.scene_version, scene.scene_sub_version],
            "focus": dialogue.published_focus(scene, aliases=self.aliases, assets=self.assets)
                     if hasattr(dialogue, "published_focus") else {},
            "arrangements": arrangement_index.understanding_context(scene) if arrangement_index is not None else [],
            "primary_table_available": len(table_ids) == 1,
            "primary_table_object_id": table_ids[0] if len(table_ids) == 1 else None,
            "object_count": len(scene.objects),
            "objects": objects,
            "catalog_revision": self.asset_catalog.revision if self.asset_catalog is not None else None,
        }

    def _validate_robot_platform(self, scene, robot_profile=None):
        """Guard the single-arm planning path against an ambiguous platform.

        Only arm-like robot objects participate; grippers, cameras and passive
        articulated models are intentionally ignored.  The arm model is not a
        capability claim: the control runtime resolves the URDF and joint table
        from the imported scene, so one arm of any family may plan.  Two or more
        arms are a dual-arm deployment, which needs an explicit ``RobotProfile``
        because the manifest, not the scene, declares the command groups.
        """
        if robot_profile is not None or scene is None:
            return
        index = SceneIndex(scene)
        detected = []
        for obj in scene.objects:
            oid = obj.object_id_in_scene
            driver = index.robot_driver(oid)
            if driver is None or driver.role == "passive" or not driver.joint_sequence:
                continue
            if index.metadata_type(oid) != "robot":
                continue
            semantic = index.semantic(oid)
            if semantic is not None and semantic.category.casefold() not in {"robot", "arm", "manipulator"}:
                continue
            ref = index.metadata_ref(oid)
            if not ref:
                continue
            try:
                asset = self.assets.resolve(ref, "robot")
                name = asset.semantic_name
            except Exception:
                # Scene validation normally resolves this earlier.  Keep the
                # diagnostic useful if a direct caller bypasses Web validation.
                name = ref.rsplit("/", 1)[-1]
            detected.append((oid, ref, name))
        if len(detected) <= 1:
            return
        names = sorted({normalize_robot_platform_name(name) for _, _, name in detected})
        raise BrainError(
            "capability_unsupported",
            "processing",
            f"场景中有 {len(detected)} 台机械臂（{', '.join(names)}），"
            "双臂任务必须绑定 RobotProfile 声明命令组；未绑定时不会用单臂通路伪造双臂命令。",
            category="capability",
            configured_robot=normalize_robot_platform_name(self.robot),
            detected_robots=names,
        )

    def understand_turn(self, instruction: str, *, scene: SceneConfig | None = None,
                        dialogue=None, arrangement_index=None, original_context=None, mode_context=None, step_kind=None,
                        predecessor=None, resolved_roles=None, step_units=None, role_names=None, unit_grants=None) -> BrainTurn:
        """Call understanding once; keep injected context out of the user text."""
        import re
        if re.search(r"(?:交换|互换).*(?:位置|坐标)|(?:位置|坐标).*互换", instruction):
            return BrainTurn(status="unsupported_task", turn_kind="unsupported_task",
                             instruction=instruction,
                             clarification_question="当前不支持物体位置交换。请分别指定需要移动的对象和目标位置；本轮未修改场景或执行机器人任务。")
        from .scene.initial_robot import split_initial_robot
        initial_robot, task_instruction = split_initial_robot(instruction)
        if initial_robot is not None:
            turn = self.understand_turn(task_instruction, scene=scene, dialogue=dialogue,
                                       arrangement_index=arrangement_index, original_context=original_context,
                                       mode_context=mode_context, step_kind=step_kind, resolved_roles=resolved_roles,
                                       step_units=step_units, role_names=role_names)
            return turn.model_copy(update={"initial_robot_asset": initial_robot, "instruction": instruction})
        fusion = getattr(self.understanding, "fusion_router", None) is not None
        instruction = re.sub(r"\s*\[dialogue_(?:ref_set|ref|exclude)=[^\]]*\]", "", instruction)
        if fusion and not step_kind:
            # Direct, single-turn API callers also use the same split-only D;
            # only the session runner can execute a multi-step plan.
            plan = self.decompose(instruction)
            if plan.composite:
                raise ValueError("composite_requires_session_runner")
            step_kind = plan.steps[0].kind.value
        isolated = fusion and step_kind == "robot_task"
        step_references = None
        step_members = None
        if resolved_roles is not None:
            # The context model has already chosen the participants. U
            # cannot infer another history from old utterances, layout
            # descriptions, focus ranks or pronoun regular expressions.
            from .context_v3.binding import public_roles
            # C+D precedes routing: a generic subject becomes the member
            # role on a layout. Share this view with both U and binding.
            if self.context_mode == "v3.1" and step_kind == "scene_layout":
                subjects = {"target", "source", "members"}.intersection(resolved_roles)
                if len(subjects) == 1 and "members" not in subjects:
                    resolved_roles = dict(resolved_roles)
                    resolved_roles["members"] = resolved_roles.pop(subjects.pop())
            step_references = public_roles(resolved_roles)
            if not isolated:
                from collections import Counter
                step_members = {role: dict(Counter(ptr.kinds)) for role, ptr in resolved_roles.items()}
            dialogue = None
            predecessor = None
        typed_scope = (fusion and step_kind in {"robot_task", "scene_query", "scene_edit", "scene_layout"}
                       and getattr(self.understanding, "understanding_wire_format", None) == "compact_v1")
        if isolated:
            # Bind AFTER language extraction. Do not even build the scene summary
            # or dynamic catalog for a robot U request, including its repair.
            request = TaskUnderstandingRequest(instruction=instruction, route_hint=step_kind,
                step_units=step_units, role_names=role_names, preserve_omissions=self.context_mode=="v3.1",
                task_memory=list(getattr(dialogue, "accepted_utterances", ())) if resolved_roles is None else None,
                step_references=step_references)
            if self.context_mode == "v3.1" and resolved_roles:
                subjects = [p for role, p in resolved_roles.items()
                            if role in {"source", "target", "members"}]
                if len(subjects) == 1 and len(subjects[0].ids) == len(subjects[0].kinds) == 1:
                    request._bound_subject_kind = subjects[0].kinds[0]
            if getattr(self, "v4_variant", None):
                from .v4.truth import SimulationTruthProvider
                hands = (mode_context or {}).get("confirmed_holding", {})
                request._v4 = SimulationTruthProvider(scene).evidence(self.v4_variant, hands)
                if unit_grants:
                    request._v4["step_roles"] = unit_grants
            turn = self.understanding.understand_turn(request)
        # The OLS directory is a per-turn input, not a process-start constant.
        # Adapters backed by a read-only local index can cheaply return the same
        # revision; adapters that refresh from OLS expose the new revision here.
        # Updating the provider prompt and the request together prevents a new
        # catalog from being used to interpret an old response (or vice versa).
        self._refresh_understanding_catalog()
        # Bracketed markers are an internal hint in old prompt transcripts.
        # Only annotations created for this call may grant reference authority.
        deferred_reference_error = None
        markers = {}
        provider_instruction = instruction
        try:
            from .semantics.spatial_phrases import requests_original_scene
            original_requested = requests_original_scene(instruction)
            from .session.dialogue_state import DialogueState
            from .semantics.robot_language_binding import self_contained_roles
            local = isolated and typed_scope and self_contained_roles(turn.task_intent, instruction)
            if dialogue and scene is not None and not original_requested and not local:
                if typed_scope and isinstance(dialogue, DialogueState):
                    scope = dialogue.reference_scope(instruction, scene, aliases=self.aliases, assets=self.assets)
                    markers = {key: names for key, names in scope.items() if key != "dialogue_exclude"}
                else:
                    # Keep the original text-provider extension point, including
                    # DialogueState subclasses which override contextualize().
                    options = (dict(aliases=self.aliases, assets=self.assets)
                               if isinstance(dialogue, DialogueState) else {})
                    provider_instruction = dialogue.contextualize(instruction, scene, **options)
                    markers = {m[1]: m[2].split(",") for m in re.finditer(
                        r"\[(dialogue_ref_set|dialogue_ref)=([^\]]+)\]", provider_instruction[len(instruction):])}
        except ValueError as exc:
            if str(exc) not in {"dialogue_reference_missing", "dialogue_reference_ambiguous"}:
                raise
            # Only parsed lifecycle can establish whether 'it' is a new object
            # introduced in this turn. Do not reject it before understanding.
            deferred_reference_error = exc
        original_layout = typed_scope and step_kind == "scene_layout" and original_requested
        if original_layout:
            if original_context is None:
                raise ValueError("original_scene_unavailable")
            # A layout binds whole sets. Never offer a current ID in an
            # original-snapshot group even if it has the same display name.
            scene_context = dict(original_context, basis="original")
        else:
            scene_context = {} if isolated else self._understanding_scene_context(
                scene, arrangement_index, dialogue=None if original_requested else dialogue)
        if not isolated:
            from .models.fusion_roles import project_focus
            project_focus(scene_context, markers, dialogue,
                          instruction if typed_scope and not original_requested else "")
            if typed_scope and predecessor and not original_requested and step_kind in {"scene_edit", "scene_query"}:
                for item in scene_context.get("focus", {}).values():
                    if item.get("turn_id") == predecessor and item.get("current"):
                        item["step_result"] = True
        if mode_context is not None and not isolated:
            scene_context["robot_mode"] = mode_context
        if original_context is not None and not isolated and not original_layout and (not fusion or original_requested):
            from copy import deepcopy
            scene_context["original_snapshot"] = deepcopy(original_context)
        # Resolve only the product's unambiguous action default, before U.
        # This is context for parsing, never a conversion of an edit payload
        # into executable robot commands. Mixed requests remain with U/D.
        route_hint = step_kind if fusion else (_action_route_hint(instruction) or step_kind)
        vocabulary = groups = None
        if (fusion and self.asset_catalog and
                (step_kind == "scene_query" or typed_scope and step_kind == "scene_edit")):
            from .semantics.noun_index import reference_names, reference_vocabulary
            vocabulary = reference_vocabulary(self.asset_catalog, scene, self.assets)
            names = reference_names(instruction, vocabulary, self.asset_catalog, self.category_aliases,
                                    canonical_singles=step_kind == "scene_edit")
            scene_context["reference_names"] = names
            groups = names["groups"]
        from .semantics.layout_membership import operation_hint, ordering_evidence
        if not isolated:
            use_layout = not fusion or route_hint == "scene_layout" and not typed_scope
            order_hint, order_only = ordering_evidence(instruction) if use_layout else (None, False)
            request = TaskUnderstandingRequest(instruction=provider_instruction,
                                           asset_catalog=self.asset_catalog if self.catalog_for_provider else None,
                                           workspace=self.workspace_context,
                                           scene_context=scene_context, route_hint=route_hint,
                                           step_references=step_references, step_members=step_members, role_names=role_names,
                                           preserve_omissions=self.context_mode=="v3.1",
                                           layout_operation_hint=operation_hint(instruction, has_scene=bool(scene and scene.objects)) if use_layout else None,
                                           layout_order_hint=order_hint, layout_order_only=order_only)
        if isolated:
            from .semantics.robot_language_binding import bind_language_roles
            if resolved_roles is not None:
                from .context_v3.binding import resolve_placeholders
                turn = resolve_placeholders(turn, resolved_roles, role_names=role_names)
            turn = bind_language_roles(turn, markers, instruction, self.asset_catalog, self.aliases,
                                       self.category_aliases, scene=scene, assets=self.assets)
        elif hasattr(self.understanding, "understand_turn"):
            turn = self.understanding.understand_turn(request)
        else:
            intent = self.understanding.understand(request)
            turn = BrainTurn(status="accepted", turn_kind="robot_task", instruction=instruction, task_intent=intent)
        # Keep unambiguous existence/count language on the read-only query
        # route even if a provider emits an accepted scene_edit envelope.  A
        # query must never acquire, resolve or commit an edit lease.
        if not fusion:
            turn = _canonicalize_query_route(turn, instruction)
        elif vocabulary is not None:
            from .semantics.noun_index import bind_existing_roles
            turn = bind_existing_roles(turn, self.asset_catalog, self.category_aliases,
                                       scene=scene, assets=self.assets, aliases=self.aliases,
                                       vocabulary=vocabulary, groups=groups)
        # Legacy understand() providers encode direct scene moves inside a
        # TaskIntent and the downstream compatibility adapter handles them.
        # Enforce the envelope contract only for typed understand_turn().
        if not fusion and hasattr(self.understanding, "understand_turn"):
            turn = _check_action_route(turn, instruction, route_hint)
        # Bind the canonical turn to the exact catalog used in its provider
        # request.  This is checked again immediately before scene editing so
        # an OLS update between understanding and execution cannot retarget a
        # model key to a different asset.
        turn = turn.model_copy(update={"instruction": instruction,
                                       "asset_catalog_revision": self.asset_catalog.revision
                                       if self.asset_catalog is not None else None})
        # The scene basis is a safety-sensitive routing decision, not a
        # semantic detail that Qwen may omit.  An explicit user request for
        # the original/initial scene must win over a model response that
        # leaves the default as ``current``; otherwise an apparently valid
        # edit silently mutates the latest scene instead of deriving from the
        # immutable import snapshot.
        if original_requested and turn.scene_edit is not None and turn.scene_edit.scene_basis != "original":
            turn = turn.model_copy(update={"scene_edit": turn.scene_edit.model_copy(update={"scene_basis": "original"})})
        if deferred_reference_error is not None and turn.status == TurnStatus.ACCEPTED:
            from .contracts.turn import SceneEditPlan
            edits = turn.scene_edit
            introduced, reused = set(), set()
            valid_local = isinstance(edits, SceneEditPlan)
            if valid_local:
                by_id = {e.entity_id:e for e in edits.entities}
                for edit in edits.operations:
                    if edit.reference in by_id and (by_id[edit.reference].dialogue_ref or by_id[edit.reference].dialogue_ref_set):
                        valid_local &= edit.reference in introduced
                    if edit.operation == "add":
                        introduced.add(edit.target)
                    elif edit.target in introduced:
                        reused.add(edit.target)
                    elif edit.target in by_id and (by_id[edit.target].dialogue_ref or by_id[edit.target].dialogue_ref_set):
                        valid_local = False
            named_source = False
            if turn.task_intent and len(turn.task_intent.operations) == 1:
                op = turn.task_intent.operations[0]
                source = next((e for e in turn.task_intent.entities if e.entity_id == (op.source or op.target)), None)
                clauses = re.split(r"[,，;；]|然后|接着|\bthen\b", instruction, flags=re.I)
                if source and len(clauses) > 1 and DialogueState.PRONOUN_SINGULAR.search(clauses[-1]):
                    labels = {source.semantic_name, *source.aliases}
                    labels.update(label for label, name in self.aliases.items() if name == source.semantic_name)
                    named_source = any(label and (
                        re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", clauses[0], re.I)
                        if label.isascii() else label in clauses[0]) for label in labels)
            if not named_source and (not valid_local or not reused):
                raise deferred_reference_error
        if turn.task_intent is not None:
            turn = turn.model_copy(update={"task_intent": turn.task_intent.model_copy(update={"instruction": instruction})})
        use_current = dialogue is not None and scene is not None and not (turn.scene_edit and turn.scene_edit.scene_basis == "original")
        if turn.focus_complements and not use_current and resolved_roles is None:
            raise ValueError("dialogue_reference_missing")
        if use_current:
            # Compact roles carry their own focus or an authorised handle.
            # A second noun/word-order pass here could also turn the other
            # endpoint into a pronoun, or broaden an explicit count.
            if not typed_scope and isinstance(dialogue, DialogueState):
                turn = dialogue.apply_references(turn, provider_instruction, aliases=self.aliases)
            if turn.focus_complements:
                turn = dialogue.bind_complements(turn, scene, aliases=self.aliases, assets=self.assets,
                                                 category_aliases=self.category_aliases)
            elif not typed_scope:
                turn = dialogue.apply_exclusions(turn, scene, aliases=self.aliases, assets=self.assets)
        if resolved_roles is not None:
            from .context_v3.binding import authorize
            turn = authorize(turn, resolved_roles, scene, original=original_requested,
                             grounder=self.grounder, scoped=self.context_mode=="v3.1",
                             primary_table_id=scene_context.get("primary_table_object_id"))
        turn = self.domain_policy.classify(turn, instruction, **({"locked_kind": step_kind} if fusion else {}))
        if turn.scene_edit is not None and turn.scene_edit.scene_basis == "original" and not original_requested:
            raise ValueError("original_scene_requires_explicit_request")
        if typed_scope and turn.arrangement_spec is not None:
            if (turn.arrangement_spec.basis == "original") != original_requested:
                raise ValueError("original_scene_requires_explicit_request" if not original_requested
                                 else "scene_layout_basis_conflict")
        # The role decoder has already verified and converted each cited
        # length. Only legacy providers can still supply unbound measures.
        if not typed_scope and turn.status == TurnStatus.ACCEPTED and turn.turn_kind == TurnKind.ROBOT_TASK:
            turn = turn.model_copy(update={"task_intent": normalize_motion_language(turn.task_intent)})
        return turn

    def decompose_pending(self, instruction, additions):
        """Split deferred user messages independently, then route in one pass."""
        from .models.task_decomposition import TaskDecompositionRequest
        return self.understanding.decompose_group([
            TaskDecompositionRequest(instruction=text) for text in (instruction, *additions)
        ])

    def decompose(self, instruction: str, *, scene: SceneConfig | None = None, original_instruction=None, dialogue=None, mode_context=None):
        """Run semantic decomposition once per external task; replay providers may omit D."""
        from .models.task_decomposition import TaskDecompositionRequest

        if not hasattr(self.understanding, "decompose"):
            return None
        if getattr(self.understanding, "fusion_router", None) is not None:
            return self.understanding.decompose(TaskDecompositionRequest(instruction=instruction))
        context = self._understanding_scene_context(scene, dialogue=dialogue)
        if dialogue is not None and scene is not None and hasattr(dialogue, "contextualize"):
            try:
                marked = dialogue.contextualize(instruction, scene, aliases=self.aliases, assets=self.assets)
            except ValueError:
                marked = instruction
            if marked != instruction:
                context["reference_context"] = marked[len(instruction):].strip()
                context["previous_focus_ids"] = dialogue.last_entity_ids
        if mode_context:
            context["robot_mode"] = mode_context
        value = self.understanding.decompose(TaskDecompositionRequest(
            instruction=instruction, original_instruction=original_instruction,
            scene_context=context))
        return value if value is not None and value.composite else None

    def _refresh_understanding_catalog(self):
        """Pin both U entry points to the same validated, current OLS snapshot."""
        if not hasattr(self.assets, "catalog_snapshot"):
            return
        if hasattr(self.assets, "refresh_from_source"):
            self.assets.refresh_from_source()
        current_catalog = self.assets.catalog_snapshot(
            aliases=None, registered_profiles=self.registered_profiles)
        if self.asset_catalog is None or current_catalog.revision != self.asset_catalog.revision:
            self.asset_catalog = current_catalog
            if hasattr(self.understanding, "set_asset_catalog"):
                self.understanding.set_asset_catalog(current_catalog)

    def understand_composite(self, instruction, *, scene, ordered_steps=None, arrangement_index=None, original_context=None, mode_context=None, dialogue=None):
        from .models.task_understanding import TaskUnderstandingRequest
        from .contracts.composite_turn import CompositeTask
        if not hasattr(self.understanding, "understand_composite"):
            raise ValueError("composite_understanding_unavailable")
        self._refresh_understanding_catalog()
        context = self._understanding_scene_context(scene, arrangement_index, dialogue=dialogue)
        if ordered_steps is not None:
            context["ordered_steps"] = ordered_steps
        if mode_context is not None:
            context["robot_mode"] = mode_context
        if original_context is not None:
            from copy import deepcopy
            context["original_snapshot"] = deepcopy(original_context)
        request = TaskUnderstandingRequest(instruction=instruction,
            asset_catalog=self.asset_catalog if self.catalog_for_provider else None,
            workspace=self.workspace_context, scene_context=context)
        return CompositeTask.model_validate(self.understanding.understand_composite(request))

    def bound_edit(self, turn, scene):
        """Bind the same typed selection against either an original or a live snapshot."""
        if not turn.role_exclusions:
            return turn.scene_edit
        from .semantics.role_exclusions import bind_omissions
        members = bind_omissions(turn, turn.scene_edit.entities, self.asset_catalog, scene,
                                 assets=self.assets, aliases=self.aliases, category_aliases=self.category_aliases)
        return turn.scene_edit.model_copy(update={"entities": members})

    def process_turn(self, request_id: str, turn: BrainTurn, scene: SceneConfig | None, *,
                     dialogue=None, bindings_override=None, edit_defaults=None,
                     capture: Callable[[], CameraFrame] | None = None,
                     held_object: SceneId | None = None, holding_by_arm=None,
                     robot_profile=None, robot_setup_revision=0, arm_states=None,
                     assignment_capture: Callable[[], CameraFrame] | None = None,
                     seen_scene_object_ids=None, next_scene_object_id=None,
                     arrangement_record=None,
                     reserve_layout_ids=None,
                     prefer_auto_resolve: bool = False, locked_robot_mode=None) -> BrainResult:
        """Consume an understood turn without another provider call or normalization."""
        self.skill_planner.last_trace = None
        if turn.status != TurnStatus.ACCEPTED:
            return BrainResult(status=turn.status, turn_kind=turn.turn_kind)
        if (turn.asset_catalog_revision is not None and self.asset_catalog is not None
                and turn.asset_catalog_revision != self.asset_catalog.revision):
            raise ValueError("asset_catalog_revision_conflict")
        dual = robot_profile is not None and robot_profile.setup.mode == "dual"
        native_dual = robot_profile is None and locked_robot_mode != "single" and dual_bindings(scene)
        if not dual and not native_dual:
            if (locked_robot_mode == "single" or robot_profile is not None and robot_profile.setup.mode == "single") and turn.task_intent is not None:
                turn.task_intent.require_single_arm_compatible()
            else:
                turn.require_legacy_execution()
        elif dual and turn.robot_setup_request is not None:
            request = turn.robot_setup_request
            if request.mode != "dual" or request.profile_id not in {None, robot_profile.setup.profile_id}:
                raise ValueError("robot_setup_switch_required")
        if turn.turn_kind == TurnKind.SESSION_CONTROL:
            return BrainResult(turn_kind=turn.turn_kind, session_action=turn.session_control)
        if scene is None:
            raise ValueError("scene_required")
        if turn.turn_kind == TurnKind.SCENE_EDIT:
            edited = self.scene_editor.edit_result(self.bound_edit(turn, scene), scene, dialogue=dialogue, defaults=edit_defaults,
                                                  bindings_override=bindings_override,
                                                  seen_scene_object_ids=seen_scene_object_ids,
                                                  next_scene_object_id=next_scene_object_id)
            return BrainResult(turn_kind=turn.turn_kind, scene_patch=edited.patch,
                               edit_bindings=edited.entity_bindings,
                               focus_object_ids=edited.focus_object_ids or None,
                               deleted_object_ids=edited.deleted_object_ids,
                               assumptions=edited.assumptions)
        if turn.turn_kind == TurnKind.SCENE_LAYOUT:
            from .planning.layout_planner import expanded_count
            from .planning.layout_centers import resolve_layout_candidate, uses_center_planner
            from .planning.layout_constraints import validate_explicit_layout_constraints
            validate_explicit_layout_constraints(turn.instruction, turn.arrangement_spec)
            spec = turn.arrangement_spec
            from .semantics.layout_selection import selection_evidence
            from .models.layout_roles import typed_layout
            evidence = {} if typed_layout(self) else selection_evidence(turn.instruction, self.asset_catalog)
            if evidence.get("single_asset"):
                if {asset.alias for asset in spec.items.assets} != {evidence["single_asset"]}:
                    raise ValueError("scene_layout_requested_asset_mismatch")
            if evidence.get("exact_count") and (spec.items.count_mode != "exact"
                                                or spec.items.requested_count != evidence["exact_count"]):
                raise ValueError("scene_layout_count_conflict")
            if evidence.get("automatic_quantity") and "exact_count" not in evidence and spec.operation in {"create", "append"}:
                if not spec.items.auto_count or spec.items.requested_count < 2:
                    raise ValueError("scene_layout_auto_quantity_invalid")
            if bounds := evidence.get("count_range"):
                if [spec.items.min_count, spec.items.max_count] != bounds:
                    raise ValueError("scene_layout_count_bounds_mismatch")
            elif evidence.get("automatic_quantity") and spec.items.min_count is not None:
                raise ValueError("scene_layout_count_bounds_not_authorized")
            for field in ("category", "min_distinct"):
                if field in evidence and getattr(spec.items, field) != evidence[field]:
                    raise ValueError("scene_layout_selection_constraint_lost: " + field)
            direct = uses_center_planner(spec, turn.instruction, live=turn.asset_catalog_revision is not None)
            if spec.operation in {"append", "rearrange", "replace"}:
                if (arrangement_record is None or arrangement_record.scene_id != scene.scene_id
                        or arrangement_record.arrangement_id != spec.arrangement_id):
                    raise ValueError("scene_layout_arrangement_missing")
                existing_ids = {o.object_id_in_scene for o in scene.objects}
                if not set(arrangement_record.slot_bindings.values()) <= existing_ids:
                    raise ValueError("scene_layout_arrangement_members_missing")
            if spec.region.kind in {"around", "near", "relative"} and not spec.region.anchor_ref:
                raise ValueError("scene_layout_anchor_missing")
            if spec.region.kind not in {"surface_region", "around", "near", "relative"}:
                raise ValueError("scene_layout_region_requires_resolver_support")
            references = [spec.region.surface_ref]
            if spec.region.kind != "surface_region":
                references.append(spec.region.anchor_ref)
            from .grounding.scene_reference_resolver import SceneReferenceResolver
            resolver = SceneReferenceResolver(
                table_metadata_ref=self.workspace_context.primary_table_metadata_ref,
                assets=self.assets, aliases=self.aliases)
            try:
                for reference in dict.fromkeys(references):
                    resolver.resolve(reference, scene=scene)
            except Exception as exc:
                raise ValueError("scene_layout_region_unresolved") from exc
            if reserve_layout_ids is not None and spec.operation != "rearrange":
                minimum = max(next_scene_object_id or 0,
                              max((obj.object_id_in_scene for obj in scene.objects), default=-1) + 1)
                reservation_size = (spec.items.max_count if spec.items.count_mode == "auto"
                                    and spec.items.max_count is not None and spec.operation in {"create", "append"}
                                    else expanded_count(spec))
                next_scene_object_id = reserve_layout_ids(reservation_size, minimum)
            from .planning.layout_quantity import quantity_candidates
            requested_spec = spec
            last_geometry_error = None
            for quantity_attempt, candidate_spec in enumerate(quantity_candidates(requested_spec), 1):
                try:
                    layout_plan, edited = resolve_layout_candidate(
                        self, candidate_spec, scene, edit_defaults, arrangement_record, direct=direct,
                        seen_ids=seen_scene_object_ids, next_id=next_scene_object_id)
                except ValueError as error:
                    if str(error) not in {"scene_layout_collision", "scene_layout_candidate_outside_region", "scene_layout_capacity_exceeded",
                                          "scene_layout_workspace_exceeded"}:
                        raise
                    last_geometry_error = error
                    continue
                spec = candidate_spec
                if spec != requested_spec:
                    edited.assumptions.extend([
                        f"layout_count_requested={requested_spec.items.requested_count}",
                        f"layout_count_resolved={spec.items.requested_count}",
                        f"layout_count_search_attempts={quantity_attempt}",
                        "layout_count_adjustment=authorized_range"])
                break
            else:
                raise last_geometry_error
            from .scene.layout_resolver import LayoutResolver
            focus_ids = edited.created_object_ids or edited.focus_object_ids or []
            resolution = LayoutResolver().resolve(spec, layout_plan, scene_id=scene.scene_id,
                                                  scene_version=scene.scene_version + 1,
                                                  instance_ids=focus_ids)
            resolution.adjusted_spacing_m = edited.adjusted_layout_spacing_m
            resolution.assumptions = list(edited.assumptions)
            # Record actual candidate transforms, not an unrelated projection
            # across the full support bounds.
            from .scene.scene_manager import SceneManager
            from .scene.scene_graph import world_transform
            candidate = SceneManager(scene).apply_patch(edited.patch)
            resolution.world_positions = {slot: tuple(world_transform(candidate, oid).position[:2])
                                          for slot, oid in resolution.slot_bindings.items()}
            if spec.operation == "append":
                from .scene.scene_graph import world_transform
                old_bindings = arrangement_record.slot_bindings
                resolution = resolution.model_copy(update={
                    "instance_ids": [*old_bindings.values(), *resolution.instance_ids],
                    "slot_bindings": {**old_bindings, **resolution.slot_bindings},
                    "slot_assets": {**arrangement_record.slot_assets, **resolution.slot_assets},
                    "world_positions": {
                        **{slot: tuple(world_transform(scene, oid).position[:2])
                           for slot, oid in old_bindings.items()},
                        **resolution.world_positions},
                })
            return BrainResult(turn_kind=turn.turn_kind, layout_plan=layout_plan,
                               layout_resolution=resolution,
                               scene_patch=edited.patch, focus_object_ids=edited.focus_object_ids or None,
                               deleted_object_ids=edited.deleted_object_ids,
                               assumptions=edited.assumptions)
        if turn.turn_kind == TurnKind.SCENE_QUERY:
            visual = turn.scene_query.evidence_source == "image"
            if visual and (self.vision_provider is None or capture is None):
                raise ValueError("query_visual_evidence_required")
            query = SceneQueryEngine(aliases=self.aliases, category_aliases=self.category_aliases, assets=self.assets,
                                    include_extents=self.context_mode in {"v3", "v3.1"},
                                    near_distance_m=self.query_near_distance_m).query(
                                        turn.scene_query.model_copy(update={"evidence_source": "scene"}), scene, dialogue)
            if visual:
                from .scene.component_access import SceneIndex
                from .contracts.task_intent import TaskEntity
                index, frame = SceneIndex(scene), capture()
                identifiers = set(query.object_ids)
                if query.reference_object_id is not None:
                    identifiers.add(query.reference_object_id)
                if not identifiers:
                    raise ValueError("query_visual_evidence_required: 无候选不能证明画面中没有物体")
                for oid in sorted(identifiers):
                    semantic = index.semantic(oid)
                    name = asset_name_for_object(index.object(oid), index, self.assets, self.aliases)
                    entity = TaskEntity(entity_id=name, semantic_name=name,
                                        category=semantic.category)
                    self.vision_fallback.resolve(entity, [index.object(oid)], scene, frame, self.vision_provider)
                query.evidence_source = "image_and_scene_geometry"
                query.reply = "已通过当前真实图像核对候选物体；以下关系依据同一快照的场景几何。" + (query.reply or str(query.names))
            return BrainResult(turn_kind=turn.turn_kind, scene_query_result=query, focus_object_ids=query.object_ids)
        # Do this immediately before grounding/planning so scene edits and
        # queries remain displayable on unsupported platforms, while robot
        # tasks cannot fall through to the fixed UR5e exporter.
        if not native_dual:
            self._validate_robot_platform(scene, robot_profile=robot_profile)
        intent = turn.task_intent
        if getattr(self.understanding, "fusion_router", None) is None:
            from .semantics.transfer_selection import bind_transfer_category
            intent = bind_transfer_category(intent, scene, self.asset_catalog, self.category_aliases)
        elif turn.role_exclusions:
            from .semantics.role_exclusions import bind_omissions
            members = bind_omissions(turn, intent.entities, self.asset_catalog, scene,
                                     assets=self.assets, aliases=self.aliases, category_aliases=self.category_aliases)
            intent = intent.model_copy(update={"entities": members})
        if robot_profile is not None and not dual:
            if arm_states is None or not arm_states.arms["single"].state_known:
                raise ValueError("robot_runtime_state_unknown")
            if robot_profile.v2_robot is None:
                raise ValueError("robot_profile_v2_robot_missing")
            held_object = arm_states.arms["single"].holding_object
        if getattr(self.understanding, "fusion_router", None) is not None:
            from .models.fusion_domains import validate_named_scope
            from .semantics.robot_language_binding import bind_confirmed_hands
            validate_named_scope(intent.entities, self.asset_catalog)
            intent = bind_confirmed_hands(intent, scene, arm_states=arm_states, held=held_object,
                by_arm=holding_by_arm, assets=self.assets, aliases=self.aliases, held_roles=turn.held_roles,
                allow_pinned_hands=self.context_mode in {"v3", "v3.1"})
        overrides = dialogue.bindings(intent, scene, aliases=self.aliases, assets=self.assets) if dialogue else {}
        for entity_id, ids in (bindings_override or {}).items():
            if entity_id in overrides and overrides[entity_id] != ids:
                raise ValueError("grounding_binding_conflict: " + entity_id)
            overrides[entity_id] = ids
        frame = None
        while True:
            try:
                grounded = self.grounder.ground(intent, scene, overrides,
                                                prefer_auto_resolve=prefer_auto_resolve,
                                                logical_task_id=request_id)
                break
            except GroundingAmbiguous as exc:
                # Geometry already proved that a comparative relation is tied
                # (or that a half-plane still contains multiple objects). A
                # generic RGB detector cannot establish the missing object-ID
                # binding, so ask the user instead of producing a misleading
                # vision-evidence error.
                # An unqualified noun supplies no visual selection criterion.
                # A picture cannot tell which of two apples the user intends;
                # ask instead of invoking capture/VLM as an arbitrary chooser.
                identifying_tags = [tag for tag in exc.entity.tags
                                    if canonical_name(tag, self.grounder.aliases) !=
                                    canonical_name(exc.entity.semantic_name, self.grounder.aliases)]
                visual_selector = bool(exc.entity.color or identifying_tags) or any(
                    marker in intent.instruction for marker in ("根据画面", "根据图像", "看图", "画面中"))
                if not visual_selector or exc.reason != "multiple_candidates" or self.vision_provider is None \
                        or capture is None or exc.entity.entity_id in overrides:
                    raise
                if frame is None:
                    frame = capture()
                try:
                    ids = self.vision_fallback.resolve(exc.entity, exc.candidates, scene, frame, self.vision_provider)
                except ValueError as vision_error:
                    # The VLM output is useful evidence for diagnostics, but
                    # without a unique scene-object mapping it is still an
                    # ordinary grounding ambiguity from the user's point of
                    # view.
                    if str(vision_error).startswith("vision_grounding_"):
                        raise GroundingAmbiguous(exc.entity, exc.candidates, reason="vision_ambiguous") from vision_error
                    raise
                overrides[exc.entity.entity_id] = ids
        # v4 schedules per-arm chains after assignment; the legacy global
        # barrier would incorrectly serialize independent opposite-arm work.
        origins = {}
        if self.context_mode == "v3.1":
            from .context_v3.manifest.members import check_cardinality
            check_cardinality(turn,grounded)
            if getattr(self, "v4_variant", None) == "B":
                from .v4.truth import verify_views
                verify_views(scene, intent, grounded)
        grounded = self.expander.expand(grounded, scene, origins=origins if self.context_mode=="v3.1" else None,
            serial_barriers=not (native_dual or dual and robot_profile.commands_version == "4.1"))
        grounded = self.motion.resolve(grounded)
        if native_dual:
            from .planning.scene_arm_tasks import plan_dual_scene
            commands, trace = plan_dual_scene(request_id, grounded, scene, holding_by_arm,
                                              assets=self.assets, arm_usage=intent.arm_usage)
            self.skill_planner.last_trace = trace
            return BrainResult(task_intent=intent, grounded_task=grounded, commands=commands, expansion_origins=origins,
                focus_object_ids=[e.scene_object_id for e in grounded.entities],
                planner_used=trace.used_planner, planner_trace=trace.debug_payload(),
                selection_decisions=list(self.grounder.last_selection_decisions))
        if dual:
            from .planning.cooperative_tasks import plan_dual_turn
            from .planning.dual_v4_planner import require_v4_contract
            if robot_profile.commands_version != "4.1":
                raise ValueError("unsupported_protocol_version: dual_requires_4.1")
            contract = require_v4_contract(self.control_skill_contract)
            if arm_states is None:
                raise ValueError("robot_runtime_state_unknown")
            grounded, commands, trace, assignment_audit = plan_dual_turn(
                task=grounded, scene=scene, profile=robot_profile, revision=robot_setup_revision,
                runtime=arm_states, contract=contract, request_id=request_id, arm_usage=intent.arm_usage,
                planner=self.skill_planner, recipe=self.dual_skill_recipe, capture=assignment_capture or capture,
                facts_path=self.cooperation_facts_path, graph_catalog=self.task_graphs)
            by_entity = {e.entity_id: e.scene_object_id for e in grounded.entities}
            return BrainResult(task_intent=intent, grounded_task=grounded, commands=commands, expansion_origins=origins,
                focus_object_ids=list(dict.fromkeys(by_entity[op.source or op.target] for op in grounded.operations)),
                planner_used=trace.used_planner, planner_trace={**trace.debug_payload(), "arm_assignment": assignment_audit},
                selection_decisions=list(self.grounder.last_selection_decisions))
        # The control runtime consumes the atomic-skill document directly, so
        # the semantic SkillPlan and the legacy exporter stay off this path.
        satisfied = []
        if getattr(self.understanding, "fusion_router", None) is not None:
            from .planning.atomic_planner import resolve_access_goals
            grounded, satisfied = resolve_access_goals(grounded, scene, self.assets, structured=bool(getattr(self, "v4_variant", None)))
        if getattr(self, "v4_variant", None):
            from .v4.compiler import compile_single
            commands, self.skill_planner.last_trace = compile_single(
                request_id, grounded, scene, self.assets, held_object)
        else:
            commands = self.skill_planner.plan_atomic(request_id, grounded, scene, held_object=held_object)
        trace = self.skill_planner.last_trace
        if satisfied:
            trace.validation["satisfied_access"] = satisfied
        by_entity = {e.entity_id:e.scene_object_id for e in grounded.entities}
        focus = list(dict.fromkeys(by_entity[op.source or op.target] for op in grounded.operations))
        return BrainResult(task_intent=intent, grounded_task=grounded, commands=commands, expansion_origins=origins,
                           focus_object_ids=focus, planner_used=trace.used_planner,
                           planner_trace=trace.debug_payload(),
                           selection_decisions=list(self.grounder.last_selection_decisions))

    def run(self, request_id: str, instruction: str, scene: SceneConfig, *,
            dialogue=None, capture: Callable[[], CameraFrame] | None = None,
            held_object: SceneId | None = None, bindings_override=None) -> BrainResult:
        turn = self.understand_turn(instruction, scene=scene, dialogue=dialogue)
        return self.process_turn(request_id, turn, scene, dialogue=dialogue, capture=capture,
                                 held_object=held_object, bindings_override=bindings_override)

    def run_turn(self, request_id, instruction, scene, **kwargs):
        return self.run(request_id, instruction, scene, **kwargs)
