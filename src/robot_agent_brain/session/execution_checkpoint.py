"""Bind physical execution checkpoints to the committed session scene."""
from copy import deepcopy
import hashlib
import json


def _canonical_numbers(value):
    """JSON/browser round trips serialize 0.0 as 0; preserve numeric meaning."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _canonical_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical_numbers(item) for item in value]
    return value


def scene_digest(scene, *, canonical=True):
    document = scene.raw_document() if hasattr(scene, 'raw_document') else scene
    if canonical:
        document = _canonical_numbers(document)
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _matches(snapshot, request_id, holding_object, holding_by_arm):
    if not isinstance(snapshot, dict) or snapshot.get('source_request_id') != request_id:
        return False
    if snapshot.get('schema_version') == 1:
        return (not any(v is not None for v in (holding_by_arm or {}).values()) and
                holding_object is not None and snapshot.get('held_object_id') == holding_object)
    arms = snapshot.get('arms')
    if (snapshot.get('schema_version') != 2 or holding_object is not None or not isinstance(arms, dict)
            or set(arms) != {'arm1', 'arm2'} or set(holding_by_arm or {}) != set(arms)):
        return False
    ids = [v for v in holding_by_arm.values() if v is not None]
    return bool(ids) and len(set(ids)) == len(ids) and all(
        part is None if holding_by_arm[arm] is None else isinstance(part, dict) and
        part.get('schema_version') == 1 and part.get('source_request_id') == request_id and
        part.get('held_object_id') == holding_by_arm[arm] for arm, part in arms.items())


def bind(snapshot, scene, request_id, holding_object, holding_by_arm=None):
    if snapshot is None:
        return None
    if not _matches(snapshot, request_id, holding_object, holding_by_arm):
        raise ValueError('execution_checkpoint_identity_mismatch')
    return {'scene_digest': scene_digest(scene), 'digest_version': 2, 'snapshot': deepcopy(snapshot)}


def for_dispatch(session):
    envelope = getattr(session, 'execution_checkpoint', None)
    arms = getattr(session, 'holding_by_arm', {})
    if session.holding_object is None and not any(v is not None for v in arms.values()):
        return None
    if envelope is None:
        raise ValueError('GRASP_RESTORE_FAILED: 已持有物体但缺少执行快照，请恢复场景后重新抓取')
    version = envelope.get('digest_version', 1)
    snapshot = envelope['snapshot']
    # Older single-arm sessions predate schema_version. Validate their original
    # digest and held object without rewriting the stored controller payload.
    identity = snapshot
    if (version == 1 and isinstance(snapshot, dict)
            and 'schema_version' not in snapshot and 'arms' not in snapshot):
        identity = {**snapshot, 'schema_version': 1}
    if (version not in (1, 2)
            or envelope['scene_digest'] != scene_digest(session.scene, canonical=version == 2)
            or not isinstance(identity, dict)
            or not _matches(identity, identity.get('source_request_id'), session.holding_object, arms)):
        raise ValueError('GRASP_RESTORE_FAILED: 场景或持有关系已变化，旧抓持快照失效')
    return deepcopy(snapshot)


def verified_grasp(session):
    """Recover a live, confirmed simulation grasp without changing its identity."""
    snapshot = for_dispatch(session)
    if not snapshot:
        return None
    parts = ([snapshot] if snapshot.get("schema_version") == 1 else
             [item for item in snapshot.get("arms", {}).values() if item])
    if (not parts or not snapshot.get("source_request_id")
            or any((p.get("confirmation") or {}).get("confirmed") is not True for p in parts)):
        raise ValueError("GRASP_RESTORE_FAILED: 缺少已确认的抓持状态")
    return snapshot


def after_local_edit(session, candidate):
    """Prepare a prospective envelope for a Brain-authored edit only.

    First validate the old full scene signature. Preserve the controller's
    snapshot byte-for-byte, including source request and joint velocities.
    Require the same object identities, ancestors and complete articulation
    set. The caller may install this envelope only after Gateway readback.
    """
    snapshot = verified_grasp(session)
    if not snapshot:
        return None
    parts = ([snapshot] if snapshot.get("schema_version") == 1 else
             [item for item in snapshot["arms"].values() if item])

    def protected(view):
        doc = view.raw_document() if hasattr(view, "raw_document") else view
        scene_id = doc["scene_id"]
        by_id = {obj["object_id_in_scene"]: obj for obj in doc["objects"]}
        ids = set()
        for part in parts:
            keys = ("held_object_id", "robot_object_id", "gripper_object_id")
            if part.get("source_scene_id") != scene_id or any(part.get(k) not in by_id for k in keys):
                raise ValueError("GRASP_RESTORE_FAILED: 抓持快照与当前装配不一致")
            ids.update(part[k] for k in keys)
        for oid, obj in by_id.items():
            if any(c["component_type"] in {"RobotAttachment", "RobotDriver"} for c in obj["components"]):
                ids.add(oid)
        todo = list(ids)
        while todo:
            for comp in by_id[todo.pop()]["components"]:
                if comp["component_type"] == "Transform":
                    parent = comp["properties"].get("parent")
                    if parent in by_id and parent not in ids:
                        ids.add(parent)
                        todo.append(parent)
        return scene_digest([by_id[oid] for oid in sorted(ids)])

    if protected(session.scene) != protected(candidate):
        raise ValueError("scene_edit_held_object_conflict")
    return bind(snapshot, candidate, snapshot["source_request_id"], session.holding_object,
                session.holding_by_arm)
