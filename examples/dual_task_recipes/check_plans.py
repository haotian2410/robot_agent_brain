"""Replay or ask Qwen for the four isolated planning examples, without dispatch."""
import argparse
import json
import tempfile
from pathlib import Path

from robot_agent_brain.adapters.local_asset_catalog import LocalAssetCatalog
from robot_agent_brain.adapters.local_scene_platform import LocalScenePlatform
from robot_agent_brain.contracts.control_skill_contract import ControlSkillContract
from robot_agent_brain.contracts.robot_profile import RobotProfileRegistry
from robot_agent_brain.contracts.robot_setup import RobotRuntimeState
from robot_agent_brain.contracts.scene import parse_scene_document
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.models.task_understanding import TaskParseWireOutput
from robot_agent_brain.pipeline import BrainPipeline
from robot_agent_brain.session.brain_session import BrainSession

DIRECTORY = Path(__file__).resolve().parent
NAMES = ("PickTransmit", "PutTransmit", "HoldTransmit", "PourWater")


def read(name):
    return json.loads((DIRECTORY / (name + ".json")).read_text(encoding="utf-8"))


class ExampleUnderstanding:
    def __init__(self, case):
        self.case = case

    def understand_turn(self, request):
        if request.instruction != self.case["instruction"]:
            raise ValueError("example_instruction_mismatch")
        return TaskParseWireOutput.model_validate(self.case["understanding"]).to_brain_turn(request.instruction)


def make_session(case, facts_path, provider=None):
    registry = RobotProfileRegistry.model_validate(read("profile"))
    scene = parse_scene_document(read("scene")).view
    pipeline = BrainPipeline(provider or ExampleUnderstanding(case), LocalAssetCatalog([]),
                             skill_planning_provider=provider, planner_mode="qwen" if provider else "recipe",
                             control_skill_contract=ControlSkillContract.model_validate(read("control_contract")),
                             cooperation_facts_path=facts_path, aliases=read("aliases"), catalog_for_provider=False)
    session = BrainSession(scene, pipeline, LocalScenePlatform(), robot_profiles=registry)
    session.bind_imported_profile(registry.resolve_scene(scene))
    session.confirm_robot_state(RobotRuntimeState.model_validate(case["initial_runtime"]), scene_id=scene.scene_id,
                                scene_version=scene.scene_version, robot_setup_revision=session.robot_setup_revision,
                                source="simulated")
    return session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", help="OpenAI-compatible Qwen endpoint for live D/U/skill planning")
    parser.add_argument("--model")
    parser.add_argument("--case", choices=NAMES)
    args = parser.parse_args()
    if bool(args.base_url) != bool(args.model):
        parser.error("--base-url and --model must be provided together")
    for name in (args.case,) if args.case else NAMES:
        case = read(name)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "facts.json"
            path.write_text(json.dumps(case["control_facts"]), encoding="utf-8")
            provider = QwenHTTPProvider(args.base_url, args.model, live_catalog=False) if args.model else None
            session = make_session(case, path, provider)
            if provider:
                from robot_agent_brain.models.task_decomposition import TaskDecompositionRequest, execution_segments
                decomposition = provider.decompose(TaskDecompositionRequest(
                    instruction=case["instruction"], scene_context=session.pipeline._understanding_scene_context(session.scene)))
                segments, _ = execution_segments(decomposition.steps)
                if len(segments) != 1 or segments[0].kind != "robot_task":
                    raise ValueError(f"{name}: unexpected decomposition {segments}")
            result = session.run_task(case["commands"]["request_id"], case["instruction"])
            actual = result.commands.model_dump(mode="json") if result.commands else None
            if actual != case["commands"]:
                raise ValueError(f"{name}: plan mismatch ({result.status}, {result.task_intent})")
            print(f"{name}  {len(actual['commands'])} commands  plan_ready  executed=false", flush=True)


if __name__ == "__main__":
    main()
