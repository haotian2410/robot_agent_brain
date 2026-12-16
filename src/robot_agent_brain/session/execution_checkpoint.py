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
