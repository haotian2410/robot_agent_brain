"""Per-arm sequences with explicit logical dependencies, not physical scheduling.

The file does not contain an expected operation set. Coverage against the
original request must therefore also be checked by the builder, not inferred
from the commands alone.
"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from pydantic.json_schema import SkipJsonSchema
from .strict_json import validate_json


SHARED_METADATA = frozenset({
    "execution_policy", "resource_groups", "hold_constraints", "sync_groups",
    "parallel_group", "parallel_required", "same_arm_group",
    "conditions", "preconditions", "effects",
})


class SequenceStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def reject_shared_metadata(cls, value):
        if isinstance(value, dict):
            forbidden = SHARED_METADATA.intersection(value)
            if forbidden:
                raise ValueError("commands_v41_shared_metadata_forbidden: " + ",".join(sorted(forbidden)))
        return value


class SequenceCommand(SequenceStrictModel):
    command_id: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*$")
    # Brain's provenance, also read from archived 4.1 requests. Never sent to Control.
    operation_id: SkipJsonSchema[Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*$")] | None] = Field(default=None, exclude=True)
    arm: Literal["left", "right"]
    skill_name: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*$")
    parameters: dict = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)

    @field_validator("parameters", mode="before")
    @classmethod
    def json_object(cls, value):
        if type(value) is not dict:
            raise ValueError("commands_v41_parameters_object_required")
        return validate_json(value)


class CommandsFileV41(SequenceStrictModel):
    schema_version: Literal["4.1"]
    request_id: str = Field(min_length=1)
    scene_id: int = Field(ge=0, strict=True)
    scene_version: int = Field(ge=0, strict=True)
    scene_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    robot_setup_revision: int = Field(ge=0, strict=True)
    skill_contract_revision: str = Field(min_length=1)
    commands: list[SequenceCommand] = Field(min_length=1)

    def command_operation_map(self):
        return [{"command_id": c.command_id, "operation_id": c.operation_id}
                for c in self.commands if c.operation_id is not None]

    def effective_dependencies(self):
        """Include the previous command of each arm when checking execution feedback."""
        previous = {}
        dependencies = {}
        for command in self.commands:
            predecessors = list(command.depends_on)
            if command.arm in previous:
                predecessors.append(previous[command.arm])
            dependencies[command.command_id] = predecessors
            previous[command.arm] = command.command_id
        return dependencies

    @model_validator(mode="after")
    def validate_sequences(self):
        by_id = {command.command_id: command for command in self.commands}
        if len(by_id) != len(self.commands):
            raise ValueError("commands_v41_duplicate_command_id")
        seen = set()
        operation_arms = {}
        closed_operations, active_by_arm = set(), {}
        for command in self.commands:
            arm, operation = command.arm, command.operation_id
            deps = command.depends_on
            if (len(set(deps)) != len(deps)
                    or any(key not in by_id or key == command.command_id for key in deps)):
                raise ValueError("commands_v41_dependency_reference_invalid")
            # A topological wire order also prevents cycles through implicit arm queues.
            if not seen.issuperset(deps):
                raise ValueError("commands_v41_dependency_not_topological")
            seen.add(command.command_id)
            # Historical requests listed earlier same-arm predecessors explicitly.
            # The queue already enforces every one of them.
            if any(by_id[key].arm == arm for key in deps):
                command = command.model_copy(update={"depends_on": [key for key in deps if by_id[key].arm != arm]})
                by_id[command.command_id] = command
            if operation is None:
                continue
            if operation_arms.setdefault(operation, arm) != arm:
                raise ValueError("commands_v41_operation_arm_changed")
            active = active_by_arm.get(arm)
            if active != operation:
                if operation in closed_operations:
                    raise ValueError("commands_v41_operation_sequence_invalid")
                if active is not None:
                    closed_operations.add(active)
                active_by_arm[arm] = operation
        self.commands = list(by_id.values())
        return self


def canonical_commands_v41(commands: CommandsFileV41) -> dict:
    validate_json(commands.model_dump(mode="python", exclude_none=True))
    checked = CommandsFileV41.model_validate(commands.model_dump(mode="json", exclude_none=True))
    return checked.model_dump(mode="json", exclude_none=True)
