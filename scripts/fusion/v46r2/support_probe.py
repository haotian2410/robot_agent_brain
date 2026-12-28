"""Check the need for a table independently of routing, on real archived platform configurations.

Every eligible catalog kind is evaluated for each distinct object inventory.
Role names are canonical metadata. No human sentence is interpreted or generated.
"""

from collections import Counter, defaultdict

from judge46 import Judge, load
from locked_r2 import checked, R2, ROOT
from paths46 import digest, read, save
from runtime46 import Engine, reason
from fastedit_r2 import Revised
from slots46 import Role, Abstain
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.scene.component_access import SceneIndex


def layouts(judge, engine):
    groups = set()
    for row in read(R2 / "new/history.json"):
        if row["reference"] != "update_properties" or row["policy_denial"]:
            continue
        event = load(ROOT / row["proof"])
        doc = read(event["before_path"])
        assert digest(doc) == event["before_sha"]
        scene = validate_web_scene(doc)
        try:
            engine.binder.editor._default_surface_id(scene, engine.binder.defaults)
            continue
        except ValueError as exc:
            if reason(exc) != "scene_edit_default_surface_missing":
                raise
        idx = SceneIndex(scene)
        inventory = defaultdict(list)
        for item in idx.semantic_objects():
            n = item.object_id_in_scene
            if idx.metadata_type(n) != "model":
                continue
            ref = idx.metadata_ref(n)
            asset = judge.models.get(ref.split("/")[-1])
            if (
                asset is not None
                and not judge.assets.resolve(ref, "model").is_table
                and engine.names.options(asset.name)
                and engine.binder.colors.capability(ref)
            ):
                inventory[asset.name].append(n)
        key = digest(dict(inventory))
        if not inventory or key in groups:
            continue
        groups.add(key)
        yield row["proof"], scene, idx, inventory


def run():
    checked()
    j = Judge()
    engines = {"old": Engine(j.lab.svc.app), "new": Revised(j.lab.svc.app)}
    out = []
    try:
        for source, scene, idx, inventory in layouts(j, engines["old"]):
            for name, ids in inventory.items():
                # Capability cannot disambiguate a user's reference. Keep the
                # strict singleton metric but also list every catalog match.
                names = {o.metadata_ref for o in engines["old"].names.options(name)}
                matches = {}
                for obj in idx.semantic_objects():
                    n = obj.object_id_in_scene
                    ref = idx.metadata_ref(n)
                    if ref in names and idx.metadata_type(n) == "model":
                        matches[n] = dict(
                            reference=ref, recolorable=engines["old"].binder.colors.capability(ref)
                        )
                for scope in (False, True):
                    role = Role(name, table=scope)
                    expected = ids[0] if len(ids) == 1 and not scope else None
                    item = dict(
                        before=source,
                        role=name,
                        eligible_ids=ids,
                        table=scope,
                        expected=expected,
                        candidates=matches,
                    )
                    for key, e in engines.items():
                        try:
                            n, _ = e.binder.bind(scene, idx, role)
                            result = dict(id=n)
                        except (Abstain, ValueError, LookupError) as exc:
                            result = dict(id=None, reason=reason(exc))
                        item[key] = dict(**result, correct=expected == result["id"])
                    out.append(item)
    finally:
        for e in engines.values():
            e.close()
        j.close()
    summary = dict(
        layouts=len(set(x["before"] for x in out)),
        n=len(out),
        eligible_only_unambiguous=sum(not x["table"] and x["expected"] is not None for x in out),
        unique_all_catalog=sum(not x["table"] and len(x["candidates"]) == 1 for x in out),
    )
    for key in ["old", "new"]:
        summary[key] = dict(
            correct=sum(i[key]["correct"] for i in out),
            unsafe=sum(i[key]["id"] is not None and not i[key]["correct"] for i in out),
            unique_bound=sum(i["expected"] is not None and i[key]["correct"] for i in out),
            explicit_table_rejected=sum(i["table"] and i[key]["id"] is None for i in out),
            ambiguous_rejected=sum(
                not i["table"] and i["expected"] is None and i[key]["id"] is None for i in out
            ),
            rejection=Counter(i[key]["reason"] for i in out if i[key]["id"] is None),
        )
    print(summary)
    assert out
    save(R2 / "audit/support.json", dict(summary=summary, rows=out))


if __name__ == "__main__":
    run()
