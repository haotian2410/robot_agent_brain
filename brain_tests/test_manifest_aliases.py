"""Short handles and local catalog aliases never confer authority on their own."""

from dataclasses import replace
from types import SimpleNamespace as Box

import pytest
from test_manifest_diff import scene, update

from robot_agent_brain.context_v3.contracts import Pointer
from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.view import member_terms
from robot_agent_brain.context_v3.manifest_safety import check_step


def test_preference_needs_an_unambiguous_subject_and_uncancelled_action():
    def check(q, known=True):
        check_step(
            quote=q, instruction="拿起那件东西", route="robot_task", has_subject=known
        )

    check("还是拿起同一件东西")
    with pytest.raises(ValueError):
        check("还是拿起同一件东西", False)
    for phrase in (
        "还是不拿之前那个",
        "还是拿刚才那个？",
        "还是拿刚才那个还是另一个",
        "还是拿起上次的或者这个",
        "还是放着别动",
        "还是查一下之前那个",
    ):
        with pytest.raises(ValueError):
            check(phrase)


@pytest.mark.parametrize("label", ["n1", "p12", "r3", "p1.source", "n1.created_set"])
def test_generated_bare_alias_rejected_even_against_non_ascii_text(label):
    raw = scene("调整前一个的尺寸", rows=[])
    row = dict(id="n1", quote=raw.current, instruction=f"调整{label}的尺寸")
    with pytest.raises(ValueError, match="context_reference_in_instruction"):
        decode(dict(intent="new_task", steps=[row]), raw)
    # Real labels in the *user's* text have a different source.
    actual = replace(raw, current=row["instruction"])
    assert (
        decode(dict(intent="new_task", steps=[dict(row, quote=actual.current)]), actual)
        .steps[0]
        .instruction
        == actual.current
    )


def pending(text, *, blocked=False):
    model = lambda name, word: Box(
        name=name, display_name=name, display_name_chinese=word, aliases=()
    )
    catalog = Box(models=[model("pencil", "铅笔"), model("eraser", "橡皮")])
    if blocked:
        catalog.models.append(model("other", "铅笔"))
    v = scene(text)
    v.pending[0].roles["source"] = Pointer(
        ids=(18, 17), scene_id=1, kinds=("eraser", "pencil"), owner=v.owner
    )
    return replace(v, member_terms=member_terms(catalog, text, v.pending))


def exclude(v, name, phrase):
    return update(
        v,
        [
            dict(id="p1", quote=phrase, edit={"source": {"exclude": name}}),
            dict(id="p2"),
        ],
        quote=v.current,
    )


def test_catalog_translation_of_single_withdrawn_member_uses_local_quote_only():
    v = pending("铅笔不动，另外一件照旧")
    assert "pencil" not in v.memory_json
    program = exclude(v, "pencil", v.current)
    assert program.edits[v.pending[0].key] == {"source": {"exclude": "pencil"}}
    with pytest.raises(ValueError, match="context_field_evidence_missing"):
        exclude(v, "eraser", v.current)
    for raw in (
        pending("铅笔不动", blocked=True),
        pending("铅笔和橡皮不动"),
        pending("另一个不动"),
    ):
        with pytest.raises(ValueError, match="context_field_evidence_missing"):
            exclude(raw, "pencil", raw.current)
    missing = pending("橡皮不动，铅笔照旧")
    with pytest.raises(ValueError, match="context_field_evidence_missing"):
        exclude(missing, "pencil", "橡皮不动")
