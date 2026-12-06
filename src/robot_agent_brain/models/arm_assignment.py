"""Scene-bound visual arm identity; image-left is not a robot arm label."""
from math import dist
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..contracts.camera import CameraFrame


class BoundArmOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_kind: str | None = None
    operation_id: str = Field(min_length=1)
    source: int = Field(ge=0)
    destination: int | None = Field(default=None, ge=0)
    locked_arm: Literal["left", "right"] | None = None


class ArmAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene_id: int = Field(ge=0)
    scene_version: int = Field(ge=0)
    scene_sub_version: int = Field(ge=0)
    scene_digest: str = Field(min_length=1)
    robot_mode: Literal["dual"] = "dual"
    arm_labels: dict[Literal["left", "right"], int]
    operations: list[BoundArmOperation] = Field(min_length=1)
    initial_held_objects: dict[Literal["left", "right"], int | None]
    both_required: bool = False
    frame: CameraFrame = Field(exclude=True)

    @model_validator(mode="after")
    def evidence_identity(self):
        if (self.frame.scene_id, self.frame.scene_version, self.frame.scene_sub_version) != (
                self.scene_id, self.scene_version, self.scene_sub_version):
            raise ValueError("arm_assignment_frame_scene_mismatch")
        if set(self.arm_labels) != {"left", "right"} or len(set(self.arm_labels.values())) != 2:
            raise ValueError("arm_assignment_arm_labels_invalid")
        if set(self.initial_held_objects) != {"left", "right"}:
            raise ValueError("arm_assignment_runtime_missing")
        ids = [box.scene_object_id for box in self.frame.instance_boxes]
        required = set(self.arm_labels.values()) | {op.source for op in self.operations}
        required.update(op.destination for op in self.operations if op.operation_kind == "pour_water")
        if not self.frame.rgb or len(ids) != len(set(ids)) or not required <= set(ids):
            raise ValueError("arm_assignment_visual_evidence_missing")
        operation_ids = [op.operation_id for op in self.operations]
        if len(operation_ids) != len(set(operation_ids)):
            raise ValueError("arm_assignment_operation_coverage_invalid")
        return self


    def pour_image_distances(self):
        """Compare both role pairings using bbox centers in the same camera's pixels."""
        centers = {}
        for box in self.frame.instance_boxes:
            top, left, bottom, right = box.bbox
            centers[box.scene_object_id] = ((left + right) * self.frame.width / 2000,
                                            (top + bottom) * self.frame.height / 2000)
        comparisons = {}
        for op in self.operations:
            if op.operation_kind != "pour_water":
                continue
            choices = []
            for source_arm, receiver_arm in (("left", "right"), ("right", "left")):
                to_source = dist(centers[self.arm_labels[source_arm]], centers[op.source])
                to_cup = dist(centers[self.arm_labels[receiver_arm]], centers[op.destination])
                choices.append({"source_arm": source_arm, "receiver_arm": receiver_arm,
                                "source_distance_px": round(to_source, 1),
                                "receiver_distance_px": round(to_cup, 1),
                                "total_distance_px": round(to_source + to_cup, 1)})
            comparisons[op.operation_id] = choices
        return comparisons
