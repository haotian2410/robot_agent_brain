"""Canonical names for scene objects and OLS assets.

Scene files are browser data and are never rewritten.  This deterministic
layer is used only for matching and diagnostics.
"""
from __future__ import annotations

import re


def matched_term(value, vocabulary):
    """One spelling policy for a user quote and the matched OLS term.

    Exact names win. A regular English plural is usable only when it has
    one possible *registered* stem. No partial names or free translation.
    """
    key = value.strip().casefold()
    if key not in vocabulary and key.isascii() and key.endswith("s"):
        stems = [key[:-len(end)] for end in ("s", "es")
                 if key.endswith(end) and key[:-len(end)] in vocabulary]
        if len(stems) == 1:
            return stems[0]
    return key


DEFAULT_ALIASES = {
    "熊猫": "toy_panda", "玩偶熊猫": "toy_panda", "熊猫玩偶": "toy_panda",
    "熊猫玩具": "toy_panda", "玩具熊猫": "toy_panda",
    "toy panda": "toy_panda", "toy-panda": "toy_panda", "toypanda": "toy_panda",
    "杯子": "mug", "马克杯": "mug", "cup": "mug", "coffee cup": "mug",
}


def canonical_name(value, aliases=None):
    if value is None:
        return ""
    raw = str(value).strip()
    raw = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", raw)
    key = re.sub(r"[\s\-]+", "_", raw.casefold()).strip("_")
    # Runtime/catalog aliases override the conservative built-ins.  This is
    # important when a later OLS really introduces a distinct ``cup`` asset:
    # the live catalog can then map cup to itself instead of forcing mug.
    merged = {k.replace(" ", "_"): v for k, v in DEFAULT_ALIASES.items()}
    merged.update({str(k).strip().casefold().replace("-", "_"): str(v).strip().casefold()
                   for k, v in (aliases or {}).items()})
    return merged.get(key, key)


def names_existing_asset(tag: str, matched_name: str) -> bool:
    """Recognize a redundant English noun on an already matched OLS identity.

    The singular noun at the end of a compound model name may also occur
    in the model's tag list. It is not a second material/style constraint.
    Never use this predicate to *discover* candidates or score a category.
    """
    stem = re.sub(r"_\d+$", "", matched_name.casefold())
    _, sep, noun = stem.rpartition("_")
    if not sep or not noun.isascii() or not noun.isalpha():
        return False
    return tag.strip().casefold() in {noun, noun + "s"}


def asset_name_for_object(obj, index, assets=None, aliases=None):
    """Resolve an object's canonical OLS semantic name with safe fallbacks."""
    ident = obj.object_id_in_scene
    ref = index.metadata_ref(ident)
    kind = index.metadata_type(ident)
    if assets is not None and ref:
        try:
            view = assets.resolve(ref, kind)
            if view is not None and getattr(view, "semantic_name", None):
                return canonical_name(view.semantic_name, aliases)
        except (LookupError, ValueError, AttributeError):
            pass
    semantic = index.semantic(ident)
    if semantic is not None and semantic.semantic_name:
        return canonical_name(semantic.semantic_name, aliases)
    return canonical_name(obj.object_name_in_scene, aliases)
