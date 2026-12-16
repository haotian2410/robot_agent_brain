"""Shared user-language names for OLS categories."""
import json
from functools import lru_cache
from importlib.resources import files


@lru_cache(maxsize=1)
def default_category_aliases():
    source = files("robot_agent_brain.resources").joinpath("assets.json")
    return json.loads(source.read_text(encoding="utf-8"))["category_aliases"]
