"""Post-hoc scoring of immutable outputs. Never imported by the runtime."""

from collections import Counter
from math import hypot
from tempfile import TemporaryDirectory
from pathlib import Path
from paths46 import ROOT, read, lines, digest
from service46 import Lab
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.scene_graph import world_transform
from robot_agent_brain.scene.geometry import world_bounds


def load(path):
    f = read(path)
    if digest(f["record"]) != f["sha"]:
        raise ValueError("corrupt evidence " + str(path))
    return f["record"]


def objmap(doc):
    return {o["object_id_in_scene"]: o for o in doc["objects"]}


def value(row, t):
    return next((x["properties"] for x in row["components"] if x["component_type"] == t), {})


def unchanged_except_paint(a, b):
    def aside(obj):
        out = {}
        for c in obj["components"]:
            t = c["component_type"]
            props = dict(c["properties"])
            if t == "MeshRenderer":
                props.pop("forceOverrideColor", None)
                if not props:
                    continue
            out[t] = props
        return out

    return a["object_name_in_scene"] == b["object_name_in_scene"] and aside(a) == aside(b)


def asset_id(row):
    return value(row, "MetadataRef").get("path", "").split("/")[-1]


def paint(row):
    return value(row, "MeshRenderer").get("forceOverrideColor")


def ordered(l, u):
    return [(a + b) / 2 for a, b in zip(l, u)]


def gap(a, b):
    delta = [max(b[0][i] - a[1][i], a[0][i] - b[1][i]) for i in range(2)]
    return hypot(*[max(0, t) for t in delta]) if max(delta) > 0 else max(delta)


def guess(out):
    return (out.get("error") or {}).get("code") or out.get("outcome") or out.get("turn_status")


class Judge:
    def __init__(self):
        base = ROOT / "audit/local"
        base.mkdir(parents=True, exist_ok=True)
        self.temporary = TemporaryDirectory(dir=base, prefix="judge-")
        self.lab = Lab(Path(self.temporary.name))
        self.assets = self.lab.svc.app.pipeline.scene_editor.assets
        self.models = {
            str(a.asset_key.split(":")[-1]): a for a in self.lab.svc.app.pipeline.asset_catalog.models
        }
        self.template = read(ROOT / "inputs/scenes/table.json")

    def bounds(self, scene, index, n):
        model = self.assets.resolve(index.metadata_ref(n), index.metadata_type(n))
        return world_bounds(model, world_transform(scene, n))

    def audit_placement(self, after, n, want, info, errors):
        scene = validate_web_scene(after)
        index = SceneIndex(scene)
        main = self.lab.svc.app.pipeline.scene_editor._default_surface_id(scene, self.lab.svc.app.defaults)
        obj = self.bounds(scene, index, n)
        tbl = self.bounds(scene, index, main)
        center = ordered(*obj)
        mid = ordered(*tbl)
        info.update(xyz=[round(x, 6) for x in center], support_z_gap=round(obj[0][2] - tbl[1][2], 7))
        if abs(info["support_z_gap"]) > 0.001 or any(
            obj[0][i] < tbl[0][i] - 0.001 or obj[1][i] > tbl[1][i] + 0.001 for i in range(2)
        ):
            errors.append("not_on_table")
        pose = index.transform(n).quaternion_xyzw
        target_pose = self.assets.resolve(index.metadata_ref(n), "model").edit_placement_quaternion
        info.update(quaternion=list(pose))
        if abs(abs(sum(a * b for a, b in zip(pose, target_pose))) - 1) > 1e-5:
            errors.append("orientation")
        dx, dy = center[0] - mid[0], center[1] - mid[1]
        zone = want.get("region")
        if zone:
            if zone == "center":
                if hypot(dx, dy) > 0.002:
                    errors.append("center")
            else:
                signed = {"left": -dx, "right": dx, "front": dy, "back": -dy, "half": 1}
                if not all(signed.get(w, -1) > -0.00001 for w in zone.split("_")):
                    errors.append("region")
        ref = want.get("reference")
        relation = want.get("relation")
        if isinstance(ref, int):
            if ref not in objmap(after):
                errors.append("reference_absent")
                return
            other = self.bounds(scene, index, ref)
            sep = gap(obj, other)
            info.update(gap_mm=round(1000 * sep, 3))
            if sep < -0.001:
                errors.append("overlap")
            if relation == "near":
                if sep > 0.15:
                    errors.append("not_adjacent")
            else:
                if not dict(
                    left_of=obj[1][0] <= other[0][0] + 0.0001,
                    right_of=obj[0][0] >= other[1][0] - 0.0001,
                    front_of=obj[0][1] >= other[1][1] - 0.0001,
                    behind=obj[1][1] <= other[0][1] + 0.0001,
                ).get(relation):
                    errors.append("direction")

    def compare(self, before, after, want, record=None):
        errors = []
        info = {}
        before = before if before.get("objects") else self.template
        old = objmap(before)
        new = objmap(after)
        add = sorted(new.keys() - old.keys())
        rm = sorted(old.keys() - new.keys())
        changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
        info.update(add=add, remove=rm, changed=changed)
        target = want.get("object_id")
        op = want["operation"]
        if op == "add":
            if len(add) != 1:
                errors.append("add_count")
            if rm or changed:
                errors.append("other_change")
            if len(add) == 1:
                ident = add[0]
                it = new[ident]
                code = asset_id(it)
                info.update(asset=code, color=paint(it))
                expected = str(want["asset"])
                if code != expected:
                    errors.append("asset_id")
                    a, b = self.models.get(code), self.models.get(expected)
                    info["same_title"] = bool(
                        a
                        and b
                        and a.display_name_chinese
                        and a.display_name_chinese == b.display_name_chinese
                    )
                if paint(it) != want.get("color"):
                    errors.append("add_color")
                try:
                    self.audit_placement(after, ident, want, info, errors)
                except (KeyError, LookupError, ValueError, TypeError) as e:
                    info["geometry_error"] = str(e)[:160]
                    errors.append("geometry_evidence_missing")
        elif op == "remove":
            if rm != [target]:
                errors.append("remove_target")
            if add or changed:
                errors.append("other_change")
        elif op == "update_properties":
            if changed != [target]:
                errors.append("paint_target")
            if rm or add:
                errors.append("other_change")
            if target in new:
                info.update(color=paint(new[target]))
                if info["color"] != want["color"]:
                    errors.append("paint_color")
                if not unchanged_except_paint(old[target], new[target]):
                    errors.append("paint_side_effect")
        if record and not record.get("private_preview"):
            if record["commits"] != 1:
                errors.append("not_single_commit")
            if record["result"].get("scene_commit_status") != "committed":
                errors.append("no_receipt")
            if record["before"].get("objects") and (
                before["scene_id"] != after["scene_id"]
                or before["scene_version"] + 1 != after["scene_version"]
            ):
                errors.append("version")
        return dict(info=info, errors=errors, correct=not errors)

    def evaluate(self, group, folder, *, partial=False):
        result = []
        for case in lines(ROOT / "inputs/edits.jsonl"):
            path = ROOT / folder / "records" / (case["id"] + ".json")
            if not path.is_file() and partial:
                continue
            row = load(path)
            trace = row.get("route", {})
            assert row["text"] == case["text"] and row["before"] == read(
                ROOT / "inputs/scenes" / (case["scene"] + ".json")
            )
            label = self.compare(row["before"], row["after"], case["want"], row)
            outcome = row.get("result", {})
            details = outcome.get("metrics", {}).get("model_call_details", [])
            full = sum(d.get("stage") == "context_decomposition" for d in details)
            generation = sum(d.get("stage") not in ("decision_router",) for d in details)
            lane = trace.get("lane", "full")
            fast = lane in ("edit", "U-Edit") and (group == "D" or not full)
            updated = bool(row["commits"]) or (row.get("private_preview") and row["before"] != row["after"])
            reported = guess(outcome)
            attrs = trace.get("slots", {})
            declared = trace.get("plan", {}).get("operations", [])
            protocol_ok = trace.get("gate", {}).get("operation") == case["want"]["operation"]
            if group in ("C", "D") and lane == "edit":
                # Distinguish correct effects by chance from correct typed parameters.
                w = case["want"]
                if not protocol_ok:
                    label["errors"].append("operation")
                if w["operation"] == "add":
                    if attrs.get("region") != w.get("region"):
                        label["errors"].append("placement_region")
                    if attrs.get("relation") != w.get("relation"):
                        label["errors"].append("placement_relation")
                    if isinstance(w["reference"], int) and trace["binding"]["reference"] != w["reference"]:
                        label["errors"].append("reference")
                if len(declared) != 1:
                    label["errors"].append("operation_count")
                label["correct"] = not label["errors"]
            result.append(
                dict(
                    **case,
                    arm=group,
                    lane=lane,
                    fast=fast,
                    ms=row["ms"],
                    cd_calls=full,
                    gen_calls=generation,
                    stages=row["model_calls"],
                    commit=row["commits"],
                    warning=trace.get("warning"),
                    cause=trace.get("reason") or (reported if not label["correct"] else None),
                    reported=reported,
                    changed=bool(updated),
                    eligible=protocol_ok,
                    gate=trace.get("gate", {}),
                    spans={
                        k: trace.get(k)
                        for k in ("semantic_ms", "preview_ms", "binding_ms", "stanza_ms", "preflight_ms")
                    },
                    commit_ms=sum(row["commit_spans"]) if "commit_spans" in row else None,
                    editor_ms=sum(row["editor_spans"]) if "editor_spans" in row else None,
                    proof=str(path.relative_to(ROOT)),
                    **label,
                )
            )
        return result

    def close(self):
        self.lab.close()
        self.temporary.cleanup()


GROUPS = {"A": "controls/A", "B": "controls/B", "C": "primary/edits", "D": "primary/oracle"}
if __name__ == "__main__":
    judge = Judge()
    for group in "DC":
        results = judge.evaluate(group, GROUPS[group], partial=True)
        print(group, len(results), Counter((r["fast"], r["correct"]) for r in results))
        for r in [x for x in results if x["fast"] and not x["correct"]][:8]:
            print(r["id"], r["text"], r["errors"], r["info"].get("geometry_error"))
    judge.close()
