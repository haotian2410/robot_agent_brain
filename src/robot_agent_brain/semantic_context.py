"""Small context boundary shared with the legacy planner.

A request owns a frame while planning under R1. Importing this module never
loads NLP resources or a backend. Children do not share mutable policy state.
"""

from contextvars import ContextVar

ACTIVE = ContextVar("brain_semantic_attempt", default=None)
VISUAL = ContextVar("brain_visual_policy", default=None)
