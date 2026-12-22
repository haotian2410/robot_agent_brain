"""Closed query roles. IDs belong to the executor, never to a language model.

An object in this protocol always has a use: subject, comparison target,
or the argument of a named filter. A missing reference cannot accidentally
turn a filter into an unused row of an object list.
"""
from __future__ import annotations


def inline_query_roles(defs, keys, *, context=None):
    """Keep the existing authority over assets, colours and observed IDs.

    Reuse the exact same schema at each noun position. The only unnumbered
    reference is the environment surface. Selectors carry their own anchor.
    """
    noun = defs["TaskEntityWire"]
    role = {"$ref": "#/$defs/TaskEntityWire"}
    from .fusion_roles import selector_anchor, support_references
    ref = role.copy()
    anchor = selector_anchor(context, ref)
    for option in noun.get("anyOf", [noun]):
        fields = option["properties"]
        fields.pop("id")
        option["required"].remove("id")
        if context is not None:
            # The request's vocabulary is authoritative. There is no second
            # predicted category which can be mistaken for the subject name.
            fields.pop("c")
            option["required"].remove("c")
            keys.difference_update(("c","co","al"))
        if "cl" in fields and "cl" not in option["required"]:
            option["required"].append("cl")
        # A mandatory decision, with an explicit neutral option. An omitted
        # optional array can lose an entire comparison or excluded member.
        option["required"].append("by")
        predicate = fields["by"]["items"]
        fields["by"] = {"anyOf": [{"type":"string", "const":"any"}, fields["by"]]}
        if "om" in keys:
            predicate = next(b["properties"]["keep"] for b in predicate["anyOf"]
                             if "keep" in b["properties"])
        for branch in predicate["anyOf"]:
            if "rf" in branch["properties"]:
                branch["properties"]["rf"] = anchor
    support_references(defs, ref, context)
    query = defs["SceneQueryWire"]
    for option in query.get("anyOf", [query]):
        fields = option["properties"]
        fields.pop("e")
        option["required"].remove("e")
        fields["t"] = role
        if "rf" in fields:
            fields["rf"] = anchor
    keys.difference_update({"e", "id"})


def materialize_query_roles(body):
    """Inverse of inline_query_roles on a validated private copy, in preorder."""
    entities = body["e"] = []

    def bind(noun):
        if noun == "table":
            return noun
        if "unlisted" in noun:
            from .fusion_roles import UnlistedNoun
            raise UnlistedNoun(noun["unlisted"])
        key = "q" if not entities else f"ref{len(entities)}"
        noun["id"] = key
        noun.setdefault("c","object")
        entities.append(noun)
        if noun["by"] == "any":
            noun["by"] = []
        for clause in noun["by"]:
            keep = clause.get("keep", clause)
            if "rf" in keep:
                keep["rf"] = bind(keep["rf"])
        return key

    body["t"] = bind(body["t"])
    if "rf" in body:
        body["rf"] = bind(body["rf"])
