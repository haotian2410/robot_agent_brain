"""Construct environments by explicit OLS keys, without using a learned selector."""

from paths46 import ROOT, freeze, digest
from service46 import Lab, EMPTY
from robot_agent_brain.contracts.turn import SceneEditPlan
from robot_agent_brain.scene.scene_manager import SceneManager
from robot_agent_brain.scene.component_access import SceneIndex


class Fixtures:
    def __init__(self):
        self.lab = Lab(ROOT / "fixtures")
        self.app = self.lab.svc.app
        self.assets = {int(o.asset_key.split(":")[-1]): o for o in self.app.pipeline.asset_catalog.models}
        self.template = self.app.bootstrapper.template_scene.initial_copy(460001)
        self.directory = ROOT / "inputs" / "scenes"
        self.directory.mkdir(exist_ok=True, parents=True)
        freeze(self.directory / "empty.json", EMPTY)
        freeze(self.directory / "table.json", self.template.raw_document())

    def make(self, *spec):
        if not spec:
            return "table"
        name = "f-" + digest(spec)[:18]
        path = self.directory / (name + ".json")
        if path.is_file():
            return name
        scene = self.template.initial_copy(1000 + int(digest(spec)[:7], 16))
        for n, (key, where, color) in enumerate(spec, 8):
            asset = self.assets[key]
            goal = dict(relation="on", reference="table")
            if where:
                goal["region"] = where
            plan = SceneEditPlan(
                entities=[dict(entity_id="focus", category="object", semantic_name=asset.name)],
                operations=[
                    dict(
                        operation="add",
                        target="focus",
                        placement_goal=goal,
                        properties=dict(color=color) if color else {},
                    )
                ],
                asset_choices=[dict(entity_id="focus", asset_key=asset.asset_key)],
            )
            row = self.app.pipeline.scene_editor.edit_result(plan, scene, defaults=self.app.defaults)
            scene = SceneManager(scene).apply_patch(row.patch)
            assert row.created_object_ids == [n] and SceneIndex(scene).metadata_ref(n) == asset.metadata_ref
        freeze(path, scene.raw_document())
        return name

    def close(self):
        self.lab.close()


if __name__ == "__main__":
    fx = Fixtures()
    for key in (
        1,
        2,
        3,
        5,
        7,
        8,
        9,
        10,
        12,
        14,
        15,
        16,
        17,
        19,
        21,
        22,
        26,
        30,
        34,
        38,
        41,
        42,
        48,
        55,
        56,
        58,
        60,
    ):
        x = fx.assets.get(key)
        if x is None:
            print(key, "unavailable")
            continue
        print(str(key), x.name, x.display_name_chinese, x.aliases, end="  ")
        try:
            print(fx.make((key, "left_half", "red"), (key, "right_half", "blue")))
        except Exception as e:
            print(type(e).__name__, str(e)[:110])
    fx.close()
