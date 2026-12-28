"""Isolated one-request runner: no service hooks, control dispatch or task database."""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmark45 import fill
from footprints45 import choose_near
from graph_state import VisualGraph
from graph_vlm import observe
from heads45 import Heads
from params45 import Generator
from protocol45 import compile_one
from shared45 import R, digest, read, save


class OneTask:
    def __init__(
        self,
        session,
        mode,
        arms=1,
        model="stanza",
        classifier="single",
        *,
        recognize=None,
        root=None,
    ):
        if (
            classifier not in ("single", "original")
            or model not in ("stanza", "06", "4b")
            or mode not in ("sim_truth", "sim_vision", "real")
            or arms not in (1, 2)
        ):
            raise ValueError("invalid_planner_configuration")
        self.dir = Path(root or R / "runtime/interactive") / digest(session)[:20]
        self.mode, self.model, self.classifier, self.arms = (
            mode,
            model,
            classifier,
            arms,
        )
        self.heads = Heads()
        self.graph = (
            None
            if mode == "sim_truth"
            else VisualGraph(self.dir / "world.json", session, mode, arms)
        )
        self.recognize = recognize or (
            lambda path, local: observe(
                path,
                self.dir / "observations" / digest([time.time_ns(), local]),
                local=local,
            )
        )
        if model == "stanza":
            from stanza_slots import StanzaSlots

            self.engine = StanzaSlots()
        else:
            self.engine = Generator(
                model, read(R / f"prompt_comparison/{model}/selected.json")["version"]
            )
        from shared45 import freeze

        freeze(self.dir / "mode.json", {"session": session, "mode": mode, "arms": arms})

    def close(self):
        self.heads.client.close()
        if self.model != "stanza":
            self.engine.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def observe(self, image, version, camera_id, *, camera_moved=False):
        if self.graph is None:
            raise ValueError("no_rgb_in_truth_observer")
        return self.graph.refresh(
            image, version, camera_id, self.recognize, camera_moved=camera_moved
        )

    def _placement(self, text, obs, compiled, folder):
        from spot45 import select_frame

        if not obs.get("path"):
            raise ValueError("visual_frame_needed")
        pick = select_frame(self.mode, text, obs, compiled, folder)
        if not pick["valid"]:
            raise ValueError("visual_placement_unconfirmed")
        return pick["place"]

    def turn(
        self,
        text,
        request_id,
        *,
        obs=None,
        scene_path=None,
        pending=False,
        continuation=False,
        hand_receipt=None,
    ):
        out = {
            "executed": False,
            "dispatchable": False,
            "request_id": request_id,
            "mode": self.mode,
            "status": "fallback",
        }
        if not request_id or not text.strip():
            raise ValueError("missing_input")
        path = self.dir / "turns" / digest(request_id)
        if pending or continuation:
            return dict(out, reason="context_required")
        if self.graph is not None:
            if obs is not None or scene_path is not None:
                raise ValueError("external_observation_forbidden")
            snapshot = self.graph.snapshot()
            obs = snapshot.get("frame")
            if obs is None:
                return dict(out, reason="need_first_image")
            ok, reason = self.graph.eligibility(obs["observation_id"])
            if not ok:
                return dict(out, reason=reason)
            if digest(Path(obs["path"]).read_bytes()) != obs["image_sha256"]:
                return dict(out, reason="image_changed")
            hand_receipt = {
                "observation_id": obs["observation_id"],
                "hands": {k: None for k in snapshot["confirmed_hands"]},
            }
        if not obs:
            return dict(out, reason="no_observation")
        fingerprint = digest(
            [
                text,
                obs,
                hand_receipt,
                self.classifier,
                self.model,
                digest(Path(scene_path).read_bytes()) if scene_path else None,
            ]
        )
        if (path / "result.json").exists():
            prev = read(path / "result.json")
            if prev["fingerprint"] != fingerprint:
                raise ValueError("request_id_conflict")
            return prev
        out.update(fingerprint=fingerprint, observation_id=obs["observation_id"])
        try:
            from protocol45 import check_hands

            check_hands(obs, hand_receipt, self.arms)

            def classify():
                return self.heads.probe(text, self.graph is not None)[self.classifier][
                    "authorized"
                ]

            if self.model == "stanza":
                with ThreadPoolExecutor(1) as pool:
                    gate = pool.submit(classify)
                    proposal = self.engine.fill(
                        None, text, obs["objects"], self.arms, on_parsed=gate.result
                    )
                    task = gate.result()
                result = {"params": proposal, "trace": self.engine.trace}
                save(path / "raw/stanza.json", result)
            else:
                task = classify()
                if task == "standard":
                    raise ValueError("full_planning_required")
                result = fill(
                    self.engine,
                    self.model,
                    task,
                    {"text": text},
                    obs,
                    self.arms,
                    path / "raw",
                )
            if task == "standard":
                raise ValueError("full_planning_required")
            if result.get("error"):
                raise ValueError(result["error"])
            params = dict(result["params"])
            if params.get("r") == "near" and scene_path and self.mode == "sim_truth":
                selected = choose_near(scene_path, params["s"], params["d"])
                if selected:
                    out["near"] = selected
                    params["r"] = selected["relation"]
            compiled = compile_one(task, params, obs, self.arms, text, hand_receipt)
            if compiled["requires_point"]:
                placement = self._placement(text, obs, compiled, path / "point")
                compiled["commands"][0]["parameters"]["PlaceOn"].update(placement)
            if self.graph:
                entities = {x["id"]: x["entity_id"] for x in obs["objects"]}
                affected = {
                    role: entities[i]
                    for role, i in result["params"].items()
                    if role in ("s", "d")
                }
                if any(
                    self.graph.binding(entity, obs["observation_id"]) != params[role]
                    for role, entity in affected.items()
                ):
                    raise ValueError("binding_changed")
                if compiled.get("reference_id") is not None:
                    sid = compiled["parameters"]["d"]
                    support = entities[sid]
                    if self.graph.binding(support, obs["observation_id"]) != sid:
                        raise ValueError("support_changed")
                    affected["support"] = support
                prediction = {
                    "entities": affected,
                    "task": task,
                    "frame_local": compiled["predicted"],
                }
                self.graph.predict(
                    request_id, obs["observation_id"], prediction, require_clear=True
                )
                out["entities"] = affected
            out.update(status="preview", preview=compiled)
            save(
                path / "commands.preview.json",
                {
                    "dispatchable": False,
                    "executed": False,
                    "commands": compiled["commands"],
                    "observation_id": obs["observation_id"],
                    "image_sha256": obs.get("image_sha256"),
                    "mode": self.mode,
                    "entities": out.get("entities"),
                },
            )
        except (ValueError, KeyError) as e:
            out.update(reason=str(e))
        save(path / "result.json", out)
        return out
