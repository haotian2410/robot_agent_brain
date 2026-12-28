"""Selection and postconditions for table-supported objects."""

from __future__ import annotations

import math
from dataclasses import dataclass

from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.geometry import world_bounds
from robot_agent_brain.scene.scene_graph import world_transform
from robot_agent_brain.web.protocol import validate_web_scene

from .binding import Binder, Fence, objects


@dataclass
class NewObjectCheck:
    """Verify requested initial conditions against the preview and the outgoing patch."""

    base: Fence
    binder: Binder
    initial_state: str | None
    region: str | None
    verified: bool = False

    def __call__(self, before, after):
        self.verified = False
        self.base(before, after)
        old = objects(before) or objects(self.base.base)
        (n,) = set(objects(after)) - old.keys()
        sc = validate_web_scene(after)
        idx = SceneIndex(sc)

        def bounds(key):
            return world_bounds(
                self.binder.assets.resolve(idx.metadata_ref(key), "model"),
                world_transform(sc, key),
            )

        lo, hi = bounds(n)
        if self.initial_state:
            # Scene emptiness only: no child, supported item or overlapping
            # movable instance. Do not infer liquid levels or internal physics.
            for obj in sc.objects:
                key = obj.object_id_in_scene
                if key == n:
                    continue
                if (
                    getattr(idx.transform(key), "parent", None) == n
                    or getattr(idx.semantic(key), "support", None) == n
                ):
                    raise ValueError("occupied_initial_state")
                if idx.metadata_type(key) != "model":
                    continue
                low, high = bounds(key)
                if all(
                    min(high[a], hi[a]) - max(low[a], lo[a]) > 1e-4 for a in range(3)
                ):
                    raise ValueError("initial_state_unproven")
        if self.region:
            tbl = self.binder.editor._default_surface_id(sc, self.binder.defaults)
            left, right = bounds(tbl)
            dx, dy = ((lo[k] + hi[k] - left[k] - right[k]) / 2 for k in (0, 1))
            signed = {"left": -dx, "right": dx, "front": dy, "back": -dy, "half": 1}
            ok = (
                math.hypot(dx, dy) <= 0.002
                if self.region == "center"
                else all(signed.get(t, -1) > 1e-6 for t in self.region.split("_"))
            )
            if not ok:
                raise ValueError("placement_region_unmet")
        self.verified = True
