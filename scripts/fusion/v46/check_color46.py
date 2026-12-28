"""Test the bound OLS permission, including a legacy same-value renderer.

Only the resolved object and target property participate in these tests. This
does not measure catalog name resolution, classification or model planning.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from uuid import uuid4
from paths46 import ROOT, read, save, digest
from service46 import validate_web_scene
from ols46 import UNSUPPORTED
from guarded46 import GuardedLab, protect_recolor
from judge46 import objmap, value
from robot_agent_brain.errors import BrainError
from robot_agent_brain.scene.editor import SceneEditor
from robot_agent_brain.contracts.turn import SceneEditPlan

OUT = ROOT / "regression/catalog-color"


def observed_case(lab):
    before = read(ROOT / "ols_policy/inputs.json")[8]["before"]
    row = objmap(before)[9]
    meta = value(row, "MetadataRef")
    color = value(row, "MeshRenderer")["forceOverrideColor"]
    props = lab.colors.models[meta["path"]]
    assert props["recolorable"] is False
    plan = SceneEditPlan(
        entities=[
            dict(entity_id="focus", category="object", semantic_name=props["name"], scene_object_ids=[9])
        ],
        operations=[
            dict(
                operation_id="op-1",
                operation="update_properties",
                target="focus",
                properties={"color": color},
            )
        ],
    )
    app = lab.svc.app
    scene = validate_web_scene(before)
    prior = scene.raw_document()
    original = SceneEditor._modify
    # Independently verify the old differential check accepted a same-value write.
    editor = app.pipeline.scene_editor
    prev = editor.edit_result(plan, scene, defaults=app.defaults)
    lab.colors.patch(scene, prev.patch)
    with protect_recolor(lab.colors):
        try:
            editor.edit_result(plan, scene, defaults=app.defaults)
        except BrainError as exc:
            assert exc.issue.code == UNSUPPORTED
        else:
            raise AssertionError("an explicit write to a locked color was accepted")
        deletion = SceneEditPlan(
            entities=plan.entities,
            operations=[dict(operation_id="op-2", operation="remove", target="focus")],
        )
        remove = editor.edit_result(deletion, scene, defaults=app.defaults)
        assert len(remove.patch.operations) == 1 and remove.patch.operations[0].action == "remove_object"
    assert SceneEditor._modify is original and scene.raw_document() == prior
    return dict(
        scene_before=digest(prior),
        scene_after=digest(scene.raw_document()),
        asset=meta["path"],
        old_value=color,
        requested=color,
        denied=UNSUPPORTED,
        unrelated_removal_allowed=True,
    )


def check_matrix(lab):
    app = lab.svc.app
    editor = app.pipeline.scene_editor
    template = read(ROOT / "ols_policy/inputs.json")[8]["before"]
    results = []
    with protect_recolor(lab.colors):
        for ref, status in lab.colors.models.items():
            # The reference is varied after binding. These are component fixtures,
            # not photographs or 201 placement tests with different geometries.
            doc = deepcopy(template)
            row = objmap(doc)[9]
            value(row, "MetadataRef")["path"] = ref
            old = value(row, "MeshRenderer")["forceOverrideColor"]
            scene = validate_web_scene(doc)
            match = [next(item for item in scene.objects if item.object_id_in_scene == 9)]
            initial = digest(scene.raw_document())
            for update in [old, "#3366CC"]:
                operation = SceneEditPlan(
                    entities=[
                        dict(
                            entity_id="target",
                            category="object",
                            semantic_name=status["name"],
                            scene_object_ids=[9],
                        )
                    ],
                    operations=[
                        dict(
                            operation_id="op-1",
                            operation="update_properties",
                            target="target",
                            properties={"color": update},
                        )
                    ],
                ).operations[0]
                code = None
                try:
                    patch = editor._modify(operation, match, None, scene, defaults=app.defaults)
                except BrainError as exc:
                    code = exc.issue.code
                else:
                    assert len(patch) == 1 and patch[0].component.properties["forceOverrideColor"] == update
                assert initial == digest(scene.raw_document())
                expected = UNSUPPORTED if status["recolorable"] is False else None
                assert code == expected, (ref, code, expected)
                results.append(
                    dict(
                        asset=ref,
                        name=status["name"],
                        old=old,
                        requested=update,
                        same_value=old == update,
                        expected=expected,
                        error=code,
                    )
                )
    return results


if __name__ == "__main__":
    lab = GuardedLab(OUT / "temp" / uuid4().hex)
    try:
        data = observed_case(lab)
        rows = check_matrix(lab)
        summary = dict(
            legacy=data,
            assets=len(lab.colors.models),
            checks=len(rows),
            outcomes=dict(Counter(r["error"] or "allowed" for r in rows)),
        )
        save(OUT / "resolved.json", rows)
        save(OUT / "summary.json", summary)
        print(summary)
    finally:
        lab.close()
