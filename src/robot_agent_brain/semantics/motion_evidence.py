from __future__ import annotations

import math
import re
from ..contracts.measured_length import ALIASES, LENGTH, MeasuredLength, number
from dataclasses import dataclass
from ..contracts.task_intent import Direction, MotionScale

_DIRECTION_PATTERNS = (
    # Allow the tabletop amplitude cue between direction and verb, e.g.
    # “向右稍微挪一点”.  The cue is still parsed separately as
    # ``motion_scale`` below; this regex only binds it to the same clause.
    (r"(?:向|往|朝)\s*左\s*(?:稍微|轻微|一点|一些|很多|大幅|一下)*\s*(?:移(?:动)?|挪)|左移", Direction.LEFT),
    (r"(?:向|往|朝)\s*右\s*(?:稍微|轻微|一点|一些|很多|大幅|一下)*\s*(?:移(?:动)?|挪)|右移", Direction.RIGHT),
    (r"(?:向|往|朝)\s*前\s*(?:稍微|轻微|一点|一些|很多|大幅|一下)*\s*(?:移(?:动)?|挪)|前移", Direction.FRONT),
    (r"(?:向|往|朝)\s*后\s*(?:稍微|轻微|一点|一些|很多|大幅|一下)*\s*(?:移(?:动)?|挪)|后移", Direction.BACK),
    (r"(?:向|往|朝)\s*上\s*(?:稍微|轻微|一点|一些|很多|大幅|一下)*\s*(?:移(?:动)?|挪)|上移", Direction.UP),
    (r"(?:向|往|朝)\s*下\s*(?:稍微|轻微|一点|一些|很多|大幅|一下)*\s*(?:移(?:动)?|挪)|下移", Direction.DOWN),
    # Fixed tabletop convention: east/right, west/left, north/front,
    # south/back. These are extracted as evidence, not guessed by Qwen.
    (r"(?:向|往|朝)?\s*东\s*(?:移(?:动)?|挪)|东移", Direction.RIGHT),
    (r"(?:向|往|朝)?\s*西\s*(?:移(?:动)?|挪)|西移", Direction.LEFT),
    (r"(?:向|往|朝)?\s*北\s*(?:移(?:动)?|挪)|北移", Direction.FRONT),
    (r"(?:向|往|朝)?\s*南\s*(?:移(?:动)?|挪)|南移", Direction.BACK),
    (r"\b(?:left|leftward|leftwards)\b", Direction.LEFT),
    (r"\b(?:right|rightward|rightwards)\b", Direction.RIGHT),
    (r"\b(?:forward|forwards)\b", Direction.FRONT),
    (r"\b(?:backward|backwards)\b", Direction.BACK),
    (r"\b(?:up|upward|upwards)\b", Direction.UP),
    (r"\b(?:down|downward|downwards)\b", Direction.DOWN),
)
@dataclass(frozen=True)
class ExplicitMotionSpan:
    direction: Direction
    distance_m: float | None
    motion_scale: MotionScale | None
    start: int
    end: int

def _extract_motion_spans(instruction: str, *, allow_axes=False) -> list[ExplicitMotionSpan]:
    matches = []
    patterns = list(_DIRECTION_PATTERNS)
    if allow_axes:
        # Scene editing already supports object_local/world axes. Only accept
        # explicit signed axis movement; do not reinterpret robot MOVE commands.
        for axis, positive, negative in [('x',Direction.RIGHT,Direction.LEFT),
                                         ('y',Direction.FRONT,Direction.BACK),
                                         ('z',Direction.UP,Direction.DOWN)]:
            patterns.extend([(rf'{axis}\s*轴\s*正(?:方向|向)?\s*(?:移(?:动)?|挪)', positive),
                             (rf'{axis}\s*轴\s*负(?:方向|向)?\s*(?:移(?:动)?|挪)', negative)])
    for pattern, direction in patterns:
        for match in re.finditer(pattern, instruction, re.IGNORECASE):
            if not any(match.start() < end and match.end() > start for start, end, _ in matches):
                matches.append((match.start(), match.end(), direction))
    matches.sort(key=lambda item: item[0])
    spans = []
    for index, (start, end, direction) in enumerate(matches):
        window_end = matches[index + 1][0] if index + 1 < len(matches) else len(instruction)
        separator = re.search(r"[，,。；;]|然后|再把", instruction[end:window_end])
        if separator:
            window_end = end + separator.start()
        distance_match = LENGTH.search(instruction, end, window_end)
        distance = None
        if distance_match:
            from ..contracts.measured_length import UNITS
            distance = number(distance_match["number"].lower()) * UNITS[ALIASES[distance_match["unit"].lower()]][0]
        phrase = instruction[max(0, start - 4):window_end].casefold()
        scale = None
        if distance is None and any(token in phrase for token in ("大幅", "很多", "很远", "a lot", "far")):
            scale = MotionScale.LARGE
        elif distance is None and any(token in phrase for token in ("一些", "一段", "适中", "远一些", "some", "moderately")):
            scale = MotionScale.MEDIUM
        elif distance is None and any(token in phrase for token in ("一点", "稍微", "轻微", "远一点", "a little", "slightly")):
            scale = MotionScale.SMALL
        spans.append(ExplicitMotionSpan(direction, distance, scale, start, distance_match.end() if distance_match else end))
    return spans



def resolve_motion_evidence(instruction, operation_count, *, allow_axes=False):
    """Bind motion evidence in clause order; never broadcast a distance."""
    spans = _extract_motion_spans(instruction, allow_axes=allow_axes)
    if len(spans) != operation_count:
        raise ValueError("motion_clause_binding_ambiguous")
    if any(span.distance_m is None and span.motion_scale is None for span in spans):
        raise ValueError("motion_distance_evidence_missing")
    return spans


_CLAUSE_BREAK = re.compile(r"[,，;；。!?！？]|然后|接着|再把|\b(?:and\s+then|then|afterwards)\b", re.I)
_AMPLITUDE = re.compile(r"一点|一些|稍微|轻微|一段|适中|很多|大幅|一下|"
                        r"\b(a little|a bit|slightly|somewhat|moderately|a lot|far)\b|\bsome\s*$", re.I)


def _quoted_travel(instruction, operations, movers, strokes):
    """Check role-local citations, without reconstructing clauses or directions.

    A single quote may control a collective move. It remains illegal to
    replace an explicit amount with a guess or ignore a second distance.
    """
    updates = {}
    citations = set()
    mover_indices = {i for i, _ in movers}
    for index, op in [*movers, *strokes]:
        qty = op.measurement
        if qty is None:
            if index in mover_indices and not (op.motion_scale and _AMPLITUDE.search(instruction)):
                raise ValueError("motion_distance_evidence_missing")
            continue
        qty.verify_binding(instruction, getattr(op, "operation_id", None) or f"op-{index+1}", "distance_m")
        if op.motion_scale or (op.distance_m is not None and not math.isclose(op.distance_m, qty.metres)):
            raise ValueError("measurement_normalization_mismatch")
        if qty.metres > 2:
            raise ValueError("motion_distance_out_of_range")
        updates[index] = {"distance_m": qty.metres}
        citations.add(qty.phrase)
    if len(movers) + len(strokes) == len(operations) and any(
            m[0] not in citations for m in LENGTH.finditer(instruction)):
        raise ValueError("motion_distance_evidence_missing")
    return updates


def motion_bindings(instruction, operations, kind_field, *, explicit_roles=False):
    """Resolve lengths for the model's bound movements, preserving direction and roles.

    Older payloads lack quotations. For those we accept one unambiguous measure
    per movement clause, in order. An adjective on an entity is not an extra move.
    """
    moves = [(i, op) for i, op in enumerate(operations)
             if getattr(op, kind_field) in {"move", "translate"}]
    strokes = [(i, op) for i, op in enumerate(operations) if getattr(op, kind_field) in {"open", "close"}]
    if not moves and not strokes:
        return {}
    # Python appends dialogue metadata after the user clause. Its comma-separated
    # entity names are not additional movement clauses or evidence of a length.
    instruction = instruction.partition(" [dialogue_")[0]
    if explicit_roles and all(op.measurement or op.distance_m is None for _, op in moves + strokes):
        return _quoted_travel(instruction, operations, moves, strokes)
    clauses = [s.strip() for s in _CLAUSE_BREAK.split(instruction) if s.strip()]
    # When D/U supplies one clause per operation, lengths on other
    # operations (for example a landing endpoint) belong to their own slots.
    result = {}
    for i, op in strokes:
        operation_id = getattr(op, "operation_id", None) or f"op-{i+1}"
        clause = clauses[i] if len(clauses) == len(operations) else None
        if op.measurement is not None:
            op.measurement.verify_binding(instruction, operation_id, "distance_m")
            if clause is not None and op.measurement.phrase not in clause:
                raise ValueError("measurement_binding_mismatch")
            length = op.measurement.metres
        else:
            quantities = list(LENGTH.finditer(clause or ""))
            if op.distance_m is None and not quantities:
                continue
            if len(quantities) != 1 or (op.distance_m is None and clause[quantities[0].end():].strip()):
                raise ValueError("motion_distance_evidence_missing")
            m = quantities[0]
            length = MeasuredLength(operation_id=operation_id, field="distance_m", clause=clause,
                                    phrase=m[0], value=number(m["number"].lower()),
                                    unit=ALIASES[m["unit"].lower()]).metres
        if op.distance_m is not None and not math.isclose(op.distance_m, length):
            raise ValueError("measurement_normalization_mismatch")
        result[i] = {"distance_m": length}
    if not moves:
        return result
    movement_clauses = [clauses[i] for i, _ in moves] if len(clauses) == len(operations) else clauses
    measured = [c for c in movement_clauses if LENGTH.search(c) or _AMPLITUDE.search(c)]
    # A single collective translation supplies one distance to distinct objects.
    spans = _extract_motion_spans(instruction, allow_axes=True)
    shared = (kind_field == "operation" and len(moves) == len(operations) > 1
              and len(clauses) == len(measured) == len(spans) == 1
              and re.search(r"一起|一同|共同|同时|\btogether\b", clauses[0], re.I)
              and len({op.target for _, op in moves}) == len(moves)
              and len({op.coordinate_frame for _, op in moves}) == 1
              and all(op.direction == spans[0].direction for _, op in moves))
    last_start = -1
    used_clauses = set()
    for idx, (i, op) in enumerate(moves):
        operation_id = getattr(op, "operation_id", None) or f"op-{i+1}"
        qty = op.measurement
        if qty is not None:
            qty.verify_binding(instruction, operation_id, "distance_m")
            candidates = [clauses[i]] if len(clauses) == len(operations) else measured
            matching = [c for c in candidates if qty.clause in c or (
                len(clauses) == 1 and qty.clause.strip() == instruction.strip() and c in qty.clause)]
            if len(matching) != 1:
                raise ValueError("motion_clause_binding_ambiguous")
            local = matching[0]
            if op.distance_m is not None and not math.isclose(op.distance_m, qty.metres):
                raise ValueError("measurement_normalization_mismatch")
        else:
            if not measured:
                raise ValueError("motion_distance_evidence_missing")
            if not shared and len(measured) != len(moves):
                raise ValueError("motion_clause_binding_ambiguous")
            local = measured[0 if shared else idx]
            matches = list(LENGTH.finditer(local))
            if len(matches) > 1:
                raise ValueError("motion_clause_binding_ambiguous")
            if matches:
                m = matches[0]
                qty = MeasuredLength(operation_id=operation_id, field="distance_m", clause=local,
                                     phrase=m[0], value=number(m["number"].lower()), unit=ALIASES[m["unit"].lower()])
        used_clauses.add(local)
        if qty is not None:
            start = instruction.find(qty.clause, 0 if shared else last_start + 1)
            if start < last_start or start < 0:
                raise ValueError("measurement_binding_mismatch")
            last_start = start
            if qty.metres > 2:
                raise ValueError("motion_distance_out_of_range")
            result[i] = {"distance_m": qty.metres, "measurement": qty, "motion_scale": None}
        elif op.motion_scale is None or not _AMPLITUDE.search(local):
            raise ValueError("motion_distance_evidence_missing")
    if any(c not in used_clauses and LENGTH.search(c) for c in measured):
        raise ValueError("motion_clause_binding_ambiguous")
    return result


def normalize_scene_motion(instruction, edit, *, explicit_roles=False):
    from ..contracts.turn import SceneEditIntent
    updates = motion_bindings(instruction, edit.operations, "operation", explicit_roles=explicit_roles)
    return edit.model_copy(update={"operations": [
        SceneEditIntent.model_validate({**op.model_dump(), **updates[i]}) if i in updates else op
        for i, op in enumerate(edit.operations)
    ]})




_CENTER_DISTANCE = re.compile(
    r"cent(?:er|re)[ -]to[ -]cent(?:er|re)|中心到中心|中心(?:点)?(?:之间|间)?(?:同样|同样地|均|各)?(?:相隔|相距|间隔|距(?:离)?)", re.I)
_EDGE_DISTANCE = re.compile(
    r"edge[ -]to[ -]edge|clear(?:ance| gap)|\bgap\b|外缘净距|边缘净距|净间距|净距|"
    r"(?:边缘|外缘)(?:之间|间)?(?:相隔|相距|间隔|空出|留出|留有)", re.I)


def landing_quantities(clause):
    side = r"(?:left|right|front|behind|above|below|左侧?|右侧?|前方?|后方?|上方|下方)"
    for q in LENGTH.finditer(clause):
        before, after = clause[:q.start()], clause[q.end():]
        if (re.search(side + r"(?:边|面|外|方|侧|边界|以外|\s)*$", before, re.I)
                or re.match(r"\s*(?:(?:to|on|in)\s+(?:the\s+)?)?" + side, after, re.I)
                or re.match(r"\s*(?:clear\s+)?(?:gap|clearance)\b", after, re.I)
                or any(m.end() == len(before.rstrip()) for pattern in (_CENTER_DISTANCE, _EDGE_DISTANCE)
                       for m in pattern.finditer(before.rstrip()))):
            yield q


def single_landing(instruction):
    clauses = [c for c in _CLAUSE_BREAK.split(instruction) if c.strip()]
    return len(clauses) == 1 and len(list(landing_quantities(instruction))) == 1


def explicit_distance_basis(text):
    if _CENTER_DISTANCE.search(text):
        return "center_to_center"
    if _EDGE_DISTANCE.search(text):
        return "edge_to_edge"
    if re.search(r"outside (?:the )?(?:edge|boundary)|from .{0,20}(?:outer )?(?:edge|boundary)|外边界|边界以外", text, re.I):
        return "reference_boundary"
    return None


def validate_landings(turn, instruction, *, explicit_roles=False):
    """Check endpoint evidence before any scene edit or plan is materialized."""
    if turn.status != "accepted" or not (turn.scene_edit or turn.task_intent):
        return
    ops = (turn.scene_edit or turn.task_intent).operations
    clauses = [c.strip() for c in _CLAUSE_BREAK.split(instruction) if c.strip()]
    for i, op in enumerate(ops):
        place = getattr(op, "placement_target", None)
        offset = place.offset if place else getattr(op, "placement_offset", None)
        if offset:
            offset.measurement.verify_binding(instruction, op.operation_id or f"op-{i+1}", "placement_offset")
        clause = clauses[i] if len(clauses) == len(ops) else instruction if len(ops) == 1 else ""
        if not clause:
            continue
        if offset and not explicit_roles:
            basis = explicit_distance_basis(clause)
            if offset.basis != (basis or "reference_boundary"):
                raise ValueError("placement_offset_basis_mismatch")
            # Serializers and the structured model can materialize default
            # fields. Their presence alone is not user-provided evidence.
            offset.basis_source = "explicit" if basis else "product_default"
            goal = getattr(op, "placement_goal", None)
            if goal and goal.offset:
                goal.offset.basis_source = offset.basis_source
        if offset and offset.measurement.clause not in clause:
            raise ValueError("measurement_binding_mismatch")
        kind = getattr(op, "operation", getattr(op, "task_type", None))
        if kind not in {"add", "move_relative", "pick_and_place", "put_transmit"}:
            continue
        # Match the measure next to its spatial predicate, not an item's size.
        for q in landing_quantities(clause):
            if offset is None or offset.measurement.phrase != q[0]:
                raise ValueError("placement_offset_evidence_missing")
        if offset and getattr(op, "reference", None) and place and place.reference != op.reference:
            raise ValueError("placement_offset_reference_conflict")
