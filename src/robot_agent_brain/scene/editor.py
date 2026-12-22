"""Atomic component scene edits; no robot motion or Control execution."""
from collections import Counter
import random

from ..perf_trace import timed
from dataclasses import dataclass, field, replace

from ..contracts.scene import ScenePatch, ScenePatchOperation, SceneComponent
from ..contracts.turn import SceneEditPlan
from ..grounding.scene_object_selector import SceneObjectSelector
from ..models.motion_policy import MotionPolicy
from .asset_resolver import AssetResolver
from .bootstrapper import make_object
from .component_access import SceneIndex
from .geometry import world_bounds
from .scene_graph import WorldTransform, world_transform, local_from_world, quaternion_matrix
from .scene_layout import SceneLayoutPolicy
from .layout_geometry import SceneLayoutGeometryRegistry
from .scene_manager import SceneManager
from .spatial_facts import SpatialFactResolver
from .transform_editor import translate, rotate
from .posture import fit_support, posture_transform
from .scale_policy import SceneScalePolicy
from .colors import ColorResolver
from ..grounding.scene_reference_resolver import SceneReferenceResolver
from ..errors import BrainError


@dataclass
class SceneEditResult:
    patch: ScenePatch
    focus_object_ids: list[int] = field(default_factory=list)
    created_object_ids: list[int] = field(default_factory=list)
    deleted_object_ids: list[int] = field(default_factory=list)
    entity_bindings: dict[str, list[int]] = field(default_factory=dict)
    assumptions: list[str] = field(default_factory=list)
    # Resolver-produced metadata, not a model-supplied distance.
    adjusted_layout_spacing_m: float | None = None


from .placement_offset import base_pose, edit_landing


class PlacementExhausted(ValueError):
    """The current arrangement has exhausted its legal placement candidates."""


class AddPlacementSearch:
    """Replay only private edit previews, retaining alternatives for earlier additions."""

    def __init__(self, clearance):
        self.clearance = clearance
        self.choices = []
        self.index = 0

    def choose(self, candidates):
        if self.index == len(self.choices):
            self.choices.append((next(candidates), candidates))
        position = self.choices[self.index][0]
        self.index += 1
        return position

    def advance(self):
        while self.choices:
            _, candidates = self.choices.pop()
            position = next(candidates, None)
            if position is not None:
                self.choices.append((position, candidates))
                self.index = 0
                return True
        return False


class SceneEditor:
    # Soft preference for unconstrained tabletop placement. A specified
    # measurement is never a preference and is never shortened to fit.
    _GAPS = (.05, .03, .02, .01, 0.)

    def __init__(self, assets, layout=None, *, seed=0, aliases=None, category_aliases=None,
                 scale_policy=None, scale_defaults=None, table_metadata_ref=None, layout_interiors=None,
                 default_scene_edit_assets=None, scene_reference_catalog=None, prefer_edge_clearance=False):
        self.assets, self.seed = assets, seed
        self.prefer_edge_clearance = prefer_edge_clearance
        self.layout = layout or SceneLayoutPolicy()
        self.aliases, self.category_aliases = aliases or {}, category_aliases or {}
        self.motion_policy = MotionPolicy()
        self.scale_policy = scale_policy or SceneScalePolicy()
        self.scale_defaults, self.table_metadata_ref = scale_defaults, table_metadata_ref
        self.default_scene_edit_assets = dict(default_scene_edit_assets or {})
        self.layout_interiors = (layout_interiors if isinstance(layout_interiors, SceneLayoutGeometryRegistry)
                                 else SceneLayoutGeometryRegistry(layout_interiors))
        self.reference_resolver = SceneReferenceResolver(scene_reference_catalog,
                                                         table_metadata_ref=table_metadata_ref)
        self.selector = SceneObjectSelector(aliases=self.aliases, category_aliases=self.category_aliases, assets=self.assets,
            scene_reference_catalog=self.reference_resolver.catalog, table_metadata_ref=self.table_metadata_ref)
        self.scale_table_transform = None

    def edit(self, intent, scene, **kwargs):
        return self.edit_result(intent, scene, **kwargs).patch

    def layout_result(self, spec, plan, scene, *, defaults=None,
                      seen_scene_object_ids=None, next_scene_object_id=None, instance_ids=None):
        """Resolve a private candidate; the session owns atomic publication."""
        from .layout_resolver import LayoutResolver
        return LayoutResolver(editor=self).resolve_candidate(
            spec, plan, scene, defaults=defaults,
            seen_scene_object_ids=seen_scene_object_ids,
            next_scene_object_id=next_scene_object_id, instance_ids=instance_ids)

    @timed("scene.edit", component="brain.scene")
    def edit_result(self, intent, scene, *, dialogue=None, defaults=None, bindings_override=None,
                    seen_scene_object_ids=None, next_scene_object_id=None):
        if not isinstance(intent, SceneEditPlan):
            raise ValueError("scene_edit_plan_required")
        if intent.scene_basis != "current":
            raise ValueError("original_scene_requires_session_routing")
        options = dict(dialogue=dialogue, defaults=defaults, bindings_override=bindings_override,
                       seen_scene_object_ids=seen_scene_object_ids, next_scene_object_id=next_scene_object_id)
        if not any(op.operation == "add" for op in intent.operations):
            return self._edit_preview(intent, scene, search=None, **options)
        # Bounded alternative prefixes per tier keep dense or impossible groups finite.
        adjustable = any(op.operation == "add" and not op.placement_offset and op.placement_hint != "touching"
                         and op.relation in (None, "on", "near", "left_of", "right_of", "front_of", "behind")
                         for op in intent.operations)
        for clearance in (self._GAPS if adjustable else (0.,)):
            search = AddPlacementSearch(clearance)
            for attempt in range(32):
                try:
                    return self._edit_preview(intent, scene, search=search, **options)
                except PlacementExhausted:
                    if attempt < 31 and search.advance():
                        continue
                    if clearance == 0:
                        raise
                    break

    def _edit_preview(self, intent, scene, *, search, dialogue, defaults, bindings_override,
                      seen_scene_object_ids, next_scene_object_id):
        preview = SceneManager(scene, seen_scene_object_ids=seen_scene_object_ids,
                               next_scene_object_id=next_scene_object_id)
        selector = self.selector
        bindings = dict(bindings_override or {})
        resolved_ids = {}  # Evidence only. Never override selectors while applying a patch.
        selected_targets = {}
        all_operations = []
        assumptions = []
        asset_choices = {choice.entity_id: choice.asset_key for choice in intent.asset_choices}
        for edit in intent.operations:
            if edit.operation == "update_properties":
                if set(edit.properties) != {"color"}:
                    raise ValueError("scene_edit_property_unsupported: only color is supported")
                ColorResolver.resolve(edit.properties["color"])
            elif edit.properties and not (edit.operation == "add" and set(edit.properties) == {"color"}):
                raise ValueError("scene_edit_properties_unsupported: shared Scene has no arbitrary properties")
            current = preview.scene
            reference = None
            if edit.reference is not None:
                entity_ids = {entity.entity_id for entity in intent.entities}
                if edit.reference in selected_targets:
                    references = [SceneIndex(current).object(i) for i in selected_targets[edit.reference]]
                elif edit.reference in entity_ids:
                    references = selector.resolve(edit.reference, intent.entities, intent.relations,
                                                  current, dialogue, bindings)
                else:
                    resolved = self.reference_resolver.resolve(
                        edit.reference, entities=intent.entities, scene=current,
                        default_surface_id=defaults.table_object_id if defaults is not None else None,
                        scene_basis=intent.scene_basis,
                    )
                    if resolved.object_id is None:
                        raise ValueError("scene_reference_unresolved: " + edit.reference)
                    references = [SceneIndex(current).object(resolved.object_id)]
                if len(references) != 1:
                    raise ValueError("scene_edit_reference_ambiguous")
                reference = references[0]
                resolved_ids[edit.reference] = [reference.object_id_in_scene]
            entity = next(item for item in intent.entities if item.entity_id == edit.target)
            if edit.operation == "add":
                if "color" in edit.properties:
                    color = edit.properties["color"]
                    resolved_color = ColorResolver.resolve(color)
                    if entity.color is not None and ColorResolver.resolve(entity.color) != resolved_color:
                        raise ValueError("scene_edit_color_conflict")
                    entity = entity.model_copy(update={"color": color})
                operations, add_assumptions = self._add(edit, entity, current, preview.next_scene_object_id, reference, defaults,
                                                        asset_key=asset_choices.get(entity.entity_id), search=search)
                assumptions.extend(add_assumptions)
            else:
                target_entity = next(item for item in intent.entities if item.entity_id == edit.target)
                allow_partial = (
                    edit.operation in {"remove", "replace", "update_properties", "update", "scale", "orient"}
                    and target_entity.quantity_mode == "all"
                    and target_entity.select_count_from_candidates
                    and not target_entity.all_available
                )
                matches = ([SceneIndex(current).object(i) for i in selected_targets[edit.target]]
                           if edit.target in selected_targets else
                           selector.resolve(edit.target, intent.entities, intent.relations, current, dialogue, bindings,
                                            allow_partial=allow_partial))
                selected_targets[edit.target] = [obj.object_id_in_scene for obj in matches]
                resolved_ids[edit.target] = selected_targets[edit.target]
                if edit.operation == "replace":
                    replacement = next(e for e in intent.entities if e.entity_id == edit.replacement_entity)
                    operations = self._replace(matches, replacement, current, preview.next_scene_object_id,
                                               asset_key=asset_choices.get(replacement.entity_id))
                else:
                    operations = self._modify(edit, matches, reference, current, defaults=defaults)
            patch = ScenePatch(scene_id=current.scene_id, base_scene_version=current.scene_version, operations=operations)
            candidate = SceneManager(current, seen_scene_object_ids=preview.seen_scene_object_ids,
                                     next_scene_object_id=preview.next_scene_object_id).apply_patch(patch)
            affected = {op.object_id_in_scene for op in operations if op.action == "add_object"
                        or op.action == "upsert_component" and op.component.component_type == "Transform"}
            facts = self._facts(defaults)
            for identifier in affected:
                index = SceneIndex(candidate)
                obj = index.object(identifier)
                if edit.operation in {"translate", "rotate", "orient", "move_relative", "update"}:
                    self._validate_transform_bounds(identifier, current, candidate, defaults)
                ignore = {reference.object_id_in_scene} if edit.relation == "inside" and reference is not None else set()
                if self._overlaps(obj, candidate, ignore_ids=ignore):
                    raise ValueError("scene_edit_transform_collision")
                semantic = index.semantic(identifier)
                if semantic is None:
                    continue
                support = facts.infer_support(obj, candidate)
                if reference is not None and edit.relation in {"on", "inside"}:
                    entry = self._layout_entry(reference, candidate)
                    if edit.relation == "inside" and entry is not None and entry.verified:
                        support = reference.object_id_in_scene
                    elif edit.relation == "on" and entry is not None and entry.verified and entry.supports_on_top:
                        support = reference.object_id_in_scene
                if edit.operation == "scale":
                    previous_semantic = SceneIndex(current).semantic(identifier)
                    if previous_semantic is None or previous_semantic.support is None:
                        support = None
                    elif support != previous_semantic.support:
                        raise ValueError("scene_scale_support_invalid")
                if edit.operation == "add" and (reference is None or edit.relation in {"left_of", "right_of", "front_of", "behind", "near", "on", "inside"}) and support is None:
                    raise ValueError("scene_edit_support_unknown")
                operations.append(ScenePatchOperation(action="upsert_component", object_id_in_scene=identifier,
                    component=SceneComponent(component_type="Semantic",
                        properties={**semantic.model_dump(mode="json"), "support": support})))
            patch = ScenePatch(scene_id=current.scene_id, base_scene_version=current.scene_version, operations=operations)
            preview.apply_patch(patch)
            if edit.operation == "add":
                bindings[edit.target] = [op.object_id_in_scene for op in operations if op.action == "add_object"]
                selected_targets[edit.target] = bindings[edit.target]
            elif edit.operation == "replace":
                bindings[edit.replacement_entity] = [op.object_id_in_scene for op in operations if op.action == "add_object"]
                selected_targets[edit.replacement_entity] = bindings[edit.replacement_entity]
                selected_targets[edit.target] = []
            all_operations.extend(operations)
        result = ScenePatch(scene_id=scene.scene_id, base_scene_version=scene.scene_version, operations=all_operations)
        SceneManager(scene, seen_scene_object_ids=seen_scene_object_ids,
                     next_scene_object_id=next_scene_object_id).apply_patch(result)
        created = list(dict.fromkeys(op.object_id_in_scene for op in all_operations if op.action == "add_object"))
        deleted = list(dict.fromkeys(op.object_id_in_scene for op in all_operations if op.action == "remove_object"))
        focus = created or list(dict.fromkeys(op.object_id_in_scene for op in all_operations
                                   if op.action != "remove_object" and op.object_id_in_scene not in deleted))
        return SceneEditResult(result, focus, created, deleted,
                               {key: [i for i in ids if i not in deleted] for key, ids in (bindings | resolved_ids).items()},
                               list(dict.fromkeys(assumptions)))

    def _facts(self, defaults=None):
        return SpatialFactResolver(self.assets, support_contact_tolerance_m=defaults.support_contact_tolerance_m if defaults else .001)

    def _default_surface_id(self, scene, defaults):
        """Resolve the configured work surface in the *current* scene.

        Browser scene synchronization is allowed to allocate new object IDs for
        platform objects.  ``LayoutDefaults.table_object_id`` is therefore only
        a bootstrap hint, never a durable identity.  Prefer the configured
        metadata reference and fall back to an unambiguous table-like Semantic
        object.  We deliberately refuse to guess when there are several
        candidates.
        """
        if defaults is None:
            raise ValueError("scene_edit_default_surface_missing")
        index = SceneIndex(scene)

        def is_table(identifier):
            # A configured tabletop binding is a typed OLS model identity in
            # imported/live scenes.  Keep the historical ``type``-omitted
            # bootstrap fixture form compatible; it is generated by Brain
            # itself and cannot be confused with an uploaded object here.
            metadata_type = index.metadata_type(identifier)
            if metadata_type == "robot":
                return False
            if self.table_metadata_ref is not None:
                return (metadata_type in {None, "model"}
                        and index.metadata_ref(identifier) == self.table_metadata_ref)
            semantic = index.semantic(identifier)
            if semantic is None:
                return False
            name = (semantic.semantic_name or "").casefold().replace("-", "_")
            return semantic.category == "surface" and name in {"table", "work_table", "桌子", "工作台"}

        try:
            configured = defaults.table_object_id
            if is_table(configured):
                return configured
        except LookupError:
            pass

        candidates = [obj.object_id_in_scene for obj in scene.objects if is_table(obj.object_id_in_scene)]
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise ValueError("scene_edit_default_surface_missing")
        raise ValueError("scene_edit_default_surface_ambiguous")

    def _is_default_surface(self, scene, identifier, defaults):
        try:
            return self._default_surface_id(scene, defaults) == identifier
        except ValueError:
            return False

    def _scene_edit_workspace(self, scene, support_id, defaults):
        """Return the envelope for tabletop editing, never robot execution.

        The configured ``workspace_min/max`` describes the robot/bootstrap
        reachability envelope and is intentionally narrow on the UR5e
        template.  Scene edits, however, are validated against the verified
        support surface.  An explicit scene-edit envelope may override that
        derived AABB; otherwise the support model's world AABB is the
        conservative editing domain.  The final footprint/support checks are
        still authoritative, so this helper never makes an arbitrary surface
        editable when its geometry is unavailable.
        """
        if defaults is None or support_id is None:
            return None
        if (defaults.scene_edit_workspace_min is not None
                and defaults.scene_edit_workspace_max is not None
                and self._is_default_surface(scene, support_id, defaults)):
            return defaults.scene_edit_workspace_min, defaults.scene_edit_workspace_max
        # Small unit fixtures historically used a symbolic ``table`` metadata
        # ref and intentionally exercised the robot workspace bounds.  Keep
        # that compatibility path; deployed OLS refs are namespaced
        # ``$LIBRARY_SERVER/<id>`` and use the verified support AABB below.
        if (defaults.scene_edit_workspace_min is None
                and self.table_metadata_ref is not None
                and not str(self.table_metadata_ref).startswith("$LIBRARY_SERVER/")):
            return defaults.workspace_min, defaults.workspace_max
        try:
            index = SceneIndex(scene)
            support = index.object(support_id)
            bounds = world_bounds(self._facts(defaults).asset(support, scene),
                                  world_transform(scene, support_id))
            return ((bounds[0][0], bounds[0][1]), (bounds[1][0], bounds[1][1]))
        except (LookupError, ValueError, TypeError):
            # For non-table support objects retain the historical robot
            # envelope only when no verified support bounds are available.
            return defaults.workspace_min, defaults.workspace_max

    def _validate_transform_bounds(self, identifier, before, candidate, defaults):
        """Keep supported model edits within proven support/workspace bounds.

        Do not attach unsupported objects to the default table, or impose the
        template's world coordinates on an unrelated uploaded workbench.
        """
        old_index, index = SceneIndex(before), SceneIndex(candidate)
        semantic = old_index.semantic(identifier)
        if semantic is None or semantic.support is None:
            return
        support_id = semantic.support
        facts = self._facts(defaults)
        if facts.infer_support(old_index.object(identifier), before) != support_id:
            raise ValueError("scene_edit_support_invalid")
        obj, support = index.object(identifier), index.object(support_id)
        # Resolve required geometry explicitly: missing bounds are not evidence
        # that the edit is safe. In particular infer_support(None) is not enough.
        bounds = world_bounds(facts.asset(obj, candidate), world_transform(candidate, identifier))
        if not facts.footprint_contains(obj, support, candidate):
            raise ValueError("scene_edit_support_footprint_exceeded")
        configured = defaults or self.scale_defaults
        if (configured is not None and self._is_default_surface(candidate, support_id, configured)
                and self.table_metadata_ref is not None
                and index.metadata_ref(support_id) == self.table_metadata_ref
                and index.metadata_type(support_id) != "robot"
                and (self.scale_table_transform is None
                     or world_transform(candidate, support_id) == self.scale_table_transform)):
            edit_workspace = self._scene_edit_workspace(candidate, support_id, configured)
            if edit_workspace is not None and any(
                    bounds[0][i] < edit_workspace[0][i] - 1e-9
                    or bounds[1][i] > edit_workspace[1][i] + 1e-9 for i in (0, 1)):
                raise ValueError("scene_edit_workspace_exceeded")

    def _replace(self, matches, entity, scene, next_id, *, asset_key=None, resolved_model=None):
        model = resolved_model if resolved_model is not None else AssetResolver(
            self.assets, aliases=self.aliases, category_aliases=self.category_aliases).resolve(
                entity, asset_key=asset_key, allow_color_override=True).model
        if getattr(model, "asset_type", None) == "robot":
            raise ValueError("scene_replace_robot_unsupported")
        index, facts = SceneIndex(scene), self._facts(self.scale_defaults)
        operations = []
        for offset, old in enumerate(matches):
            old_id, identifier = old.object_id_in_scene, next_id + offset
            if index.robot_driver(old_id) or index.component(old_id, "RobotAttachment") or index.metadata_type(old_id) == "robot":
                raise ValueError("scene_replace_robot_unsupported")
            for other in scene.objects:
                if other.object_id_in_scene == old_id:
                    continue
                semantic = index.semantic(other.object_id_in_scene)
                if index.transform(other.object_id_in_scene).parent == old_id or semantic and semantic.support == old_id:
                    raise ValueError("scene_replace_dependent_object_unsupported")
            # Resolve old geometry too: absence is not evidence of a safe edit.
            world_bounds(facts.asset(old, scene), world_transform(scene, old_id))
            original = index.transform(old_id)
            semantic = index.semantic(old_id)
            support_id = semantic.support if semantic else None
            if support_id is not None and facts.infer_support(old, scene) != support_id:
                raise ValueError("scene_replace_support_invalid")
            obj = make_object(identifier, model.semantic_name, model.metadata_ref, original.position,
                category=model.category or entity.category, support=support_id,
                force_override_color=ColorResolver.resolve(entity.color) if entity.color else None,
                asset_type=model.asset_type if getattr(self.assets, "supports_features", False) else None)
            transform = next(c for c in obj.components if c.component_type == "Transform")
            transform.properties.update(quaternion_xyzw=list(original.quaternion_xyzw), parent=original.parent)
            candidate = scene.model_copy(update={"objects": [o for o in scene.objects if o.object_id_in_scene != old_id] + [obj]})
            world = world_transform(candidate, identifier)
            bounds = world_bounds(model, world)
            if support_id is not None:
                support = index.object(support_id)
                fitted = fit_support(model, world_transform(candidate, identifier),
                                     facts.asset(support, scene), world_transform(scene, support_id))
                transform.properties.update(local_from_world(candidate, identifier, fitted).model_dump(mode="json"))
                if not facts.footprint_contains(obj, support, candidate) or facts.infer_support(obj, candidate) != support_id:
                    raise ValueError("scene_replace_support_footprint_invalid")
                defaults = self.scale_defaults
                if (defaults is not None and self._is_default_surface(scene, support_id, defaults)
                        and self.table_metadata_ref is not None and index.metadata_ref(support_id) == self.table_metadata_ref
                        and index.metadata_type(support_id) != "robot"
                        and (self.scale_table_transform is None or world_transform(scene, support_id) == self.scale_table_transform)):
                    bounds = world_bounds(model, world_transform(candidate, identifier))
                    edit_workspace = self._scene_edit_workspace(candidate, support_id, defaults)
                    if edit_workspace is not None and any(
                            bounds[0][i] < edit_workspace[0][i]
                            or bounds[1][i] > edit_workspace[1][i] for i in (0, 1)):
                        raise ValueError("scene_replace_workspace_exceeded")
            operations.extend([ScenePatchOperation(action="remove_object", object_id_in_scene=old_id),
                               ScenePatchOperation(action="add_object", object_id_in_scene=identifier, object=obj)])
        return operations

    _SURFACE_DIRECTION = {"left_of": "left_half", "right_of": "right_half",
                          "front_of": "front_half", "behind": "back_half"}

    def _surface_moves(self, edit, surface, scene, model, pose, defaults, *, group=False):
        oid = surface.object_id_in_scene
        workspace = self._scene_edit_workspace(scene, oid, defaults or self.scale_defaults)
        return self.layout.surface_candidates(
            world_transform(scene, oid), self._facts().asset(surface, scene), model, pose,
            region=self._SURFACE_DIRECTION.get(edit.relation, edit.placement_region),
            center_only=edit.placement_hint == "center", require_full_region=group,
            workspace_min=workspace[0] if workspace else None,
            workspace_max=workspace[1] if workspace else None)

    def _modify(self, edit, matches, reference, scene, *, defaults=None):
        if (edit.operation in {"move_relative", "update"} and reference is not None and edit.relation
                and any(obj.object_id_in_scene == reference.object_id_in_scene for obj in matches)):
            # Distinct role IDs can still resolve to the very same instance.
            # Never use its old pose to silently turn that into a translation.
            raise ValueError(f"grounding_binding_invalid: self_placement object={reference.object_id_in_scene}")
        if (len(matches) > 1 and edit.operation in {"move_relative", "update"} and reference is not None
                and edit.relation in {"left_of", "right_of", "front_of", "behind", "near", "on"}):
            surface = self._facts().is_surface(reference, scene)
            if ((surface and edit.relation != "near" and not edit.placement_offset)
                    or (not surface and edit.relation != "on")):
                return self._move_group_relative(edit, matches, reference, scene, defaults=defaults)
        operations = []
        facts = self._facts()
        for obj in matches:
            identifier = obj.object_id_in_scene
            if edit.operation == "update_properties":
                renderer = SceneIndex(scene).component(identifier, "MeshRenderer")
                properties = dict(renderer.properties) if renderer else {}
                properties["forceOverrideColor"] = ColorResolver.resolve(edit.properties["color"])
                operations.append(ScenePatchOperation(action="upsert_component", object_id_in_scene=identifier,
                    component=SceneComponent(component_type="MeshRenderer", properties=properties)))
                continue
            if edit.operation == "scale":
                operations.append(self._scale(edit, obj, scene))
                continue
            if edit.operation == "remove":
                operations.append(ScenePatchOperation(action="remove_object", object_id_in_scene=identifier))
                continue
            world = world_transform(scene, identifier)
            if edit.operation == "translate":
                distance = edit.distance_m
                if distance is None:
                    if edit.motion_scale is None:
                        raise ValueError("scene_edit_motion_distance_missing")
                    model = facts.asset(obj, scene)
                    axis = {"left": 0, "right": 0, "front": 1, "back": 1, "up": 2, "down": 2}[edit.direction]
                    distance = model.dimensions_m[axis] * world.scale[axis] * self.motion_policy.scale_factor(edit.motion_scale)
                moved = translate(world, edit.direction, distance, edit.coordinate_frame)
            elif edit.operation == "rotate":
                moved = rotate(world, edit.axis, edit.angle_deg, edit.coordinate_frame)
            elif edit.operation == "orient":
                index = SceneIndex(scene)
                if index.robot_driver(identifier) or index.component(identifier, "RobotAttachment"):
                    raise ValueError("scene_edit_posture_robot_unsupported")
                for other in scene.objects:
                    other_id = other.object_id_in_scene
                    if other_id == identifier:
                        continue
                    other_semantic = index.semantic(other_id)
                    if (index.transform(other_id).parent == identifier
                            or other_semantic and other_semantic.support == identifier):
                        raise ValueError("scene_edit_posture_dependent_object_unsupported")
                semantic = index.semantic(identifier)
                if semantic is None or semantic.support is None:
                    raise ValueError("scene_edit_support_unknown")
                support = index.object(semantic.support)
                if not facts.is_surface(support, scene) or facts.infer_support(obj, scene) != semantic.support:
                    raise ValueError("scene_edit_support_invalid")
                model = facts.asset(obj, scene)
                pose = posture_transform(model, world, edit.posture)
                fitted_any = False
                for yaw in (0, 90, 180, 270):
                    try:
                        moved = fit_support(model, rotate(pose, "z", yaw),
                                            facts.asset(support, scene), world_transform(scene, semantic.support))
                    except ValueError as exc:
                        if str(exc) == "scene_edit_support_footprint_exceeded":
                            continue
                        raise
                    fitted_any = True
                    trial = scene.model_copy(deep=True)
                    trial_obj = SceneIndex(trial).object(identifier)
                    SceneIndex(trial).component(identifier, "Transform").properties.update(
                        local_from_world(scene, identifier, moved).model_dump(mode="json"))
                    if not self._overlaps(trial_obj, trial):
                        break
                else:
                    raise ValueError("scene_edit_transform_collision" if fitted_any
                                     else "scene_edit_support_footprint_exceeded")
            elif edit.operation in {"move_relative", "update"} and reference is not None:
                moved = self._choose_relative_transform(edit, obj, reference, scene, world, defaults=defaults)
            else:
                raise ValueError("scene_edit_update_missing")
            local = local_from_world(scene, identifier, moved)
            operations.append(ScenePatchOperation(action="upsert_component", object_id_in_scene=identifier,
                component=SceneComponent(component_type="Transform", properties=local.model_dump(mode="json"))))
        return operations

    def _relative_moves(self, edit, reference, reference_model, model, pose, scene):
        if edit.placement_offset:
            offset = edit.placement_offset
            yield edit_landing(edit.relation, offset, reference_model, reference, model, pose,
                               base_pose(scene) if offset.frame == "robot_base" else None)
            return
        if self.prefer_edge_clearance and edit.relation in {"near", "left_of", "right_of", "front_of", "behind"}:
            for gap in self._GAPS:
                layout = replace(self.layout, clearance_m=gap)
                yield from layout.relative_candidates(edit.relation, reference, reference_model, model, pose)
            if edit.relation != "near":
                return
        if edit.relation == "near":
            yield from self.layout.near_candidates(reference, reference_model, model, pose)
        else:
            yield from self.layout.relative_candidates(edit.relation, reference, reference_model, model, pose)

    def _move_group_relative(self, edit, matches, reference, scene, *, defaults=None):
        """Move a selected set rigidly, rather than stacking every member at one point."""
        from ..contracts.asset_library import AssetGeometry
        facts, index = self._facts(), SceneIndex(scene)
        ids = {obj.object_id_in_scene for obj in matches}
        if reference.object_id_in_scene in ids:
            raise ValueError("scene_edit_reference_self")
        if any(index.transform(i).parent in ids for i in ids):
            raise ValueError("scene_edit_nested_group_unsupported")
        poses = {obj.object_id_in_scene: world_transform(scene, obj.object_id_in_scene) for obj in matches}
        boxes = [world_bounds(facts.asset(obj, scene), poses[obj.object_id_in_scene]) for obj in matches]
        low = [min(box[0][axis] for box in boxes) for axis in range(3)]
        high = [max(box[1][axis] for box in boxes) for axis in range(3)]
        center = [(low[a] + high[a]) / 2 for a in range(3)]
        group = AssetGeometry(dimensions_m=tuple(high[a] - low[a] for a in range(3)),
            local_aabb_min_m=tuple(low[a] - center[a] for a in range(3)),
            local_aabb_max_m=tuple(high[a] - center[a] for a in range(3)))
        group_pose = WorldTransform(tuple(center), ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.)))
        ref_pose = world_transform(scene, reference.object_id_in_scene)
        ref_asset = facts.asset(reference, scene)
        surface = facts.is_surface(reference, scene)
        if surface:
            candidates = self._surface_moves(edit, reference, scene, group, group_pose, defaults, group=True)
        else:
            candidates = self._relative_moves(edit, ref_pose, ref_asset, group, group_pose, scene)
        for candidate in candidates:
            delta = [candidate.position[a] - center[a] for a in range(3)]
            operations = []
            for identifier, pose in poses.items():
                moved = WorldTransform(tuple(pose.position[a] + delta[a] for a in range(3)), pose.linear)
                if surface:
                    moved = facts.support_transform(facts.asset(index.object(identifier), scene), reference, scene,
                                                    x=moved.position[0], y=moved.position[1], existing=moved)
                operations.append(ScenePatchOperation(action="upsert_component", object_id_in_scene=identifier,
                    component=SceneComponent(component_type="Transform",
                        properties=local_from_world(scene, identifier, moved).model_dump(mode="json"))))
            preview = SceneManager(scene).apply_patch(ScenePatch(scene_id=scene.scene_id,
                base_scene_version=scene.scene_version, operations=operations))
            try:
                for identifier in ids:
                    self._validate_transform_bounds(identifier, scene, preview, defaults or self.scale_defaults)
                    if self._overlaps(SceneIndex(preview).object(identifier), preview):
                        raise ValueError("scene_edit_transform_collision")
            except ValueError as exc:
                if str(exc) not in {"scene_edit_workspace_exceeded", "scene_edit_support_footprint_exceeded",
                                    "scene_edit_support_invalid", "scene_edit_transform_collision"}:
                    raise
                continue
            return operations
        if edit.placement_offset or edit.placement_hint == "center":
            raise ValueError("scene_edit_layout_collision")
        return self._pack_relative_members(edit, matches, reference, scene, defaults=defaults)

    def _pack_relative_members(self, edit, matches, reference, scene, *, defaults=None):
        """Fit a collection in the requested region when its old spread won't fit.

        Uses the same size-aware surface candidates as single-object editing.
        Unplaced members are not obstacles at their obsolete positions; every
        final member is still checked against every other final member.
        """
        facts, index = self._facts(), SceneIndex(scene)
        identifiers = {obj.object_id_in_scene for obj in matches}
        if any(index.transform(i).parent in identifiers for i in identifiers):
            raise ValueError("scene_edit_nested_group_unsupported")
        supports = {facts.infer_support(obj, scene) for obj in matches}
        if None in supports or len(supports) != 1:
            raise ValueError("scene_edit_support_unknown")
        support_id = next(iter(supports))
        support = index.object(support_id)
        surface_reference = facts.is_surface(reference, scene)
        if (surface_reference and reference.object_id_in_scene != support_id
                or not surface_reference and facts.infer_support(reference, scene) != support_id):
            raise ValueError("scene_edit_support_unknown")
        support_pose, support_asset = world_transform(scene, support_id), facts.asset(support, scene)
        ref_pose, ref_asset = world_transform(scene, reference.object_id_in_scene), facts.asset(reference, scene)
        ref_low, ref_high = world_bounds(ref_asset, ref_pose)
        table_low, table_high = world_bounds(support_asset, support_pose)
        preview, operations, remaining = scene, [], set(identifiers)
        for original in matches:
            oid = original.object_id_in_scene
            pose, asset = world_transform(scene, oid), facts.asset(original, scene)
            gap = self.layout.adaptive_clearance(asset, pose, ref_asset, ref_pose)
            low, high = list(table_low[:2]), list(table_high[:2])
            if surface_reference:
                candidates = self._surface_moves(edit, reference, scene, asset, pose, defaults, group=True)
            elif edit.relation in self._SURFACE_DIRECTION:
                axis = 0 if edit.relation in {"left_of", "right_of"} else 1
                positive = edit.relation in {"right_of", "front_of"}
                if positive:
                    low[axis] = max(low[axis], ref_high[axis] + gap)
                else:
                    high[axis] = min(high[axis], ref_low[axis] - gap)
                candidates = self.layout.surface_candidates(support_pose, support_asset, asset, pose,
                    workspace_min=low, workspace_max=high)
            else:
                candidates = self.layout.near_candidates(ref_pose, ref_asset, asset, pose)
            remaining.remove(oid)
            for moved in candidates:
                op = ScenePatchOperation(action="upsert_component", object_id_in_scene=oid,
                    component=SceneComponent(component_type="Transform",
                        properties=local_from_world(preview, oid, moved).model_dump(mode="json")))
                trial = SceneManager(preview).apply_patch(ScenePatch(scene_id=scene.scene_id,
                    base_scene_version=preview.scene_version, operations=[op]))
                try:
                    self._validate_transform_bounds(oid, scene, trial, defaults or self.scale_defaults)
                except ValueError as exc:
                    if str(exc) not in {"scene_edit_workspace_exceeded", "scene_edit_support_footprint_exceeded"}:
                        raise
                    continue
                if not self._overlaps(SceneIndex(trial).object(oid), trial, ignore_ids=remaining):
                    preview = trial
                    operations.append(op)
                    break
            else:
                raise ValueError("scene_edit_layout_collision")
        return operations

    def _layout_entry(self, obj, scene):
        index = SceneIndex(scene)
        return self.layout_interiors.get(index.metadata_ref(obj.object_id_in_scene),
                                         index.metadata_type(obj.object_id_in_scene))

    def _choose_relative_transform(self, edit, obj, reference, scene, current_world, *, defaults=None):
        """Choose a deterministic, collision-checked relative transform."""
        relation = edit.relation
        relation = getattr(relation, "value", relation)
        facts, index = self._facts(), SceneIndex(scene)
        reference_world = world_transform(scene, reference.object_id_in_scene)
        reference_model, object_model = facts.asset(reference, scene), facts.asset(obj, scene)
        if not edit.placement_offset and (relation == "on" or
                relation in self._SURFACE_DIRECTION and facts.is_surface(reference, scene)):
            entry = self._layout_entry(reference, scene)
            if not facts.is_surface(reference, scene) and not (entry and entry.verified and entry.supports_on_top):
                raise ValueError("scene_edit_on_reference_not_support")
            candidates = self._surface_moves(edit, reference, scene, object_model, current_world, defaults)
        elif edit.placement_offset or relation in {"left_of", "right_of", "front_of", "behind", "above", "below", "near"}:
            candidates = self._relative_moves(edit, reference_world, reference_model, object_model, current_world, scene)
        elif relation == "inside":
            entry = self._layout_entry(reference, scene)
            if entry is None or not entry.verified:
                raise ValueError("scene_edit_inside_geometry_missing")
            candidates = self.layout.inside_candidates(reference_world, object_model, current_world, entry)
        else:
            raise ValueError("unsupported_scene_layout_relation: " + str(relation))

        old_semantic = index.semantic(obj.object_id_in_scene)
        support_id = old_semantic.support if old_semantic else None
        # A simulated object may settle on a convex hull while its rotated
        # OLS bounding box straddles the tabletop. For a new planar landing
        # beside another supported object, fit the *new* box to that plane.
        # Do not mutate the measured input or loosen contact checks. Aerial,
        # elevated, explicitly parented and below-surface objects are not
        # evidence of a table placement.
        refit = None
        if (support_id is None and old_semantic is not None
                and relation in {"near", "left_of", "right_of", "front_of", "behind"}
                and index.transform(obj.object_id_in_scene).parent is None
                and not facts.is_surface(reference, scene)):
            plane = facts.infer_support(reference, scene)
            if plane is not None:
                surface = index.object(plane)
                upper = world_bounds(facts.asset(surface, scene), world_transform(scene, plane))[1][2]
                low, high = world_bounds(object_model, current_world)
                if (low[2] < upper - facts.tolerance and (low[2] + high[2]) / 2 > upper
                        and facts.footprint_contains(obj, surface, scene)):
                    support_id, refit = plane, surface
        ranked = (self.prefer_edge_clearance and relation in {"near", "left_of", "right_of", "front_of", "behind"}
                  and not facts.is_surface(reference, scene) and old_semantic and old_semantic.support is not None)
        rejected = Counter()
        contacts = set()
        for candidate_world in candidates:
            if refit is not None:
                candidate_world = facts.support_transform(object_model, refit, scene,
                    x=candidate_world.position[0], y=candidate_world.position[1], existing=candidate_world)
            local = local_from_world(scene, obj.object_id_in_scene, candidate_world)
            transform_component = index.component(obj.object_id_in_scene, "Transform")
            properties = dict(transform_component.properties)
            properties.update(local.model_dump(mode="json"))
            changed = obj.model_copy(update={"components": [
                SceneComponent(component_type="Transform", properties=properties)
                if component.component_type == "Transform" else component
                for component in obj.components
            ]})
            candidate_scene = scene.model_copy(update={"objects": [
                changed if item.object_id_in_scene == obj.object_id_in_scene else item
                for item in scene.objects
            ]})
            if relation == "inside":
                entry = self._layout_entry(reference, scene)
                if not self.layout.contained_interior(object_model, candidate_world, reference_world, entry):
                    rejected["scene_edit_inside_boundary_invalid"] += 1
                    continue
            if relation == "on":
                entry = self._layout_entry(reference, scene)
                if (facts.is_surface(reference, scene) or (entry and entry.verified and entry.supports_on_top)) \
                        and not facts.footprint_contains(changed, reference, candidate_scene):
                    rejected["scene_edit_support_footprint_exceeded"] += 1
                    continue
            if ranked:
                try:
                    self._validate_transform_bounds(obj.object_id_in_scene, scene, candidate_scene, defaults)
                except ValueError as exc:
                    if str(exc) not in {"scene_edit_workspace_exceeded", "scene_edit_support_footprint_exceeded"}:
                        raise
                    rejected[str(exc)] += 1
                    continue
            elif support_id is not None and relation != "inside":
                try:
                    if facts.infer_support(changed, candidate_scene) != support_id:
                        rejected["scene_edit_support_invalid"] += 1
                        continue
                except (ValueError, LookupError):
                    rejected["scene_edit_support_invalid"] += 1
                    continue
            conflicts = self._overlap_ids(changed, candidate_scene)
            if conflicts:
                contacts.update(conflicts)
                rejected["scene_edit_layout_collision"] += 1
                continue
            return candidate_world
        fallback = "scene_edit_inside_boundary_invalid" if relation == "inside" else "scene_edit_layout_collision"
        if not self.prefer_edge_clearance:
            raise ValueError(fallback)
        code = next(iter(rejected)) if len(rejected) == 1 else fallback
        raise BrainError(code, "scene.move", "No candidate satisfied the requested placement",
                         category="geometry_layout", object_id=obj.object_id_in_scene,
                         reference_id=reference.object_id_in_scene, relation=relation,
                         candidate_attempts=sum(rejected.values()), rejected_by_reason=dict(rejected),
                         conflict_object_ids=sorted(contacts), geometry_source="world_aabb")

    def _scale(self, edit, obj, scene):
        index, facts = SceneIndex(scene), self._facts(self.scale_defaults)
        identifier = obj.object_id_in_scene
        asset = facts.asset(obj, scene)
        if asset.asset_type == "robot" or index.robot_driver(identifier) or index.component(identifier, "RobotAttachment"):
            raise ValueError("scene_scale_target_unsupported: robot or attachment")
        for other in scene.objects:
            if other.object_id_in_scene == identifier:
                continue
            transform = index.transform(other.object_id_in_scene)
            semantic = index.semantic(other.object_id_in_scene)
            if (transform and transform.parent == identifier) or (semantic and semantic.support == identifier):
                raise ValueError("scene_scale_target_unsupported: has children or supported objects")
        original = index.transform(identifier)
        new_scale = self.scale_policy.calculate(original.scale, edit, asset)
        # Copy raw properties to preserve quaternion rounding and parent exactly.
        properties = dict(index.component(identifier, "Transform").properties)
        properties["scale"] = list(new_scale)
        def preview():
            updated = obj.model_copy(update={"components": [
                SceneComponent(component_type="Transform", properties=properties) if c.component_type == "Transform" else c
                for c in obj.components]})
            return scene.model_copy(update={"objects": [updated if o.object_id_in_scene == identifier else o for o in scene.objects]})
        candidate = preview()
        before_world = world_transform(scene, identifier)
        box = world_bounds(asset, world_transform(candidate, identifier))
        semantic = index.semantic(identifier)
        support_id = semantic.support if semantic else None
        if support_id is not None:
            support = index.object(support_id)
            if facts.infer_support(obj, scene) != support_id:
                raise ValueError("scene_scale_support_invalid")
            top = world_bounds(facts.asset(support, scene), world_transform(scene, support_id))[1][2]
            moved = WorldTransform((before_world.position[0], before_world.position[1],
                                    before_world.position[2] + top - box[0][2]), before_world.linear)
            # Convert position using the original linear transform, avoiding a
            # needless decomposition of the newly scaled/sheared world matrix.
            local = local_from_world(scene, identifier, moved)
            properties["position"] = list(local.position)
            candidate = preview()
            if not facts.footprint_contains(index.object(identifier), support, candidate):
                raise ValueError("scene_scale_support_footprint_exceeded")
            defaults = self.scale_defaults
            if (defaults is not None and support_id == defaults.table_object_id
                    and self.table_metadata_ref is not None and index.metadata_ref(support_id) == self.table_metadata_ref
                    and index.metadata_type(support_id) != "robot"
                    and (self.scale_table_transform is None or world_transform(scene, support_id) == self.scale_table_transform)):
                bounds = world_bounds(asset, world_transform(candidate, identifier))
                edit_workspace = self._scene_edit_workspace(candidate, support_id, defaults)
                if edit_workspace is not None and any(
                        bounds[0][i] < edit_workspace[0][i]
                        or bounds[1][i] > edit_workspace[1][i] for i in (0, 1)):
                    raise ValueError("scene_scale_workspace_exceeded")
        if self._overlaps(index.object(identifier), candidate):
            raise ValueError("scene_edit_transform_collision")
        return ScenePatchOperation(action="upsert_component", object_id_in_scene=identifier,
            component=SceneComponent(component_type="Transform", properties=properties))

    def _add(self, edit, entity, scene, next_id, reference, defaults, *, asset_key=None, search):
        binding = AssetResolver(self.assets, aliases=self.aliases, category_aliases=self.category_aliases,
                                default_refs=self.default_scene_edit_assets).resolve(
                                    entity, allow_default=True, allow_color_override=True, asset_key=asset_key)
        model = binding.model
        quaternion = model.edit_placement_quaternion
        count = entity.count
        if entity.all_available:
            count = defaults.initial_counts.get(model.semantic_name) if defaults else None
            if count is None:
                raise ValueError("bootstrap_quantity_unspecified: " + model.semantic_name)
        if reference is None and defaults is None:
            raise ValueError("scene_edit_reference_missing")
        operations = []
        temporary = scene
        for offset in range(count):
            identifier = next_id + offset
            if identifier > 2**53 - 1:
                raise ValueError("scene_object_ids_exhausted")
            positions = self._placements(model, temporary, reference, edit, defaults, identifier, quaternion, search.clearance)
            position = search.choose(positions)
            obj = make_object(identifier, model.semantic_name, model.metadata_ref, position,
                              category=model.category or entity.category,
                              asset_type=model.asset_type if getattr(self.assets, "supports_features", False) else None,
                              force_override_color=binding.color_override, quaternion=quaternion)
            operations.append(ScenePatchOperation(action="add_object", object_id_in_scene=identifier, object=obj))
            temporary = temporary.model_copy(update={"objects": [*temporary.objects, obj]})
        assumptions = list(binding.assumptions)
        if not edit.placement_offset and edit.relation in (None, "on", "near", "left_of", "right_of", "front_of", "behind"):
            gap = 0. if edit.placement_hint == "touching" else search.clearance
            assumptions.append(f"add_clearance_m={gap:g}")
        # In tabletop mode a bare add (no explicit relation/reference) is
        # intentionally equivalent to placing on the configured primary
        # surface.  Preserve that semantic source in the result instead of
        # making callers infer it from the generated Transform/ support ID.
        # Both the canonical live v3.1 form (relation=on, reference=table)
        # and the legacy internal form (relation/reference omitted) can mean
        # the configured primary table.  Keep an explicit assumption in both
        # cases so reports do not have to infer the support source from a
        # generated Transform.
        default_surface = False
        if defaults is not None and reference is not None:
            default_surface = self._is_default_surface(scene, reference.object_id_in_scene, defaults)
        if (edit.relation is None and reference is None and defaults is not None) or default_surface:
            assumptions.insert(0, "source=workspace_default: primary_table")
        if binding.color_override is not None:
            assumptions.append(f"source=color_override: {model.semantic_name} -> {binding.color_override}")
        return operations, assumptions

    def _placements(self, model, scene, reference, edit, defaults, identifier, quaternion, clearance):
        facts, index = self._facts(defaults), SceneIndex(scene)
        relation = edit.relation
        relation = getattr(relation, "value", relation)
        planar = relation in {"left_of", "right_of", "front_of", "behind", "near"}
        support = None
        implicit_surface = reference is None
        if implicit_surface:
            reference = index.object(self._default_surface_id(scene, defaults))
            relation = "on"
        if planar:
            support_id = (reference.object_id_in_scene if facts.is_surface(reference, scene)
                          else facts.infer_support(reference, scene))
            if support_id is None and defaults is not None:
                support_id = defaults.table_object_id
            if support_id is None:
                raise ValueError("scene_edit_support_unknown")
            support = index.object(support_id)
        elif relation == "on":
            entry = self._layout_entry(reference, scene)
            if not facts.is_surface(reference, scene) and not (entry and entry.verified and entry.supports_on_top):
                raise ValueError("scene_edit_on_reference_not_support")
            if facts.is_surface(reference, scene):
                support = reference
        elif relation == "inside":
            entry = self._layout_entry(reference, scene)
            if entry is None or not entry.verified:
                raise ValueError("scene_edit_inside_geometry_missing")
        elif relation in {"above", "below"}:
            # Vertical relative placement does not invent a support relation.
            pass
        elif reference is not None:
            raise ValueError("unsupported_scene_layout_relation: " + str(relation))

        if edit.placement_hint == "touching":
            if reference is None or support is reference:
                raise ValueError("scene_edit_touching_requires_object_reference")
            clearance = 0.
        prefer_gap = (not edit.placement_offset and (relation in (None, "on") or planar))
        layout = replace(self.layout, clearance_m=clearance) if prefer_gap else self.layout
        world = WorldTransform((0, 0, 0), quaternion_matrix(quaternion))
        if support is not None:
            world = facts.support_transform(model, support, scene, x=0, y=0, existing=world)
        edit_workspace = (self._scene_edit_workspace(scene, support.object_id_in_scene, defaults)
                          if support is not None else None)
        directional_region = relation in {"left_of", "right_of", "front_of", "behind"}
        relation_candidates = None
        if reference is not None:
            reference_world = world_transform(scene, reference.object_id_in_scene)
            reference_model = facts.asset(reference, scene)
            if edit.placement_offset:
                relation_candidates = [edit_landing(relation, edit.placement_offset, reference_model, reference_world,
                    model, world, base_pose(scene) if edit.placement_offset.frame == "robot_base" else None)]
            elif directional_region and support is reference:
                region = {"left_of": "left_half", "right_of": "right_half", "front_of": "front_half", "behind": "back_half"}[relation]
                relation_candidates = layout.surface_candidates(reference_world, reference_model, model, world,
                    region=region, center_only=False, prefer_full_region=True,
                    workspace_min=edit_workspace[0] if edit_workspace else None,
                    workspace_max=edit_workspace[1] if edit_workspace else None)
            elif relation in {"left_of", "right_of", "front_of", "behind", "above", "below", "near"}:
                relation_candidates = (layout.near_candidates(reference_world, reference_model, model, world)
                                      if relation == "near" else
                                      layout.relative_candidates(relation, reference_world, reference_model, model, world))
            elif relation == "on":
                relation_candidates = layout.surface_candidates(
                    reference_world, reference_model, model, world,
                    region=edit.placement_region, center_only=edit.placement_hint == "center", prefer_full_region=True,
                    workspace_min=edit_workspace[0] if edit_workspace else None,
                    workspace_max=edit_workspace[1] if edit_workspace else None)
            elif relation == "inside":
                relation_candidates = layout.inside_candidates(
                    reference_world, model, world, self._layout_entry(reference, scene), align_spawn_to_floor=True)
        origin_low, origin_high = world_bounds(model, WorldTransform((0, 0, 0), world.linear))
        if implicit_surface and relation_candidates:
            # Preserve the original seeded placement for unqualified adds. Grid
            # candidates also cover exact edge contacts that random draws miss.
            rng = random.Random(f"{self.seed}:{identifier}")
            low, high = edit_workspace or (defaults.workspace_min, defaults.workspace_max)
            limits = [(low[i] - origin_low[i], high[i] - origin_high[i]) for i in (0, 1)]
            seeded = [WorldTransform((rng.uniform(*limits[0]), rng.uniform(*limits[1]), world.position[2]),
                                     world.linear) for _ in range(min(8, defaults.max_attempts))]
            if self.prefer_edge_clearance:
                # Rank this same set by the least free space on any side
                # of the rotated footprint. Leave room for subsequent edits.
                # Explicit placements, feasibility and grid fallback are unchanged.
                seeded.sort(key=lambda pose: min(
                    min(pose.position[i] - a, b - pose.position[i])
                    for i, (a, b) in enumerate(limits)), reverse=True)
            relation_candidates = seeded + relation_candidates
        layout_gap = layout.adaptive_clearance(model, world,
            reference_model if reference is not None else None,
            reference_world if reference is not None else None)
        limit = defaults.max_attempts if defaults else max(2 * len(scene.objects) + 5, len(relation_candidates or ()))
        directional_scan = (planar and relation != "near" and support is not reference
                            and edit.placement_hint != "touching" and not edit.placement_offset)
        grid_origins = relation_candidates
        if directional_scan and self.prefer_edge_clearance and len(relation_candidates or ()) == 1:
            # If the aligned centre is blocked, try the nearest obstacle
            # boundaries first. A multiple of this item's own width can skip
            # the first free strip when the neighbour is a different size.
            base = relation_candidates[0]
            sideways = 0 if relation in {"front_of","behind"} else 1
            ignored = {reference.object_id_in_scene, support.object_id_in_scene}
            boxes = self._obstacle_bounds(scene, facts, ignored)
            relation_candidates = [base, *layout.lateral_contacts(base, model, sideways, boxes, layout_gap)]
        if relation_candidates is not None and not directional_scan:
            limit = min(limit, len(relation_candidates))
        entry = None
        seen_positions = set()
        found = False
        for attempt in range(1 if edit.placement_offset else limit):
            if not relation_candidates:
                break
            base = relation_candidates[attempt % len(relation_candidates)]
            position = base.position
            # Keep the regular grid as a fallback for later members of a group.
            if directional_scan and attempt >= len(relation_candidates):
                axis = 0 if relation in {"front_of", "behind"} else 1
                spacing = origin_high[axis] - origin_low[axis] + layout_gap
                extra = attempt - len(relation_candidates)
                position = grid_origins[extra % len(grid_origins)].position
                ring = extra // len(grid_origins) + 2
                sign = 1 if ring % 2 else -1
                values = list(position)
                values[axis] += sign * ((ring + 1) // 2) * spacing
                position = tuple(values)
            if position in seen_positions:
                continue
            seen_positions.add(position)
            obj = make_object(identifier, model.semantic_name, model.metadata_ref, position, category=model.category or "object", quaternion=quaternion,
                              asset_type=model.asset_type if getattr(self.assets, "supports_features", False) else None)
            candidate = scene.model_copy(update={"objects": [*scene.objects, obj]})
            candidate_world = WorldTransform(position, world.linear)
            box = world_bounds(model, candidate_world)
            if edit_workspace is not None and any(
                    box[0][i] < edit_workspace[0][i] - 1e-9 or box[1][i] > edit_workspace[1][i] + 1e-9
                    for i in (0, 1)):
                continue
            if support is not None and not facts.footprint_contains(obj, support, candidate):
                continue
            entry = self._layout_entry(reference, scene) if relation == "on" and reference is not None else None
            if relation == "on" and (facts.is_surface(reference, scene) or (entry and entry.verified and entry.supports_on_top)) \
                    and not facts.footprint_contains(obj, reference, candidate):
                continue
            if relation == "inside":
                interior = self._layout_entry(reference, scene)
                if not layout.contained_interior(model, candidate_world,
                                                      world_transform(scene, reference.object_id_in_scene), interior):
                    continue
            ignored = {reference.object_id_in_scene} if relation in {"on", "inside"} and reference is not None else set()
            # Relative candidates are generated using this same policy gap.
            # Bootstrap's default packing gap must not veto every candidate.
            overlap_clearance = 0 if edit.placement_offset else layout_gap
            if not self._overlaps(obj, candidate, clearance=overlap_clearance, ignore_ids=ignored):
                found = True
                yield position
        if found:
            return
        # A valid geometric candidate existed before the editing envelope was
        # applied, but every one lay outside that envelope.  Preserve this
        # distinction for the Web/UI and batch oracle instead of reporting a
        # generic collision.
        if (not edit.placement_offset and reference is not None and edit_workspace is not None
                and (relation == "on" or (support is reference and directional_region))):
            unbounded = layout.surface_candidates(
                reference_world, reference_model, model, world,
                region=edit.placement_region if relation == "on" else (
                    {"left_of": "left_half", "right_of": "right_half",
                     "front_of": "front_half", "behind": "back_half"}.get(relation)),
                center_only=edit.placement_hint == "center" if relation == "on" else False,
                workspace_min=None, workspace_max=None)
            if unbounded:
                # Do not label a centre collision as a workspace error merely
                # because a candidate exists.  Re-run the non-envelope
                # geometry checks on the unbounded candidates; only a
                # candidate that is otherwise valid proves that the editing
                # envelope, rather than collision/support, caused rejection.
                for base in unbounded:
                    probe = make_object(identifier, model.semantic_name, model.metadata_ref,
                                        base.position, category=model.category or "object", quaternion=quaternion,
                                        asset_type=model.asset_type if getattr(self.assets, "supports_features", False) else None)
                    probe_scene = scene.model_copy(update={"objects": [*scene.objects, probe]})
                    if support is not None and not facts.footprint_contains(probe, support, probe_scene):
                        continue
                    if relation == "on" and reference is not None and (facts.is_surface(reference, scene)
                            or (entry and entry.verified and entry.supports_on_top)) \
                            and not facts.footprint_contains(probe, reference, probe_scene):
                        continue
                    ignored = {reference.object_id_in_scene} if relation == "on" and reference is not None else set()
                    clearance = layout_gap
                    base_box = world_bounds(model, base)
                    if any(base_box[0][i] < edit_workspace[0][i] - 1e-9 or base_box[1][i] > edit_workspace[1][i] + 1e-9
                           for i in (0, 1)) and not self._overlaps(probe, probe_scene, clearance=clearance, ignore_ids=ignored):
                        raise PlacementExhausted("scene_edit_workspace_exceeded")
        raise PlacementExhausted("scene_edit_layout_collision")

    def _overlaps(self, obj, scene, *, clearance=0, ignore_ids=None):
        return bool(self._overlap_ids(obj, scene, clearance=clearance, ignore_ids=ignore_ids))

    @staticmethod
    def _obstacle_bounds(scene, facts, ignore_ids):
        index = SceneIndex(scene)
        for other in scene.objects:
            oid = other.object_id_in_scene
            if oid in ignore_ids or index.metadata_type(oid) == "robot":
                continue
            try:
                low, high = world_bounds(facts.asset(other, scene), world_transform(scene, oid))
            except (ValueError, LookupError):
                continue
            yield oid, low, high

    def _overlap_ids(self, obj, scene, *, clearance=0, ignore_ids=None):
        # Existing conservative AABB layout guard, not physics collision checking.
        facts = self._facts()
        ignore_ids = set(ignore_ids or ())
        ignore_ids.add(obj.object_id_in_scene)
        try:
            low, high = world_bounds(facts.asset(obj, scene), world_transform(scene, obj.object_id_in_scene))
        except (ValueError, LookupError):
            return []  # Unknown resource geometry is not asserted as contact evidence.
        support_id = facts.infer_support(obj, scene)
        conflicts = []
        for oid, olow, ohigh in self._obstacle_bounds(scene, facts, ignore_ids):
            # Use the same contact evidence as support inference. Only the
            # unique, footprint-containing support is exempt, never obstacles.
            if oid == support_id and abs(low[2] - ohigh[2]) <= facts.tolerance:
                continue
            if all(low[i] < ohigh[i] + (clearance if i < 2 else 0) - 1e-9
                   and olow[i] < high[i] + (clearance if i < 2 else 0) - 1e-9 for i in range(3)):
                conflicts.append(oid)
        return conflicts
