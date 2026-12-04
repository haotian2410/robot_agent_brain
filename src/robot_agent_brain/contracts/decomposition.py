"""One utterance as an ordered sequence of ordinary turns."""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

class SubtaskKind(StrEnum):
    SCENE_EDIT = "scene_edit"
    SCENE_LAYOUT = "scene_layout"
    ROBOT_TASK = "robot_task"
    SCENE_QUERY = "scene_query"


class Subtask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: SubtaskKind
    instruction: str = Field(min_length=1)

    @model_validator(mode="after")
    def trimmed(self):
        self.instruction = self.instruction.strip()
        if not self.instruction:
            raise ValueError("decomposition_step_instruction_empty")
        return self


class TaskDecomposition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[Subtask] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def discard_legacy_observation_hint(cls, value):
        """Read old wire documents without making the hint part of the contract.

        Older Qwen responses may still contain ``requires_fresh_observation``.
        It was a Brain-side policy decision, not a controller capability, so it
        is deliberately ignored during compatibility loading.
        """
        if isinstance(value, dict) and isinstance(value.get("steps"), list):
            value = dict(value)
            value["steps"] = [
                ({k: v for k, v in step.items() if k != "requires_fresh_observation"}
                 if isinstance(step, dict) else step)
                for step in value["steps"]
            ]
        return value

    @property
    def composite(self) -> bool:
        return len(self.steps) > 1
