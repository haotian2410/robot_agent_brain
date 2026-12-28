"""Literal, unit-bearing placement constraints shared by the quick path and the fallback.

No fuzzy matching or guessed units. Axis annotations are scoped to this request.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

from robot_agent_brain.contracts.measured_length import (
    ALIASES,
    LENGTH,
    UNITS,
    MeasuredLength,
    PlacementOffset,
    quoted_length,
)
from robot_agent_brain.semantics.motion_evidence import _CENTER_DISTANCE, _EDGE_DISTANCE

from .parser import Abstain, Span
from .words import matches, vocabulary

# World points describe the center of the rotated footprint, in the same
# right/forward convention as the editor. No implicit camera/robot transform.
_FRAME = re.compile(
    r"世界(?:坐标系?|系)?|全局坐标系?|\bworld(?:[-\s]+(?:coordinates?|frame|position))?\b",
    re.IGNORECASE,
)
_AXIS = re.compile(
    r"(?<![a-z0-9])([xyz])\s*(?:轴)?\s*(?:[=:]|为|是|at\b)?\s*(?=[+\-.\d零一二两三四五六七八九十百半])",
    re.IGNORECASE,
)
_COORD_TOKENS = re.compile(
    r"(?:世界|全局|局部|相机|桌面|基座)?坐标|(?<![a-z])[xyz]\s*[=:]|\bcoordinates?\b",
    re.IGNORECASE,
)
_UNIT = "|".join(sorted(ALIASES, key=len, reverse=True))
_NUM = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_TUPLE = re.compile(
    rf"\(\s*({_NUM})\s*[,、]\s*({_NUM})\s*\)\s*({_UNIT})(?![a-z])", re.IGNORECASE
)
_INVALID_AXES = re.compile(
    r"局部|相对坐标|基坐标|机械臂坐标|像素|\b(?:local|pixel|camera|robot[- ]base)\b",
    re.IGNORECASE,
)


def with_phrases(standard, additions):
    return re.compile(
        vocabulary(additions).pattern + "|" + standard.pattern, re.IGNORECASE
    )


_CENTER = with_phrases(
    _CENTER_DISTANCE,
    ["center spacing", "center distance", "centers apart", "centres apart"],
)
_EDGE = with_phrases(
    _EDGE_DISTANCE, ["边缘到边缘", "边缘间距", "边到边", "间隙", "净空", "edge gap"]
)
_TOUCH = vocabulary(
    [
        "紧贴着",
        "贴着",
        "紧靠着",
        "紧贴",
        "紧挨着",
        "紧挨",
        "无缝",
        "touching",
        "flush against",
        "in contact with",
    ]
)


@dataclass(frozen=True)
class AxisValue:
    quote: str
    value: float
    unit: str

    @property
    def m(self):
        return self.value * UNITS[self.unit][0]


@dataclass(frozen=True)
class WorldPoint:
    x: AxisValue
    y: AxisValue
    frame: Literal["world"] = "world"
    anchor: Literal["footprint_center"] = "footprint_center"

    @property
    def xy(self):
        return self.x.m, self.y.m


@dataclass(frozen=True)
class Metric:
    point: WorldPoint | None = None
    length: str | None = None
    basis: str | None = None
    touching: bool = False

    def measured(self, command, field):
        if not self.length:
            raise Abstain("missing_length")
        value, unit = quoted_length(self.length)
        return MeasuredLength(
            operation_id="op-1",
            field=field,
            clause=command,
            phrase=self.length,
            value=float(value),
            unit=unit,
        )

    def offset(self, command):
        if self.basis is None:
            raise Abstain("unspecified_distance_basis")
        return PlacementOffset(
            measurement=self.measured(command, "placement_offset"),
            basis=self.basis,
            frame="table",
            basis_source="explicit",
        )


@dataclass(frozen=True)
class MeasurementScan:
    metric: Metric
    marks: tuple[Span, ...]
    issue: str | None = None


def _span(match):
    return Span(match.start(), match.end(), match[0])


def scan(text, original):
    """Return consumed character spans, and reject incomplete coordinate pairs."""
    axes = list(_AXIS.finditer(text))
    frames = list(_FRAME.finditer(text))
    quantities = list(LENGTH.finditer(text))
    pairs = list(_TUPLE.finditer(text))
    touches = matches(_TOUCH, text)
    centers = matches(_CENTER, text)
    gaps = matches(_EDGE, text)
    if axes or frames or _COORD_TOKENS.search(text) or pairs:
        invalid = MeasurementScan(Metric(), (), "invalid_world_point")
        if len(frames) != 1 or touches or centers or gaps or _INVALID_AXES.search(text):
            return invalid
        marks = [_span(frames[0])]
        if not axes and len(pairs) == 1 and not quantities:
            p = pairs[0]
            unit = ALIASES[p[3]]
            values = {
                name: AxisValue(p[0], float(val), unit)
                for name, val in zip("xy", p.groups()[:2])
            }
            marks.append(_span(p))
        elif (
            not pairs
            and len(axes) == 2
            and len(quantities) == 2
            and {a[1] for a in axes} == set("xy")
        ):
            values = {}
            for a, q in zip(axes, quantities, strict=True):
                if a.end() != q.start():
                    return invalid
                val, unit = quoted_length(q[0])
                values[a[1]] = AxisValue(q[0], float(val), unit)
                marks.append(Span(a.start(), q.end(), text[a.start() : q.end()]))
        else:
            return invalid
        point = WorldPoint(**values)
        if not all(math.isfinite(v) for v in point.xy):
            return invalid
        return MeasurementScan(Metric(point=point), tuple(marks))
    if len(touches) + len(centers) + len(gaps) > 1 or (touches and quantities):
        return MeasurementScan(Metric(), (), "conflicting_measurements")
    if touches:
        return MeasurementScan(Metric(touching=True), tuple(touches))
    if len(quantities) > 1:
        # Several separate action clauses can be expressed by the full planner.
        return MeasurementScan(Metric(), (), "multiple_distances")
    if not quantities:
        return MeasurementScan(
            Metric(), (), "missing_distance" if centers or gaps else None
        )
    q = quantities[0]
    quote = original[q.start() : q.end()]
    if (
        not LENGTH.fullmatch(quote)
        or not math.isfinite(quoted_length(quote)[0])
        or quoted_length(quote)[0] <= 0
    ):
        return MeasurementScan(Metric(), (), "invalid_distance")
    basis = "center_to_center" if centers else "edge_to_edge" if gaps else None
    return MeasurementScan(
        Metric(length=quote, basis=basis), tuple([_span(q)] + centers + gaps)
    )
