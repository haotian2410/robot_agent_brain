"""Typed input and read models for the shared workspace graph.

A bare hand key with a null value is positive evidence of an empty gripper.
An absent hand key denotes absence of evidence.
"""

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.:-]{1,256}$")]
Text = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]
Num = Annotated[int, Field(ge=0, lt=2**63)]
Id = Annotated[int, Field(gt=0, lt=2**63)]
Arm = Literal["arm1", "arm2"]
Relation = Literal["on", "inside", "left", "right", "front", "behind", "near"]
OpenState = Literal["open", "closed", "unknown"]
Support = Literal["surface", "multiple_surfaces", "compartments", "unknown"]
Attributes = Annotated[dict[Key, Text | float | int | bool], Field(max_length=32)]
Appearance = Annotated[
    list[Annotated[int, Field(ge=0, le=255)]], Field(min_length=3, max_length=3)
]
ImageSize = Annotated[list[Id], Field(min_length=2, max_length=2)]


def _box(value):
    if value[0] >= value[2] or value[1] >= value[3]:
        raise ValueError("empty_box")
    return value


Box = Annotated[
    list[Annotated[int, Field(ge=0, le=1000)]],
    Field(min_length=4, max_length=4),
    AfterValidator(_box),
]


class Pose(Record):
    frame_id: Key
    xyz_m: Annotated[list[float], Field(min_length=3, max_length=3)]
    quaternion_xyzw: (
        Annotated[list[float], Field(min_length=4, max_length=4)] | None
    ) = None


class Location(Record):
    region_id: Key | None = None
    relation: Relation | None = None
    target: Id | None = None
    pose: Pose | None = None
    nav_ref: Key | None = None

    @model_validator(mode="after")
    def check_target(self):
        local = getattr(self, "target_local_id", None)
        if int(self.target is not None) + int(local is not None) != int(
            self.relation is not None
        ):
            raise ValueError("invalid_relation_target")
        return self


class ObservedLocation(Location):
    target_local_id: Id | None = None


class Held(Record):
    relation: Literal["held_by"]
    robot_id: Key
    arm: Arm
    region_id: Key | None


class Surface(Record):
    layer: Id | None = None
    bbox_2d: Box


class Object(Record):
    local_id: Id
    entity_id: Id | None = None
    label: Text
    kind: Text
    aliases: Annotated[list[Text], Field(max_length=64)] | None = None
    bbox_2d: Box
    attributes: Attributes = Field(default_factory=dict)
    color: Text | None = None
    support: Support | None = None
    surfaces: Annotated[list[Surface], Field(max_length=64)] | None = None
    open_state: OpenState | None = None
    appearance: Appearance | None = None
    mask_ref: Key | None = None
    location: ObservedLocation | None = None


class Observation(Record):
    observation_id: Key
    camera_id: Num
    objects: Annotated[list[Object], Field(max_length=512)]
    region_id: Key | None = None
    reuse: bool = False
    image_ref: Key | None = None
    image_size: ImageSize | None = None


class Navigation(Record):
    region_id: Key
    region_label: Text | None = None
    pose: Pose | None = None
    nav_ref: Key | None = None


class Hands(Record):
    hands: Annotated[dict[Arm, Id | None], Field(min_length=1, max_length=2)]


class EntityRef(Record):
    entity_id: Id


class Grasp(EntityRef):
    arm: Arm
    holding: Literal[True] = True


class Placement(EntityRef):
    arm: Arm
    target: Id
    relation: Relation
    region_id: Key | None = None
    pose: Pose | None = None


class Mechanism(EntityRef):
    open_state: OpenState


class Failure(Record):
    entity_id: Id | None = None
    arm: Arm | None = None
    reason: Text | None = None


class Correction(EntityRef):
    label: Text | None = None
    kind: Text | None = None
    attributes: Attributes | None = None
    location: Location | None = None
    open_state: OpenState | None = None
    # A bad match can be moved to a verified identity without reusing an ID.
    reassign_to: Id | None = None
    reason: Text | None = None


class Envelope(Record):
    event_id: Key
    source: Literal["brain", "control"]
    robot_id: Key
    request_id: Key | None = None
    command_id: Key | None = None
    base_revision: Num
    sequence: Num | None = None


class ObservationEvent(Envelope):
    event_type: Literal["observation"]
    changes: Observation


class NavigationEvent(Envelope):
    event_type: Literal["navigation_confirmed"]
    changes: Navigation


class HandsEvent(Envelope):
    event_type: Literal["hands_confirmed"]
    changes: Hands


class GraspEvent(Envelope):
    event_type: Literal["grasp_confirmed"]
    changes: Grasp


class PlacementEvent(Envelope):
    event_type: Literal["placement_confirmed"]
    changes: Placement


class MechanismEvent(Envelope):
    event_type: Literal["mechanism_confirmed"]
    changes: Mechanism


class FailureEvent(Envelope):
    event_type: Literal["execution_failed"]
    changes: Failure


class CorrectionEvent(Envelope):
    event_type: Literal["entity_corrected"]
    changes: Correction


class RemovalEvent(Envelope):
    event_type: Literal["entity_removed"]
    changes: EntityRef


class InvalidatedEvent(Envelope):
    event_type: Literal["view_invalidated"]
    changes: Record


WorldEvent = TypeAdapter(
    Annotated[
        ObservationEvent
        | NavigationEvent
        | HandsEvent
        | GraspEvent
        | PlacementEvent
        | MechanismEvent
        | FailureEvent
        | CorrectionEvent
        | RemovalEvent
        | InvalidatedEvent,
        Field(discriminator="event_type"),
    ]
)


class ObservedAt(Record):
    robot_id: Key
    observation_id: Key
    camera_id: Num
    local_id: Id
    bbox_2d: Box
    image_ref: Key | None = None
    mask_ref: Key | None = None
    surfaces: list[Surface] | None = None
    at_ns: Id


class Entity(EntityRef):
    observed_kind: Text | None = None
    observed_label: Text | None = None
    identity_source: Key | None = None
    location_source: Key | None = None
    mechanism_source: Key | None = None
    association_reason: Key | None = None
    identity_candidates: list[Id] | None = None
    observed_color: Text | None = None
    color_conflict: bool = False
    kind: Text
    aliases: Annotated[list[Text], Field(max_length=64)] | None = None
    label: Text
    attributes: Attributes
    location: Location | Held
    previous_location: Location | None = None
    state: Literal["confirmed", "unverified", "removed"]
    appearance: Appearance | None = None
    last_observation: ObservedAt
    open_state: OpenState | None = None
    support: Support | None = None
    color: Text | None = None
    corrected_to: Id | None = None


class Pending(Record):
    conflicts: dict[Key, Key] = Field(default_factory=dict)
    detection: Object | None = None
    reviewed: bool = False
    local_id: Id
    candidates: list[Id]
    reason: Key


class Robot(Record):
    region_id: Key | None
    hands: dict[Arm, Id | None]
    observation_id: Key | None
    camera_id: Num | None
    image_ref: Key | None
    image_size: ImageSize | None
    visible_ids: list[Id]
    pending: list[Pending]
    pose: Pose | None


class WorldSnapshot(Record):
    world_id: Key
    mode: Literal["real", "sim_vision"]
    world_revision: Num
    retired: bool
    entities: list[Entity]
    robots: dict[Key, Robot]
    regions: dict[Key, Navigation]
