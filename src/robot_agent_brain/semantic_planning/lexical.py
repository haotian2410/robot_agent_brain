import re
from dataclasses import replace


def prefixed(text, tokens):
    """Repair a fused unit/noun after a demonstrative or explicit single quantifier."""
    unit = r"(?:这|那|每|另|一)(?:一)?([只支件个枚颗条根台把张把片块幅卷本双套份])"
    for token in tokens:
        if token.pos in ("NOUN", "PROPN") and token.end > token.start + 1:
            m = re.search(unit + "$", text[: token.start + 1])
            if m:
                token = replace(
                    token, start=token.start + 1, key=token.key[1:], lemma=token.key[1:]
                )
        yield token


_QUESTION = re.compile(
    r"是否|是不是|可否|有没有|了吗|了没|能否|哪一|[吗么呢？?]\s*$|^(?:is|are|was|were|has|have|will|would|could|should|can|do|does|did|where|why|which|what)\b",
    re.IGNORECASE,
)
_OPENED = re.compile(
    r"(?:已(?:经)?)?(?:打开|拉开|开着|敞开|开启)(?:了)?的|\b(?:opened|open)\s+\w",
    re.IGNORECASE,
)
