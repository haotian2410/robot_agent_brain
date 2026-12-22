"""An operation's length in the user's words. Control always receives metres."""
from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


UNITS = {
    "mm": (.001, ("mm", "millimeter", "millimeters", "millimetre", "millimetres", "毫米")),
    "cm": (.01, ("cm", "centimeter", "centimeters", "centimetre", "centimetres", "厘米", "公分")),
    "m": (1., ("m", "meter", "meters", "metre", "metres", "米")),
}
ALIASES = {alias: unit for unit, (_, aliases) in UNITS.items() for alias in aliases}
ONES = dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(20)))
TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
ZH = dict(zip("零一二两三四五六七八九", (0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_words = "|".join((*ONES, *TENS, "hundred", "point", "half"))
_unit = "|".join(sorted(ALIASES, key=len, reverse=True))
_word_number = rf"(?:{_words})(?:[ -]+(?:{_words}))*"
LENGTH = re.compile(rf"(?<![a-zA-Z0-9.+-])(?P<number>[+-]?(?:\d+(?:\.\d+)?|\.\d+)|半|[零一二两三四五六七八九十百点]+|{_word_number})\s*(?P<unit>{_unit})(?![a-z])", re.I)


def number(raw):
    try:
        return float(raw)
    except ValueError:
        pass
    if raw in {"半", "half"}:
        return .5
    if raw[0].isascii():
        words = raw.replace("-", " ").split()
        if "point" in words:
            point = words.index("point")
            decimals = words[point + 1:]
            if not decimals or any(word not in ONES or ONES[word] > 9 for word in decimals):
                raise ValueError("measurement_number_invalid")
            return (number(" ".join(words[:point])) if point else 0) + float("0." + "".join(str(ONES[w]) for w in decimals))
        total = 0
        for word in words:
            if word == "hundred":
                total = (total or 1) * 100
            elif word in ONES or word in TENS:
                total += (ONES | TENS)[word]
            else:
                raise ValueError("measurement_number_invalid")
        return total
    left, _, right = raw.partition("点")
    total = digit = 0
    for char in left:
        if char in "十百":
            total += (digit or 1) * (10 if char == "十" else 100)
            digit = 0
        else:
            digit = ZH[char]
    return total + digit + (float("0." + "".join(str(ZH[c]) for c in right)) if right else 0)


def quoted_length(phrase):
    """Shared U and revision wire decoder. Never infer a unit."""
    match = LENGTH.fullmatch(phrase) if isinstance(phrase, str) else None
    if not match:
        raise ValueError("measurement_source_mismatch")
    return number(match["number"].lower()), ALIASES[match["unit"].lower()]


class MeasuredLength(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    operation_id: str
    field: Literal["distance_m", "placement_offset"]
    clause: str = Field(min_length=1)
    phrase: str = Field(min_length=1)
    value: float = Field(gt=0, strict=True)
    unit: Literal["mm", "cm", "m"]

    @model_validator(mode="after")
    def matched_quantity(self):
        match = LENGTH.fullmatch(self.phrase.strip())
        if (not match or not any(m[0] == self.phrase for m in LENGTH.finditer(self.clause))
                or ALIASES[match["unit"].lower()] != self.unit
                or not math.isclose(number(match["number"].lower()), self.value, abs_tol=1e-12)):
            raise ValueError("measurement_source_mismatch")
        return self

    @property
    def metres(self):
        return self.value * UNITS[self.unit][0]

    def verify_binding(self, instruction, operation_id, field):
        occurrences = [m.span() for m in re.finditer(re.escape(self.clause), instruction)]
        quantities = [m for m in LENGTH.finditer(instruction) if m[0] == self.phrase]
        if (not any(a <= q.start() and q.end() <= b for a, b in occurrences for q in quantities)
                or self.operation_id != operation_id or self.field != field):
            raise ValueError("measurement_binding_mismatch")


def unit_table():
    return "\n".join(f"{unit} = {factor:g} m: {', '.join(names)}" for unit, (factor, names) in UNITS.items())


class PlacementOffset(BaseModel):
    """Requested landing on a ray from the reference box centre."""
    model_config = ConfigDict(extra="forbid")
    measurement: MeasuredLength
    basis: Literal["reference_boundary", "center_to_center", "edge_to_edge"] = "reference_boundary"
    frame: Literal["table", "robot_base", "reference_local"] = "table"

    @model_validator(mode="after")
    def placement_measure(self):
        if self.measurement.field != "placement_offset":
            raise ValueError("placement_offset_measurement_invalid")
        return self

    basis_source: Literal["explicit", "product_default"] = "product_default"

    @model_validator(mode="before")
    @classmethod
    def provenance(cls, data):
        if not isinstance(data, dict):
            return data
        source = data.get("basis_source", "explicit" if "basis" in data else "product_default")
        if source == "product_default" and data.get("basis", "reference_boundary") != "reference_boundary":
            raise ValueError("placement_offset_basis_source_invalid")
        return {**data, "basis_source": source}
