"""Isolated dual fast path. One utterance, one embedding, at most one transition to C+D."""

from __future__ import annotations
import time
from concurrent.futures import ThreadPoolExecutor
import httpx
from paths46 import B, ms, digest
from transfer import roles
from robot_agent_brain.v4.catalog import TaskSkillCatalog
from slots46 import Abstain, Names, decode, _norm
from edit46 import Binder
from route46 import Heads, gate_reason, trial
from grounding.fast.slots import TruthSlots
from protocol45 import compile_one, mock_clear
from robot_agent_brain.context_v3.manifest import direct
from robot_agent_brain.v4.light_truth import object_table, as_turn, verify_compiled
from robot_agent_brain.web.protocol import digest as scene_digest
from robot_agent_brain.scene.colors import instance_color_evidence, HEX_TO_NAME
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.scene_graph import world_transform


def reason(exc):
    return str(exc).splitlines()[0].split(":")[0].strip()[:100] or type(exc).__name__


class Engine:
    """One persistent CPU Stanza parser. Only the JEV HTTP request runs in a worker."""

    def __init__(self, app):
        roles.PROJECT = B  # frozen V4.5 config is no longer relative to its source tree
        self.heads = Heads()
        self.parser = TruthSlots().configure(False)
        self.names = Names(app.pipeline.asset_catalog)
        self.binder = Binder(app, self.names)
        self.pool = ThreadPoolExecutor(1)

    def close(self):
        self.pool.shutdown()
        self.heads.client.close()

    def parse(self, text, trace, *, forced=None, compare=False):
        start = time.perf_counter()
        if not text.strip() or len(text) > 256:
            raise Abstain("length_limit")
        self.parser.trace = {}
        if not forced:

            def read():
                t = time.perf_counter()
                vec = self.heads.vector(text)
                embed = ms(t)
                gate = self.heads.read(text, vec)
                gate.update(embedding_calls=1, embedding_ms=embed, jev_ms=ms(t))
                return gate, vec

            future = self.pool.submit(read)
        try:
            t = time.perf_counter()
            tokens = self.parser.parse(_norm(text.strip()))
        finally:
            trace["stanza_ms"] = ms(t)
            if not forced:
                gate, vec = future.result()
                trace["gate"] = gate
                if compare:
                    t = time.perf_counter()
                    trace["old_gate"] = self.heads.read(text, vec, old=True)
                    trace["comparison_ms"] = ms(t)
            else:
                gate = dict(lane="edit", operation=forced, embedding_calls=0)
                trace["gate"] = gate
            trace["semantic_ms"] = ms(start)
            trace["ud"] = self.parser.trace
        return gate, tokens

    def edit(self, text, operation, tokens, scene, trace, next_id=None):
        t = time.perf_counter()
        try:
            slots = decode(operation, text, tokens, self.names, trace)
            trace["slots"] = slots.public()
        finally:
            trace["semantic_ms"] += ms(t)
        sc, turn, fence = self.binder.compile(slots, text, scene, trace)
        doc = self.binder.preview(sc, turn, fence, trace, next_id=next_id if scene.objects else None)
        return turn, fence, doc

    def robot(self, text, task, tokens, obs, arms, trace, feedback, *, geometry=False, scene_path=None):
        t = time.perf_counter()
        self.parser.configure(False)
        self.parser.trace = dict(tokens=[vars(w) for w in tokens])
        try:
            params = self.parser._ground(task, _norm(text.strip()), tokens, obs["objects"], arms)
            if params.get("m") == "visual":
                params["desc"] = text.strip()
            trace["parameters"] = params
        finally:
            trace["robot_slots"] = self.parser.trace
            trace["slot_ms"] = ms(t)
            trace["semantic_ms"] += trace["slot_ms"]
        t = time.perf_counter()
        try:
            effective = dict(params)
            if scene_path and params.get("r") == "near":
                import footprints45
                from paths46 import BASE

                footprints45._ASSETS = BASE.parent / "ObjectLibraryServer/data/models"
                resolved = footprints45.choose_near(scene_path, params["s"], params["d"])
                if resolved:
                    trace["near"] = resolved
                    effective["r"] = resolved["relation"]
            preview = compile_one(task, effective, obs, arms, text, feedback, geometry=geometry)
            if preview["executed"] or preview["dispatchable"]:
                raise AssertionError("motion_forbidden")
            trace["robot_preview"] = preview
            return preview
        finally:
            trace["compile_ms"] = ms(t)

    def scene_table(self, scene):
        rows, mapping, arms = object_table(scene)
        index = SceneIndex(scene)
        normalized = []
        facts = self.binder.editor._facts(self.binder.defaults)

        def rect(key):
            return facts.bounds(facts.asset(index.object(key), scene), world_transform(scene, key))

        support = self.binder.editor._default_surface_id(scene, self.binder.defaults)
        lo, hi = rect(support)

        def project(k, x):
            # Same view convention as V4.5. Derived from world bounds, not a camera projection.
            return round(1000 * (x - lo[k]) / (hi[k] - lo[k]), 3)

        for row in rows:
            key = mapping[row["id"]]
            asset = next(
                (a for a in self.names.by_key.values() if a.metadata_ref == index.metadata_ref(key)), None
            )
            info = instance_color_evidence(index, index.object(key), self.binder.assets)
            item = dict(row)
            item.update(
                kind=row["name"],
                label=getattr(asset, "display_name_chinese", None) or row["name"],
                aliases=list(getattr(asset, "aliases", ()) or []),
            )
            if info and len(info[0]) == 1:
                item["color"] = HEX_TO_NAME.get(info[0][0], info[0][0])
            item["position"] = list(world_transform(scene, key).position)
            minimum, maximum = rect(key)
            item["bbox_2d"] = [project(i, b[i]) for b in (minimum, maximum) for i in range(2)]
            if key == support:
                item["aliases"] += ["table", "桌子", "桌面", "tabletop"]
            normalized.append(item)
        return (
            dict(objects=normalized, observation_id="truth-" + digest(scene.raw_document())[:24]),
            mapping,
            arms,
        )


class Dual:
    """Scoped hook at the existing pre-decomposition boundary. No extra retry loop."""

    def __init__(self, lab, engine):
        self.lab = lab
        self.engine = engine
        self.trace = {"lane": "full", "attempts": 0}

    def __call__(self, service, session, request, view):
        log = self.trace
        log["attempts"] += 1
        if log["attempts"] != 1 or service.config.execution_enabled or service is not self.lab.svc:
            raise AssertionError("experiment_frame")
        skip = gate_reason(session, request, view)
        if skip:
            log.update(reason=skip)
            return
        scene = service.validate_scene(request.scene, session)
        if scene_digest(scene) != request.sceneDigest or (
            session.scene and scene_digest(session.scene) != request.sceneDigest
        ):
            raise ValueError("scene_version_conflict")
        text = view.current
        start = time.perf_counter()
        try:
            g, tokens = self.engine.parse(text, log)
            lane = g["lane"]
            if lane == "full":
                raise Abstain(g["reason"])
            run = trial(session, request, view, g["domain"])
            (part,) = run.program.actions
            op = g["operation"]
            if lane == "edit":
                turn, fence, _ = self.engine.edit(text, op, tokens, scene, log, self.lab.world.next_id)
                run.audit(part, turn)
                self.lab.world.expected = fence
                session.fusion_context.update(direct_turn=turn, cd_requested=False)
            elif lane == "robot":
                if not scene.objects:
                    raise Abstain("platform_required")
                obs, ids, arms = self.engine.scene_table(scene)
                if not 1 <= arms <= 2:
                    raise Abstain("unsupported_platform")
                # This harness uses explicitly empty test hands only after session eligibility.
                proposal = self.engine.robot(
                    text, op, tokens, obs, arms, log, mock_clear(obs, arms), geometry=True
                )
                turn, bound = as_turn(text, proposal["plan"], obs["objects"], ids, arms)
                roles_in_order = TaskSkillCatalog.by_name[op].roles
                for entity, role in zip(turn.task_intent.entities, roles_in_order, strict=True):
                    identifier = bound["skills"][0][role]
                    if identifier != ids[entity.view_index + 1]:
                        raise Abstain("identity_mismatch")
                    entity.scene_object_ids = [identifier]
                skill = direct.expected_skill(turn)
                run.audit(part, turn)
                if proposal["requires_point"]:
                    raise Abstain("frame_required")
                command = direct._preview(session, scene, turn, skill)
                verify_compiled(command, bound)
                log.update(signature=command, bound=bound)
                session.fusion_context.update(
                    direct_turn=turn, direct_signature=command, cd_requested=False
                )
            else:
                raise ValueError("unknown_lane")
            session.fusion_context["direct_router"] = dict(
                outcome="direct", skill=op, head="v4.6", extra_u=0
            )
            log.update(lane=lane, operation=op)
            return run
        except (ValueError, LookupError, Abstain, httpx.HTTPError) as exc:
            why = reason(exc)
            log.update(reason=why, detail=str(exc)[:400])
            if why in {
                "grounding_missing",
                "scene_edit_layout_collision",
                "scene_edit_workspace_exceeded",
                "scene_edit_property_unsupported",
                "capability_recolor_unsupported",
                "scene_edit_transform_collision",
                "asset_not_found",
                "asset_catalog_key_invalid",
                "scene_edit_properties_unsupported",
                "scene_object_ids_exhausted",
                "scene_edit_on_reference_not_support",
            }:
                log["lane"] = "diagnostic"
                if isinstance(exc, ValueError):
                    raise
                raise ValueError(why + ": no current instance satisfies the supplied conditions") from exc
            return None
        finally:
            log["preflight_ms"] = ms(start)
