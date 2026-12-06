"""Brain-owned task graphs and request-scoped cooperation evidence."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .strict_json import validate_json


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RecipeCall(StrictModel):
    skill: str = Field(min_length=1)
    arm: Literal["current", "primary", "other"] = "current"
    # $name substitutes a declared input. Other values are literal Control parameters.
    arguments: dict = Field(default_factory=dict)


class TaskRecipe(StrictModel):
    mode: Literal["single", "dual"]
    inputs: list[str]
    steps: list[RecipeCall] = Field(min_length=1)


def validate_recipes(recipes, skills, *, roots=None):
    """Validate selected Brain graphs and their reachable subgraphs against registered leaves."""
    checked = set()

    def visit(name, ancestors):
        if name in ancestors:
            raise ValueError("task_recipe_cycle: " + " -> ".join((*ancestors, name)))
        if name in checked:
            return
        recipe = recipes[name]
        if name in skills or not name or len(set(recipe.inputs)) != len(recipe.inputs):
            raise ValueError("task_recipe_signature_invalid: " + name)
        for step in recipe.steps:
            validate_json(step.arguments)
            if (recipe.mode == "single") != (step.arm == "current"):
                raise ValueError("task_recipe_arm_role_invalid: " + name)
            for value in step.arguments.values():
                if isinstance(value, str) and value.startswith("$") and value[1:] not in recipe.inputs:
                    raise ValueError("task_recipe_binding_missing: " + name + "." + value)
            if step.skill in recipes:
                child = recipes[step.skill]
                visit(step.skill, (*ancestors, name))
                if child.mode != "single" or set(step.arguments) != set(child.inputs):
                    raise ValueError("task_recipe_call_invalid: " + step.skill)
            elif step.skill not in skills:
                raise ValueError("task_recipe_leaf_unregistered: " + step.skill)
            else:
                skill = skills[step.skill]
                if skill.expansion_level != "atomic" or skill.object_parameters is None or skill.holding_effect is None:
                    raise ValueError("task_recipe_leaf_contract_incomplete: " + step.skill)
                schema = skill.parameters_schema
                if not set(schema.get("required", [])) <= set(step.arguments):
                    raise ValueError("task_recipe_parameter_missing: " + step.skill)
                for key, value in step.arguments.items():
                    if key in skill.object_parameters and not (isinstance(value, str) and
                            (value.startswith("$") or (step.skill == "move_to" and key == "target" and value == "home"))):
                        raise ValueError("task_recipe_object_binding_required: " + step.skill + "." + key)
                    if key not in schema.get("properties", {}) and schema.get("additionalProperties") is False:
                        raise ValueError("task_recipe_parameter_unregistered: " + step.skill + "." + key)
        checked.add(name)

    for name in recipes if roots is None else roots:
        visit(name, ())


Arm = Literal["left", "right"]


class BrainTaskGraphs(StrictModel):
    revision: str = Field(min_length=1)
    graphs: dict[str, TaskRecipe]


def load_task_graphs():
    from importlib.resources import files
    source = files("robot_agent_brain.planning").joinpath("dual_task_graphs.json")
    return BrainTaskGraphs.model_validate_json(source.read_text(encoding="utf-8"))


class TransferEvidence(StrictModel):
    operation_id: str
    action: Literal["pick", "put"]
    request_arm: Arm
    object_id: int = Field(ge=0)
    # For put this is the requested final site. For pick it is the picked object.
    target_id: int = Field(ge=0)
    common_site: int = Field(ge=0)
    direct_reachable: bool
    assist_reachable: bool
    both_reach_common_site: bool


class CooperationFacts(StrictModel):
    request_id: str
    profile_id: str
    robot_setup_revision: int = Field(ge=0)
    skill_contract_revision: str
    scene_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    common_site: int | None = Field(default=None, ge=0)
    handoff_site: int | None = Field(default=None, ge=0)
    pour_site: int | None = Field(default=None, ge=0)
    # JSON object keys are scene object IDs encoded as decimal strings.
    return_sites: dict[str, int] = Field(default_factory=dict)
    home_arms: list[Arm] = Field(default_factory=list)
    guarantees: list[Literal["confirmed_receiver_grasp", "stable_pour_receiver"]] = Field(default_factory=list)
    transfers: list[TransferEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_observations(self):
        keys = [(x.operation_id, x.action, x.request_arm) for x in self.transfers]
        if len(set(keys)) != len(keys):
            raise ValueError("cooperation_evidence_duplicate")
        return self
