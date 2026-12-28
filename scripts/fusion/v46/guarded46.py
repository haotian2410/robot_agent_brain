"""Post-freeze control: carry unresolved catalog ambiguity into the full turn.

This only restricts writes. It does not vote on language, pick a preferred
asset, or authorize a rejected request. The frozen trial uses service46.Lab.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

from robot_agent_brain.errors import BrainError
from robot_agent_brain.scene.editor import SceneEditor
from atomic46 import AtomicLab
from catalog_answer46 import attach, catalog_answers
from ols46 import renderable
from runtime46 import Dual


def unresolved_variants(hook):
    tr = hook.trace
    slots = tr.get("slots") or {}
    if (
        tr.get("lane") != "full"
        or tr.get("reason") != "no_default_asset"
        or slots.get("operation") != "add"
    ):
        return []
    # Only the fully parsed target role is reused here. Never extract a new
    # mention from another version of the user's text.
    candidates = hook.engine.names.options(slots["target"]["name"], creating=True)
    options = [x for x in candidates if x.asset_type == "model" and x.selectable_for_add]
    if len(options) < 2:
        return []
    defaults = hook.engine.binder.editor.default_scene_edit_assets
    selected = [x for x in options if defaults.get(x.name) == x.metadata_ref]
    if len(selected) == 1:
        return []
    return [
        dict(name=m.name, asset_key=m.asset_key, ref=m.metadata_ref)
        for m in sorted(options, key=lambda x: x.asset_key)
    ]


@contextmanager
def protect_add(hook):
    """The ordinary C+D and U may ask a question. Only arbitrary creation is blocked."""
    original = SceneEditor.edit_result

    def protected(editor, intent, *args, **kwargs):
        variants = unresolved_variants(hook)
        if variants:
            tr = hook.trace
            tr["unresolved_variants"] = variants
            label = tr["slots"]["target"]["name"]
            # The legacy feedback renderer interprets the first colon as
            # an error-code separator. Keep protocol keys out of its prose.
            options = ", ".join(f"{x['name']} (#{x['ref'].rsplit('/', 1)[-1]})" for x in variants)
            question = (
                f'Which version of "{label}" should I add? Please choose from {options}.'
                if label.isascii()
                else f"要新增哪一款“{label}”？请从 {options} 中选择。"
            )
            raise BrainError("asset_ambiguous", "scene_edit", question, candidates=variants)
        return original(editor, intent, *args, **kwargs)

    with patch.object(SceneEditor, "edit_result", protected):
        yield


@contextmanager
def protect_recolor(policy):
    """Check the resolved action even when the old and proposed colors match.

    The same renderer data can legitimately be present on an object carried
    over from an old scene. Check the edit role rather than rejecting that
    object on load or comparing RGB alone. Scope to this single-client run.
    """
    modify = SceneEditor._modify

    def protected(editor, edit, matches, reference, scene, *, defaults=None):
        if edit.operation == "update_properties" and "color" in edit.properties:
            for item in matches:
                asset, _ = renderable(item.model_dump(mode="json"))
                policy.require(asset, item.object_id_in_scene)
        return modify(editor, edit, matches, reference, scene, defaults=defaults)

    with patch.object(SceneEditor, "_modify", protected):
        yield


class GuardedLab(AtomicLab):
    """Use this single-client harness for new interactive checks."""

    def annotate_receipt(self, row, hook):
        attach(row, hook)

    def reject_staged(self, row, hook):
        rejected = super().reject_staged(row, hook)
        if rejected is not None:
            return rejected
        # An invalid answer is not a new goal. Restore the exact waiting
        # session after a failed interpretation, retaining failure evidence.
        result = row["result"]
        code = (result.get("error") or {}).get("code", "")
        trace = getattr(hook, "trace", {}) or {}
        if (
            trace.get("pending_catalog_choice")
            and not row["new_task"]
            and not row["commits"]
            and row["before"] == row["after"]
            and result.get("outcome") == "failed"
            and code.startswith(("context_", "catalog_"))
        ):
            reply = (
                "The scene is unchanged. Choose one of the listed versions by name or number, or say “cancel”."
                if str(result.get("response_language", "zh")).lower().startswith("en")
                else "未能确认你的选择，场景未修改。请回复候选款式的名称或编号，或单独回复“取消”。"
            )
            return dict(result, reply=reply, executed=False, dispatchable=False)
        return None

    def turn(self, text, *, hook=None, **kwargs):
        with protect_recolor(self.colors):
            if isinstance(hook, Dual):
                with catalog_answers(self, hook), protect_add(hook):
                    return super().turn(text, hook=hook, **kwargs)
            return super().turn(text, hook=hook, **kwargs)
