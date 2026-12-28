"""Shared task layer. No atomic action graph or natural language parser."""

from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class Skill:
    name: str
    operation: str
    roles: tuple[str, ...]
    rule: str
    effect: str
    control: str | None
    arms: int = 1

    def control_mapping(self, mode, arms):
        """Protocol availability. The runtime gate must still authorize execution."""
        if mode != "sim_truth" or arms not in (1, 2) or arms < self.arms:
            return None
        if arms == 2 and self.effect in {"open", "close"}:
            return None
        return self.control


class TaskSkillCatalog:
    version = "task-skills.v4.1"
    entries = (
        Skill("PickUp", "grasp", ("item",), "空手拿起后继续持有", "acquire", "PickUp"),
        Skill(
            "PlaceOn",
            "release",
            ("item", "target"),
            "将当前持有物放到目标并松开",
            "release",
            "PlaceOn",
        ),
        Skill(
            "PickAndPlace",
            "pick_and_place",
            ("item", "target"),
            "空手完整搬运，放入封闭机构先打开",
            "transfer",
            "PickAndPlace",
        ),
        Skill("Open", "open", ("item",), "空手打开机构，已开时复用", "open", "Open"),
        Skill(
            "Close",
            "close",
            ("item",),
            "空手关上机构，仅在要求时调用",
            "close",
            "Close",
        ),
        Skill(
            "Pour",
            "pour",
            ("item", "target"),
            "单臂从源向静置容器倾倒，倒完持源",
            "pour",
            None,
        ),
        Skill(
            "PourWater",
            "pour_water",
            ("item", "target"),
            "双臂协作，分别持源和接收容器再倾倒",
            "cooperate",
            "Pour",
            2,
        ),
        Skill(
            "HandOver",
            "hold_transmit",
            ("item", "target"),
            "交出臂已持物，接收臂空闲，目标是交接点",
            "handover",
            None,
            2,
        ),
    )
    by_name = MappingProxyType({s.name: s for s in entries})
    by_operation = MappingProxyType({s.operation: s for s in entries})

    @classmethod
    def available(cls, arms):
        return tuple(s for s in cls.entries if s.arms <= arms)

    @classmethod
    def describe(cls, arms, *, compact=False):
        return "\n".join(
            s.name + ("" if compact else "(" + ",".join(s.roles) + ")") + " " + s.rule
            for s in cls.available(arms)
            if not compact or s.operation != "pour" or arms == 1
        )
