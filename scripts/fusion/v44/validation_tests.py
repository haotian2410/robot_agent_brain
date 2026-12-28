"""Run with scripts/fusion/v44/env.sh. Does not connect to an inference server."""
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
import json
import os
import pytest
from jsonschema import ValidationError
from common import R, ROOT, sha, input_rows, read
from slots import wire, extract, prompt, quantity
from full_grade import command_diff, grade as full_grade, edit_diff
from metrics44 import tally,dist
from experiment import adjudicate, grade, request
from storage import Pool, RESERVE
from held import attach, held
from robot_agent_brain.web.protocol import validate_web_scene

SENTENCE="Use the right arm to put the blue gear 6 cm behind the clamp."
OBJECTS=[dict(id=88,name='clamp'),dict(id=21,name='gear',color='blue')]

def proposal(version='P6'):
    data=dict(status="ready",task="PickAndPlace",source=dict(id=21),destination=dict(id=88),arm="right",
              placement=dict(relation="behind",mode="relation",distance=dict(value=6,unit="cm"),layer=None,description=None))
    if version=='P7':
        data['source']['mention']='blue gear'
        data['destination']['mention']='clamp'
        data['placement']['evidence']='6 cm behind'
        data['arm_evidence']='right arm'
    return data
def parse(data,v='P6',objects=OBJECTS):
    return extract(SENTENCE,"PickAndPlace",objects,2,v,wire("PickAndPlace",2,v=='P7'),data)

@pytest.mark.parametrize("version",["P6","P7"])
def test_same_ir(version):
    row,plan=parse(proposal(version),version)
    assert (row['s'],row['d'],row['r'],row['arm'],row['distance_m'])==(21,88,'behind','arm2',.06)
    assert 'behind' in str(plan)
    assert parse(proposal(version),version,list(reversed(OBJECTS)))==(row,plan)

@pytest.mark.parametrize("unit,num,result",[("in",2,.0508),("mm",100,.1),("cm",15,.15),("m",1.6,1.6)])
def test_normalize(unit,num,result):
    assert quantity(dict(unit=unit,value=num))==result

@pytest.mark.parametrize("value", [0,-1,float('inf'),float('nan'),2.001])
def test_distance_bounds(value):
    with pytest.raises(ValueError):quantity(dict(unit="m",value=value))

@pytest.mark.parametrize("change,err",[
    (dict(source=dict(id=485)),"invalid_light_binding"),
    (dict(destination=dict(id=21)),"invalid_light_binding"),
    (dict(status="fallback",source=None),"schema"),
    (dict(task="Close"),"schema"),(dict(arm="ambidextrous"),"schema")])
def test_invalid(change,err):
    with pytest.raises(ValidationError if err=="schema" else ValueError,match=None if err=="schema" else err):
        parse({**proposal(),**change})

@pytest.mark.parametrize("version",["P6","P7"])
def test_model_fallback(version):
    with pytest.raises(ValueError,match="model_abstained"):parse({'status':'fallback'},version)

@pytest.mark.parametrize("mention,why",[("green gear","evidence_not_in_input"),("clamp","evidence_role_collision")])
def test_text_evidence(mention,why):
    d=proposal("P7"); d["source"]["mention"]=mention
    with pytest.raises(ValueError,match=why):parse(d,"P7")

@pytest.mark.parametrize("mode",[dict(open_state='unknown'),dict(open_state='closed'),dict(open=[False,True])])
def test_no_implicit_additional_actions(mode):
    with pytest.raises(ValueError,match="access_requires_planning"):
        parse(proposal(),objects=[{**OBJECTS[0],**mode},OBJECTS[1]])

def test_visual_metric_is_not_silently_dropped():
    d=proposal()
    d['placement'].update(mode='visual',description='visible free area')
    with pytest.raises(ValueError,match='unsupported_visual_metric_combination'):parse(d)
    d['placement']['distance']=None
    d['placement']['relation']='on'
    assert parse(d)[0]['m']=='visual'
    with pytest.raises(ValueError,match="visual_required"):
        parse(proposal(),objects=[dict(OBJECTS[0],support="multiple_surfaces"),OBJECTS[1]])

@pytest.mark.parametrize("path",list("CDEFGHI"))
def test_no_oracle_or_answer_in_body(path):
    c=input_rows('test')[3]
    x=deepcopy(c); x.update(expected={'s':9876500},special_answer='TEST_LABEL')
    assert request(x,path,'original' if path=='C' else 'P7')==request(c,path,'original' if path=='C' else 'P7')
    if path in 'CEH':
        assert request(dict(x,task='Close'),path,'original' if path=='C' else 'P7')==request(c,path,'original' if path=='C' else 'P7')

def test_acceptance_denominator():
    c=dict(task="PickUp",expected={"s":8},guarded=True)
    pred=dict(values=dict(task="PickUp",s=8))
    assert adjudicate(c,"E",{},pred)["correct"] and not adjudicate(c,"E",{},pred)["accepted"]
    c["guarded"]=False
    assert not adjudicate(c,"D",{"task":"standard"},pred)["accepted"]
    assert adjudicate(c,"D",{"task":"PickUp"},pred)["hit"]
    assert adjudicate(dict(c,expected=None),"D",{"task":"PickUp"},pred)["risky"]
    assert dist([1,2,3,4,5])['p95']==5

def test_both_wrong_roles_and_omission():
    actual=dict(task='PickAndPlace',s=5,d=3,r='right',distance_m=.1,m="relation",arm='arm2')
    desired=dict(task='PickAndPlace',expected=dict(s=3,d=5,r="left",arm="arm1",distance_m=.12,m="relation"))
    assert set(grade(desired,actual))=={"s","d","r","arm","distance_m"}
    assert 'distance_m' in grade(desired,{k:v for k,v in actual.items() if k!='distance_m'})

def test_full_command_alert():
    cmd=dict(skill="PickAndPlace",item=17,target=21,arm="arm2",relation="front",gap=.035)
    assert not command_diff([cmd],[cmd])
    assert command_diff([cmd],[dict(cmd,target=48)])==['target']
    assert command_diff([cmd],[dict(cmd,deps=["1"])],True)==["extra_deps"]
    assert 'command_count' in command_diff([cmd],[])
    assert edit_diff(["delete",1],[dict(id=1),dict(id=2)],[])==['delete']

def test_confirmed_grasps():
    total=0
    for c in input_rows("full"):
        cx=c.get("context") or {}
        if held(cx):
            s=SimpleNamespace(scene=validate_web_scene(read(ROOT/c['source'])),holding_object=cx['held'],holding_by_arm=cx['by_arm'] or {})
            attach(s,cx)
            assert s.execution_checkpoint
            total+=1
    assert total==4

def test_freezes():
    for split,n in [('test',520),('dev',100),('blind',100)]:
        assert sha(input_rows(split))==read(R/'inputs/freeze.json')[split]
        assert len(input_rows(split))==n
    for split in ["web_extra","points","aligned","browser_cases","full"]:
        stamp=read(R/f'inputs/{split}.freeze.json')
        from field import original_digest
        digest=original_digest if split=="web_extra" else sha
        assert digest(input_rows(split))==stamp.get('hash',stamp.get("digest"))

def test_storage_does_not_remove_foreign_file(tmp_path):
    (tmp_path/'weights.json').write_text(json.dumps({'b':{'sha256':'example','size':20}}))
    pool=Pool(tmp_path)
    out,part,metadata,_=pool.paths('b')
    out.write_bytes(b'hello')
    with pytest.raises(RuntimeError):pool.assert_owner('b')
    meta=dict(dev=out.stat().st_dev,inode=out.stat().st_ino,sha256='example')
    metadata.write_text(json.dumps(meta));assert pool.assert_owner('b')==out
    os.link(out,tmp_path/'foreign')
    with pytest.raises(RuntimeError):pool.clean()
    assert out.exists()
    out.unlink();out.symlink_to(tmp_path/'foreign')
    with pytest.raises(RuntimeError):pool.clean()
    assert (tmp_path/'foreign').read_bytes()==b'hello'
    with pytest.raises(ValueError):pool.paths('../b')

def test_resume_gzip(tmp_path):
    from experiment import write_row,load_row
    from full import valid
    f=tmp_path/'ok.json.gz';sample=dict(no=1)
    record=dict(no=1,case_hash=sha(sample),trial=1,path='A',version='original',turns=[dict(duplicate_reused=True,result=dict(outcome='answered'))])
    write_row(f,record)
    assert valid(f,sample,'A',1,'original')
    with pytest.raises(AssertionError):valid(f,dict(no=2),'A',1,'original')
    assert load_row(f)==record


@pytest.mark.parametrize("task", ["PickAndPlace",None])
@pytest.mark.parametrize("v",["P6","P7"])
@pytest.mark.parametrize("kind,detail,valid",[
    ("relation",None,True),("relation","inside",False),
    ("visual",None,False),("visual","",False),("visual","visible shelf",True)])
def test_description_branch(task,v,kind,detail,valid):
    from jsonschema import Draft202012Validator
    from typed44 import typed
    s=wire(task,2,v=='P7')
    orig=deepcopy(s)
    x=proposal(v)
    x["placement"].update(mode=kind,description=detail,distance=None)
    assert Draft202012Validator(typed(s)).is_valid(x)==valid
    assert orig==s

def test_drop_only_nonvisual_description():
    from description44 import adjust
    x=proposal()
    assert adjust(x,'P6') is None
    x['placement'].update(mode="visual",description="second layer")
    assert adjust(x,'P6') is None
    x['placement'].update(mode="relation",description="ignored in diagnostic")
    y,msg=adjust(x,'P6')
    assert y['placement']['description'] is None
    assert msg==x['placement']['description'] and x!=y
    y['placement']['description']=msg
    assert x==y
    assert adjust({"status":"fallback"},'P7') is None
    assert adjust({"status":"ready","task":"Open","placement":x["placement"]},'P7') is None

