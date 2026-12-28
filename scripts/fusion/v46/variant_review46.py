"""Catalog-wide tests of how title ambiguity is handled before publication."""

from types import SimpleNamespace as NS

from guarded46 import protect_add, unresolved_variants
from paths46 import ROOT, save
from robot_agent_brain.errors import BrainError
from service46 import Lab
from slots46 import Names

OUT = ROOT / "publication/variants"


def survey():
    lab = Lab(OUT / "scratch")
    try:
        editor = lab.svc.app.pipeline.scene_editor
        names = Names(lab.svc.app.pipeline.asset_catalog)
        fake = NS(engine=NS(names=names, binder=NS(editor=editor)))
        review = []
        # No request is sent. Exhaust the name/alias inventory, including
        # names unrelated to any labeled evaluation item.
        for title in sorted(names.terms):
            candidates = [
                asset
                for asset in names.options(title, creating=True)
                if asset.asset_type == "model" and asset.selectable_for_add
            ]
            if len(candidates) < 2:
                continue
            designated = [
                asset
                for asset in candidates
                if editor.default_scene_edit_assets.get(asset.name) == asset.metadata_ref
            ]
            trace = {
                "lane": "full",
                "slots": {"operation": "add", "target": {"name": title}},
                "reason": "no_default_asset",
            }
            fake.trace = trace
            unresolved = unresolved_variants(fake)
            if len(designated) == 1:
                assert not unresolved
            else:
                assert set(item["ref"] for item in unresolved) == set(a.metadata_ref for a in candidates)
                try:
                    with protect_add(fake):
                        editor.edit_result(None, None)
                except BrainError as err:
                    assert err.issue.code == "asset_ambiguous"
                else:
                    raise AssertionError("accepted ambiguous asset")
            review.append(
                dict(
                    title=title,
                    candidates=[m.metadata_ref for m in candidates],
                    defaults=[m.metadata_ref for m in designated],
                    blocked=bool(unresolved),
                )
            )
            trace["lane"] = "edit"
            assert not unresolved_variants(fake)
            trace["lane"] = "full"
            trace["slots"]["operation"] = "remove"
            assert not unresolved_variants(fake)
        summary = dict(
            checked=len(review),
            blocked=sum(row["blocked"] for row in review),
            with_unique_default=sum(len(row["defaults"]) == 1 for row in review),
        )
        save(OUT / "inventory.json", review)
        save(OUT / "summary.json", summary)
        print(summary)
    finally:
        lab.close()


if __name__ == "__main__":
    survey()
