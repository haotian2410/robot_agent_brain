"""Compose clauses for a downstream request without changing their evidence."""
from __future__ import annotations

import re
from collections.abc import Iterable


_LEADING_LINK = re.compile(
    r"^(?:然后|随后|接着|最后|再|之后|并且?|同时|接下来|"
    r"(?:and|then|next|afterwards|afterward|finally|subsequently)\b)", re.I)
_CJK = re.compile(r"[\u3400-\u9fff]")


def sequence_text(clauses: Iterable[str], *, english: bool | None = None, segment=False) -> str:
    """Keep existing connectives and use the task language for missing ones.

    Strip only sentence delimiters at the join. The caller retains the
    original clauses and offsets separately. Repeated actions are intentional.
    """
    iterator = iter(clauses)
    result = next(iterator, "")
    for clause in iterator:
        right = clause.lstrip(" \t\n,，;；。")
        left = result.rstrip(" \t\n,，;；。.!！")
        if not right or not left:
            raise ValueError("Empty action in a sequence")
        en = english if english is not None else not _CJK.search(right)
        if en:
            boundary = "; " if segment else ", "
            connector = "then "
        else:
            boundary = "；" if segment else "，"
            connector = "然后"
        result = left + boundary + ("" if _LEADING_LINK.match(right) else connector) + right
    return result
