"""Restricted custom pattern draft: no assets, IDs, poses or operations."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..contracts.arrangement import ArrangementPattern


class LayoutPlanningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(min_length=1, max_length=1000)
    requested_count: int = Field(ge=1, le=1000)


class NormalizedPathPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    u: float = Field(ge=0, le=1, allow_inf_nan=False)
    v: float = Field(ge=0, le=1, allow_inf_nan=False)


class LayoutPatternDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: list[NormalizedPathPoint] = Field(min_length=2, max_length=512)

    @model_validator(mode="after")
    def simple_path(self):
        ArrangementPattern(kind="custom", path=self.points())
        return self

    def points(self):
        return [(point.u, point.v) for point in self.path]


class LayoutCenterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    requested_count: int = Field(ge=1, le=1000)
    geometry: dict
    correction: dict | None = None


CenterCoordinate = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]


class LayoutCenterDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    composition: str = Field(default="", max_length=400)
    centers: list[tuple[CenterCoordinate, CenterCoordinate]] = Field(min_length=1, max_length=1000)


def duplicate_center_repair(request: LayoutCenterRequest):
    """Reuse proposed cells without inferring a shape or changing slot order.

    Only repeated coordinates on a known clearance grid qualify. When a
    fixed point is off that grid, retain the full geometric repair protocol.
    """
    previous = request.correction or {}
    if previous.get("center_distance_m") != 0 or not previous.get("available_centers"):
        return None
    points = list(map(tuple, previous.get("centers", [])))
    grid = dict.fromkeys(map(tuple, previous["available_centers"]))
    occupied = set(points)
    if (len(points) != request.requested_count or len(grid) < len(points)
            or not occupied.issubset(grid)):
        return None
    indices = [i for i, p in enumerate(points) if p in points[:i]]
    if not indices or indices != previous.get("slot_indices"):
        return None
    free = [list(point) for point in grid if point not in occupied]

    def apply(raw):
        patch = LayoutCenterDraft.model_validate(raw)
        if (len(patch.centers) != len(indices) or len(set(patch.centers)) != len(indices)
                or any(p in occupied or p not in grid for p in patch.centers)):
            raise ValueError("scene_layout_correction_invalid")
        merged = points.copy()
        for index, point in zip(indices, patch.centers, strict=True):
            merged[index] = point
        return LayoutCenterDraft(composition=patch.composition, centers=merged)

    return indices, free, apply
