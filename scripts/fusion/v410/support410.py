"""An extra geometric veto on unsupported transforms in the offline simulator.

Do not attach objects to tables by default. A missing support relation cannot
turn off footprint validation when a previously occupied plane can be observed.
"""
from contextlib import contextmanager
from unittest.mock import patch

from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.editor import SceneEditor
from robot_agent_brain.scene.scene_graph import world_transform


def occupied_planes(facts, scene, obj):
    """Use the actual support frame, including yaw, scale and scene ancestors.

    A simulator can settle a mesh slightly *into* its axis-aligned bounding
    box. In addition to the usual contact tolerance, allow a horizontal
    plane intersecting the lower half of the original bounds as evidence
    to restrict an edit. This does not prove contact or write a support ID.
    """
    ident = obj.object_id_in_scene
    low, high = facts.bounds(facts.asset(obj, scene), world_transform(scene, ident))
    for support in scene.objects:
        sid = support.object_id_in_scene
        if sid == ident or not facts.is_surface(support, scene):
            continue
        top = facts.bounds(facts.asset(support, scene), world_transform(scene, sid))[1][2]
        if low[2] - facts.tolerance <= top <= (low[2] + high[2]) / 2:
            if facts.footprint_contains(obj, support, scene):
                yield sid


def check_footprint(editor, ident, before, candidate, defaults):
    old = SceneIndex(before)
    semantic = old.semantic(ident)
    if (semantic is not None and semantic.support is not None) or old.metadata_type(ident) != "model":
        return  # The normal editor handles declared supports.
    facts = editor._facts(defaults)
    obj = old.object(ident)
    if facts.is_surface(obj, before):
        return
    after = SceneIndex(candidate)
    for sid in occupied_planes(facts, before, obj):
        surface = after.object(sid)
        target = after.object(ident)
        if not facts.footprint_contains(target, surface, candidate):
            raise ValueError("scene_edit_support_footprint_exceeded")
        if defaults is not None and editor._is_default_surface(candidate, sid, defaults):
            limits = editor._scene_edit_workspace(candidate, sid, defaults)
            bounds = facts.bounds(facts.asset(target, candidate), world_transform(candidate, ident))
            if limits and any(bounds[0][i] < limits[0][i] - 1e-9 or
                              bounds[1][i] > limits[1][i] + 1e-9 for i in (0, 1)):
                raise ValueError("scene_edit_workspace_exceeded")


@contextmanager
def activate():
    original = SceneEditor._validate_transform_bounds

    def guarded(editor, identifier, before, candidate, defaults):
        original(editor, identifier, before, candidate, defaults)
        check_footprint(editor, identifier, before, candidate, defaults)

    with patch.object(SceneEditor, "_validate_transform_bounds", guarded):
        yield
