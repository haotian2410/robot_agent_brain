"""Synthetic surfaces, no catalog or inference server."""
from math import sin, cos, pi
from types import SimpleNamespace as NS

import pytest
from robot_agent_brain.scene.editor import SceneEditor
from support410 import activate


class Assets:
    @staticmethod
    def resolve(ref, kind=None):
        half = {"plane": (1., .4, .1), "payload": (.04, .07, .06)}[ref]
        return NS(local_aabb_min_m=tuple(-v for v in half), local_aabb_max_m=half)


def fixture(x=0., y=0., z=.16, ang=0., support=None, semantic=True):
    def item(n, pos, ref, yaw, cat, parent_support=None):
        props = dict(Transform=dict(position=pos, scale=[1., 1., 1.], parent=None,
                                    quaternion_xyzw=[0., 0., sin(yaw/2), cos(yaw/2)]),
                     MetadataRef=dict(type='model', path=ref))
        if n==4 or semantic:
            props['Semantic']=dict(category=cat, semantic_name=ref, support=parent_support)
        return NS(object_id_in_scene=n, components=[NS(component_type=k,properties=v)
                                                  for k,v in props.items()])
    return NS(objects=[item(4,[2.,1.,0.],"plane",ang,"surface"),
                       item(6,[2.+x,1.+y,z],"payload",0.,"object",support)])


@pytest.mark.parametrize("z", [.16, .155])
@pytest.mark.parametrize("semantic", [True, False])
def test_inferred_veto(z, semantic):
    editor=SceneEditor(Assets())
    before=fixture(z=z,semantic=semantic)
    with activate():
        editor._validate_transform_bounds(6,before,fixture(x=.93,z=z),None)
        with pytest.raises(ValueError,match="footprint_exceeded"):
            editor._validate_transform_bounds(6,before,fixture(x=.98,z=z),None)
    editor._validate_transform_bounds(6,before,fixture(x=.98,z=z),None)


def test_no_default_attachment_and_existing_claims():
    editor=SceneEditor(Assets())
    with activate():
        editor._validate_transform_bounds(6,fixture(z=.4),fixture(x=2.,z=.4),None)
        with pytest.raises(ValueError,match="support_invalid"):
            editor._validate_transform_bounds(6,fixture(z=.4,support=4),fixture(x=.2),None)
        with pytest.raises(ValueError,match="footprint_exceeded"):
            editor._validate_transform_bounds(6,fixture(ang=pi/4),fixture(x=.55,y=-.55,ang=pi/4),None)
