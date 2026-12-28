"""One parsed command, one role binder, zero or one local perception request."""

from __future__ import annotations

from .authorization import TRANSFER, check_speech
from .lexical import _OPENED, prefixed
from .parser import _UNSUPPORTED, Abstain, _mask
from .roles import _ACTION, _COMPLEX, _OTHER, _QUANT, RoleSlots, _arm_name
from .visual_names import (
    certify,
    check_anchor,
    index_frame,
    missing_name,
    name_key,
    reconcile,
    region_scope,
)

RECOVERABLE = {
    "unresolved_mentions",
    "unverified_classifier_content",
    "unverified_directional_alias",
    "unverified_crop",
}


class GroundedSlots(RoleSlots):
    frame = None
    verifier = None
    additions = ()
    reviewed = None
    check_intent = staticmethod(check_speech)

    def configure(self, visual, frame=None, verifier=None):
        if not visual and (frame is not None or verifier is not None):
            raise ValueError("truth_cannot_receive_photo_lookup")
        self.visual = visual
        self.frame = frame
        self.verifier = verifier
        self.additions = []
        self.reviewed = {}
        return self

    def _bind_pair(self, phrase, tokens, objects, arms):
        from .placement_slots import _pair

        return (
            self._bind_operands(phrase, tokens, objects, arms)
            if self.visual
            else _pair(self, phrase, tokens, objects, arms)
        )

    def _bind_operands(self, phrase, tokens, objects, arms):
        if self.visual:
            items, strong = index_frame(objects, self.reviewed)
        else:
            items, strong = objects, None
        opened = _OPENED.search(phrase)
        if opened:
            items = [
                x for x in items if x.get("open_state") not in ("closed", "unknown")
            ]
            if not any(
                x.get("open_state") == "open" or x.get("open") == [True] for x in items
            ):
                raise Abstain("unverified_open_selector")
        scoped, anchor = region_scope(tokens)
        # Exclude region adjectives only from object selection. Keep character
        # offsets, source modifiers and the unmodified instruction for the VLM.
        binding_text = _mask(phrase, scoped) if scoped else phrase
        args = RoleSlots._ground(self, TRANSFER, binding_text, tokens, items, arms)
        if scoped:
            check_anchor(phrase, self.trace, args, scoped, anchor)
        if opened and not any(
            x["id"] == args["d"]
            and (x.get("open_state") == "open" or x.get("open") == [True])
            for x in items
        ):
            raise Abstain("unverified_open_selector")
        certify(phrase, self.trace, args, strong, tokens)
        if self.visual:
            by_id = {x["id"]: x for x in items}
            for field, role in (("s", "source_index"), ("d", "destination_index")):
                i = self.trace[role]
                mods = self.trace["modifiers"][i]
                ids = set(self.trace["candidates"][i])
                selected = by_id[args[field]]
                if selected.get("_history_only"):
                    continue  # No crop or edge checks on historical identities.
                box = selected["bbox_2d"]
                direction = mods.get("direction")
                # A sole visible match on the opposite side is not a sufficient
                # directional contrast. Ask about the noun, never about a side.
                if direction and len(ids) == 1:
                    axis = int(direction in ("behind", "front"))
                    high = direction in ("right", "front")
                    pos = center(box)[axis]
                    if (high and pos <= 500) or (not high and pos >= 500):
                        self.trace["check_term"] = self.trace["mentions"][i]
                        raise Abstain("unverified_crop")
                if (
                    direction
                    and len({name_key(by_id[j]["kind"]) for j in ids}) > 1
                    and not ids.issubset(self.reviewed)
                ):
                    raise Abstain("cross_class_selector")
                # Truncated foreground detections adjacent to an image edge need
                # a local confirmation. Large support surfaces can span the view.
                x, y, u, v = box
                if (
                    min(x, y, 1000 - u, 1000 - v) < 6
                    and area(box) < 0.10 * 1000**2
                    and args[field] not in self.reviewed
                ):
                    self.trace["check_term"] = self.trace["mentions"][i]
                    raise Abstain("unverified_crop")
        return args

    def _ground(self, task, phrase, tokens, objects, arms):
        self.additions = []
        self.reviewed = {}
        if task != TRANSFER:
            return super()._ground(task, phrase, tokens, objects, arms)
        self.check_intent(phrase, tokens)
        adjusted = list(prefixed(phrase, tokens))
        try:
            return self._bind_pair(phrase, adjusted, objects, arms)
        except Abstain as exc:
            reason = str(exc)
            if not self.visual or not self.verifier or reason not in RECOVERABLE:
                raise
            mentions = self.trace.get("mentions", [])
            if len(mentions) > 2:
                raise
            # Don't spend a visual call on syntax, context, unsupported amounts,
            # missing authority, or genuine ambiguity between known instances.
            _, masked = _arm_name(phrase, arms)
            if (
                not _ACTION.search(masked)
                or _COMPLEX.search(masked)
                or _UNSUPPORTED.search(_OTHER.sub(" ", masked))
                or _QUANT.search(masked)
            ):
                raise
            name = self.trace.get("check_term")
            words = (
                (name,) if name else missing_name(phrase, adjusted, mentions, reason)
            )
            if not words:
                raise
            if not self.frame or objects != self.frame["objects"]:
                raise Abstain("missing_current_frame") from exc
            self.trace["before_local"] = {"reason": reason, "mentions": mentions}
            review = self.verifier.verify(self.frame, name_key(words[-1]), self.trace)
            self.reviewed, self.additions = reconcile(review, objects, words)
            self.trace.update(
                local_ids=sorted(self.reviewed), new_candidates=self.additions
            )
        # Never drop a modifier, choose an arm, or relax a position to make the retry work.
        result = self._bind_pair(phrase, adjusted, [*objects, *self.additions], arms)
        if not self.reviewed.keys() & {result["s"], result["d"]}:
            raise Abstain("unused_visual_evidence")
        return result


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def center(a):
    return [(a[0] + a[2]) / 2, (a[1] + a[3]) / 2]
