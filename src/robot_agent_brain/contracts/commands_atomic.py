"""Control atomic-skill dialect (skill.md): the executable command document.

Brain's semantic skills stay internal; this is the only shape the control
runtime accepts.  Parameter names, units and defaults mirror the control
specification exactly and are never invented here.
"""
from __future__ import annotations

import json
import math
from enum import StrEnum
from typing import Any, Literal, Union

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .scene import SceneId

NamedTarget = Literal["home", "end_effector"]
PlanningMethod = Literal["joint", "linear"]
MoveRelation = Literal["above", "below", "front", "behind", "left", "right"]
PutRelation = Literal["at", "front", "behind", "left", "right", "above", "below"]
PoseAxis = Literal["+z", "-z", "+x", "-x", "+y", "-y"]


class AtomicSkillName(StrEnum):
    APPROACH = "approach"
    PICK = "pick"
    LIFT_UP = "lift_up"
    RETREAT = "retreat"
    MOVE_TO = "move_to"
    PUT = "put"
    PULL = "pull"
    PUSH = "push"
    RELEASE = "release"
    GRASP = "grasp"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _finite(value, field):
    if not math.isfinite(value):
        raise ValueError(f"atomic_command_invalid: {field} must be finite")
    return value


class SearchParameters(StrictModel):
    """Approach/retreat pre-point search ladder, in metres."""
    min_distance: float = Field(gt=0)
    max_distance: float = Field(gt=0)
    step: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_ladder(self):
        _finite(self.min_distance, "min_distance")
        _finite(self.max_distance, "max_distance")
        _finite(self.step, "step")
        if self.min_distance > self.max_distance:
            raise ValueError("atomic_command_invalid: search min_distance exceeds max_distance")
        return self


class ApproachParameters(StrictModel):
    """Omitted ``search`` means the control ladder 0.10 down to 0.02 m by 5 mm."""
    target: SceneId
    search: SearchParameters | None = None


class PickParameters(StrictModel):
    target: SceneId
    hold_force: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_force(self):
        if self.hold_force is not None:
            _finite(self.hold_force, "hold_force")
        return self


class LiftUpParameters(StrictModel):
    """No target: the lift starts at the current end-effector pose."""
    distance: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_distance(self):
        if self.distance is not None:
            _finite(self.distance, "distance")
        return self


class RetreatParameters(StrictModel):
    """Omitted ``search`` means the control ladder 0.10 down to 0.03 m by 5 mm."""
    target: SceneId
    search: SearchParameters | None = None
    pose_axis: PoseAxis | None = None


class MoveToParameters(StrictModel):
    target: Union[SceneId, NamedTarget]
    planning_method: PlanningMethod | None = None
    relation: MoveRelation | None = None
    distance_m: float | None = Field(default=None, ge=0)
    keep_end_effector_orientation: bool | None = None

    @model_validator(mode="after")
    def validate_offset(self):
        if self.distance_m is not None:
            _finite(self.distance_m, "distance_m")
        if self.distance_m is not None and self.relation is None:
            raise ValueError("atomic_command_invalid: distance_m requires relation")
        if self.target == "end_effector" and self.planning_method not in (None, "linear"):
            raise ValueError("atomic_command_invalid: end_effector moves require a linear path")
        return self


class PutParameters(StrictModel):
    """Omitted ``relation`` means the destination's own internal placement.

    ``above`` and ``below`` are the two relations the control resolves without
    perception: it offsets the destination's own box along world Z and releases
    the object in the air, so they need no visible support surface.
    """
    target: SceneId
    relation: PutRelation | None = None
    distance_m: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_relative_placement(self):
        if self.distance_m is not None:
            _finite(self.distance_m, "distance_m")
            if self.relation in (None, "at"):
                raise ValueError("atomic_command_invalid: distance_m requires a relative direction")
        return self


class GraspStrategy(StrictModel):
    close_width: float = Field(ge=0)


class GraspConstraints(StrictModel):
    maximum_force: float = Field(gt=0)


class GraspParameters(StrictModel):
    target: SceneId
    strategy_params: GraspStrategy
    constraints: GraspConstraints


class ReleaseStrategy(StrictModel):
    open_width: float = Field(ge=0)


class ReleaseParameters(StrictModel):
    """Open the gripper where it stands.

    The target is the scene id of the object being let go; the control performs
    no motion and no support check -- it unbinds, opens and lets the physics
    settle, which is what an in-plane landing needs.
    """
    target: SceneId
    strategy_params: ReleaseStrategy | None = None


DEFAULT_LINEAR_STROKE_M = 0.15


class PullPushParameters(StrictModel):
    """A straight pull/push from the measured end-effector pose; the drawer is
    already held, so there is no ``target``, and the gripper keeps holding after the stroke.

    The direction comes from the control's calibrated push/pull axes, so the
    removed ``frame`` field must not appear: the control rejects it outright.
    """
    distance: float = Field(gt=0)
    direction: list[float] | None = None

    @model_validator(mode="after")
    def validate_stroke(self):
        _finite(self.distance, "distance")
        if self.direction is not None:
            if len(self.direction) != 3 or not all(math.isfinite(value) for value in self.direction):
                raise ValueError("atomic_command_invalid: direction must be three finite numbers")
            if not any(self.direction):
                raise ValueError("atomic_command_invalid: direction must be non-zero")
        return self


PARAMETER_TYPES = {
    AtomicSkillName.APPROACH: ApproachParameters,
    AtomicSkillName.PICK: PickParameters,
    AtomicSkillName.LIFT_UP: LiftUpParameters,
    AtomicSkillName.RETREAT: RetreatParameters,
    AtomicSkillName.MOVE_TO: MoveToParameters,
    AtomicSkillName.PUT: PutParameters,
    AtomicSkillName.PULL: PullPushParameters,
    AtomicSkillName.PUSH: PullPushParameters,
    AtomicSkillName.RELEASE: ReleaseParameters,
    AtomicSkillName.GRASP: GraspParameters,
}


class AtomicCommand(StrictModel):
    command_id: str = Field(min_length=1)
    arm: Literal["single"] = "single"
    depends_on: list[str] = Field(default_factory=list, max_length=0)
    skill_name: AtomicSkillName
    parameters: Union[ApproachParameters, PickParameters, LiftUpParameters, RetreatParameters,
                      MoveToParameters, PutParameters, PullPushParameters, ReleaseParameters, GraspParameters]

    @model_validator(mode="before")
    @classmethod
    def typed_parameters(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        try:
            kind = AtomicSkillName(data.get("skill_name"))
        except ValueError:
            # An invented skill name must surface as the field's own enum error;
            # the stage maps that code to "the model used an unknown skill".
            return data
        params = data.get("parameters", {})
        if isinstance(params, BaseModel):
            params = params.model_dump(mode="json", exclude_none=True)
        data["parameters"] = PARAMETER_TYPES[kind].model_validate(params)
        return data


class PickupTaskParameters(PickParameters):
    distance: float | None = Field(default=None, gt=0)
    close_speed: float | None = Field(default=None, gt=0)


class PlaceTaskParameters(PutParameters):
    return_to_pickup: str | None = Field(default=None, min_length=1)


class TransferTaskParameters(StrictModel):
    PickUp: PickupTaskParameters
    PlaceOn: PlaceTaskParameters


class HandleTaskParameters(StrictModel):
    target: SceneId
    link: str = Field(min_length=1)
    hold_force: float | None = Field(default=None, gt=0)
    distance: float | None = Field(default=None, gt=0)
    direction: tuple[float, float, float] | None = None
    angle_deg: float | None = None

    @model_validator(mode="after")
    def valid_travel(self):
        if (self.distance is None) == (self.angle_deg is None) or self.angle_deg == 0:
            raise ValueError("handle task requires exactly one nonzero travel")
        return self


class PourTaskParameters(StrictModel):
    source: SceneId
    target: SceneId
    receive_distance_m: float | None = Field(default=None, gt=0)
    clearance_m: float | None = Field(default=None, gt=0)
    start_tilt_deg: float | None = None
    pour_tilt_deg: float | None = None
    tilt_step_deg: float | None = Field(default=None, gt=0)
    pour_speed_deg_s: float | None = Field(default=None, gt=0)
    pour_hold_time_s: float | None = Field(default=None, ge=0)
    gripper_configuration: Literal["opposed", "orthogonal"] | None = None


TASK_PARAMETERS = {"PickUp": PickupTaskParameters, "PlaceOn": PlaceTaskParameters,
                   "PickAndPlace": TransferTaskParameters, "Open": HandleTaskParameters,
                   "Close": HandleTaskParameters, "Pour": PourTaskParameters}


class ControlTaskCommand(StrictModel):
    command_id: str = Field(min_length=1)
    skill_name: Literal["PickUp", "PlaceOn", "PickAndPlace", "Open", "Close", "Pour", "move_to"]
    parameters: PickupTaskParameters | PlaceTaskParameters | TransferTaskParameters | HandleTaskParameters | PourTaskParameters | MoveToParameters
    arm: Literal["arm1", "arm2", "both"] | None = None
    pouring_arm: Literal["arm1", "arm2"] | None = None
    receiving_arm: Literal["arm1", "arm2"] | None = None
    depends_on: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def bind_parameters(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        skill = data.get("skill_name")
        model = MoveToParameters if skill == "move_to" else TASK_PARAMETERS.get(skill)
        if model:
            data["parameters"] = model.model_validate(data.get("parameters", {}))
        return data

    @model_validator(mode="after")
    def check_arm_roles(self):
        if self.skill_name == "Pour":
            if self.arm or not self.pouring_arm or not self.receiving_arm or self.pouring_arm == self.receiving_arm:
                raise ValueError("Pour requires two distinct arm roles")
            if self.parameters.source == self.parameters.target:
                raise ValueError("Pour requires distinct source and target")
        elif self.pouring_arm or self.receiving_arm or not self.arm:
            raise ValueError("command requires an arm")
        if self.arm == "both" and (self.skill_name != "move_to" or self.parameters.target != "home"):
            raise ValueError("both arms may only move home together")
        return self


class AtomicCommandsFile(StrictModel):
    schema_version: Literal["2.0"] = "2.0"
    request_id: str = Field(min_length=1)
    scene_id: SceneId
    scene_version: int = Field(strict=True, ge=0)
    # Optional only for historical replay; live session export binds this to
    # the committed, lossless Scene rather than a model-predicted snapshot.
    scene_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    commands: list[AtomicCommand | ControlTaskCommand] = Field(min_length=1)
    # Brain/bridge context for selecting the robot assembled in the Scene.
    # The control runner may ignore this metadata because it derives the
    # concrete kinematic model from the scene document, but retaining it in the
    # request makes configuration loss observable and prevents a fixed UR5e
    # fallback in downstream adapters.
    runtime_context: dict[str, Any] | None = None

    @model_validator(mode="after")
    def unique_command_ids(self):
        identifiers = [command.command_id for command in self.commands]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("atomic_command_invalid: command_id values must be unique")
        return self


class AtomicCommandDraft(StrictModel):
    """The planning round answers with only the command list.

    ``request_id``, ``scene_id`` and ``scene_version`` belong to Python: making the
    model echo them adds a hallucination surface without adding information.
    """
    commands: list[AtomicCommand] = Field(min_length=1)

    @classmethod
    def single_arm_schema(cls) -> dict:
        """Project the same skill → parameter type used by AtomicCommand.

        A union of parameters independent of the skill is insufficient for
        constrained decoding. Arm and dependencies belong to the exporter.
        This is only the model's wire schema, never the Control contract.
        """
        schema = cls.model_json_schema()
        definitions = schema["$defs"]
        command = definitions["AtomicCommand"]
        definitions.pop("AtomicSkillName")
        definitions["AtomicCommand"] = {"anyOf": [
            {
                **command,
                "properties": {
                    "command_id": command["properties"]["command_id"],
                    "skill_name": {"type": "string", "const": skill.value},
                    "parameters": {"$ref": f"#/$defs/{parameters.__name__}"},
                },
            }
            for skill, parameters in PARAMETER_TYPES.items()
        ]}
        return schema


def canonical_atomic_commands(commands: AtomicCommandsFile) -> dict[str, Any]:
    """The sole wire representation of the atomic dialect."""
    payload = commands.model_dump(mode="json", exclude_none=True)
    AtomicCommandsFile.model_validate(payload)
    json.dumps(payload, allow_nan=False)
    Draft202012Validator(AtomicCommandsFile.model_json_schema()).validate(payload)
    return payload
