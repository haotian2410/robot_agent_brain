from types import SimpleNamespace

import pytest

from robot_agent_brain.session.execution_checkpoint import bind, for_dispatch


def test_dual_checkpoint_tracks_committed_scene_and_each_arm():
    scene = {'scene_id': 5, 'scene_version': 2}
    held = {'arm1': 11, 'arm2': 7}
    snapshot = dict(schema_version=2, source_request_id='pick', arms={
        arm: dict(schema_version=1, source_request_id='pick', held_object_id=obj) for arm, obj in held.items()})
    envelope = bind(snapshot, scene, 'pick', None, held)
    session = SimpleNamespace(scene=scene, execution_checkpoint=envelope, holding_object=None, holding_by_arm=held)
    assert for_dispatch(session) == snapshot
    session.holding_by_arm = dict(arm1=7, arm2=11)
    with pytest.raises(ValueError, match='GRASP_RESTORE_FAILED'):
        for_dispatch(session)
    session.holding_by_arm = held
    session.scene = dict(scene, scene_version=3)
    with pytest.raises(ValueError, match='GRASP_RESTORE_FAILED'):
        for_dispatch(session)
    session.holding_by_arm = dict(arm1=None, arm2=None)
    assert for_dispatch(session) is None
