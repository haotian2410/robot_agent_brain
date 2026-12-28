"""V4.4 point-placement module with frozen camera inputs, no robot execution.

The scene table is a controlled, directly supplied module input. Independent
manual scoring windows are never included in the input of the placement VLM.
"""
import hashlib, os, shutil, sys, time
from pathlib import Path
from robot_agent_brain.v4.vision import SimulationVisionProvider, preview, compile_preview, px
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from common import R, V, ROOT, BIG, save, read, sha
from storage import RESERVE

def fingerprint(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def build():
    # normalized image coordinates, checked on original frames before inference
    source={}
    for name in ('point_labs','cutlery'):
        for t in read(R/f'runtime/{name}.json'):source[t['label']]=Path(t['path'])
    data={}
    def manual(key, label, box, kind, items, regions=None):
        dest=dict(id=1,label=label,kind='shelf' if kind=='multiple_surfaces' else ('rack' if kind=='compartments' else 'table'),support=kind,bbox_2d=box)
        if regions:dest.update(surfaces=[dict(layer=layer,bbox_2d=b) for layer,b in regions])
        objs=[dest]+[dict(id=i,label=text,kind=k,bbox_2d=b) for i,(text,k,b) in enumerate(items,2)]
        data[key]=(source[key],1,objs,'manual')
    # Number shelves from bottom, as stated explicitly to the model.
    manual('R007_032','冷藏货架（从下往上编号）',[0,0,715,606],'multiple_surfaces',[
        ('左侧蓝罐','can',[15,183,123,379]),('白色饮料瓶','bottle',[122,81,257,382]),
        ('绿色饮料罐','can',[265,202,365,378]),('透明水瓶','bottle',[355,90,456,369]),
        ('斜放银罐','can',[461,155,592,366]),('右端饮料','can',[586,195,692,373])],[(1,[124,391,612,512])])
    manual('R007_055','开放饮料架（从下往上编号）',[155,0,798,553],'multiple_surfaces',[
        ('红色可乐','can',[399,175,480,335]),('底层水瓶','bottle',[624,376,712,509])],
        [(1,[304,352,694,494]),(2,[302,87,687,331])])
    manual('R007_083','开放饮料架（从下往上编号）',[65,0,905,652],'multiple_surfaces',[
        ('左边第一罐','can',[275,483,344,629]),('左边第二罐','can',[351,483,417,625]),
        ('右端饮料','bottle',[600,467,749,626])],
        [(2,[276,214,745,440]),(3,[175,15,805,145])])
    manual('R052_003','饮料架（从下往上编号）',[46,0,985,675],'multiple_surfaces',[
        ('绿色饮料','can',[537,500,620,635]),('蓝色饮料','can',[626,495,700,639]),
        ('金色饮料','can',[552,294,647,452]),('斜放银罐','can',[748,292,872,473]),
        ('上层其他饮料','beverage',[699,0,952,175])],[(1,[330,493,741,615]),(2,[310,217,806,445]),(3,[193,10,853,127])])
    manual('B032_049','灰色分格收纳框',[0,227,392,768],'compartments',[
        ('红瓶','bottle',[448,65,550,345]),('绿球','ball',[280,171,420,329])])
    manual('D000_001','水槽左侧台面',[40,541,538,993],'surface',[
        ('黄色杯子','cup',[357,602,409,714]),('条状包装','packet',[304,752,344,853])])
    manual('B101_004','浅黄色沥水篮',[4,35,522,518],'compartments',[
        ('蓝杯','cup',[332,0,504,200]),('蔬菜','vegetable',[142,308,317,453]),
        ('蔬菜','vegetable',[234,144,349,286])])
    manual('B083_029','木桌',[0,38,1000,1000],'surface',[
        ('绿色方块','block',[174,373,314,554]),('红色方块','block',[675,505,810,723]),
        ('黄色方块','block',[195,450,330,599]),('夹爪','gripper',[330,1,564,487])])
    manual('B112_018','桌面',[0,167,931,992],'surface',[
        ('蓝柄餐叉','fork',[512,525,681,821]),('红柄勺子','spoon',[593,564,773,873]),
        ('黄色布','cloth',[45,332,334,578]),('罐头','can',[615,290,762,510]),
        ('机械臂与小碗','obstacle',[292,156,623,486])])
    manual('B083_017','木桌',[0,49,1000,1000],'surface',[
        ('红色叉子','fork',[317,362,532,676]),('橘色杯子','cup',[499,74,699,308]),
        ('香蕉','banana',[482,594,718,933]),('青色玩具','toy',[795,270,899,487])])
    for ix,(src,tid) in enumerate([('visual_placement/01',7),('real/audit/11',1),('real/audit/33',2),('sim_vision/16',5),('sim_vision/17',3),('real/audit/14',3)]):
        img=V/src/'original.rgb'
        archive=read(img.parent/'objects.json')
        assert fingerprint(img)==archive['image_sha256']
        objects=archive['objects']
        if ix==3: # archived detector labelled the small red cube as watermelon
            objects[2].update(label='红色方块',kind='cube')
        if ix==5:
            objects.append(dict(id=4,kind='packet',label='包装袋',bbox_2d=[148,275,513,669]))
        data['T'+str(ix)]=(img,tid,objects,'archived+review' if ix in (3,5) else 'archived')
    groups={'single':[],'multi':[]}
    def add(key,ids,prompt,window=None,layer=None):
        kind='single' if len(ids)==1 else 'multi'
        image,target,objects,origin=data[key]
        table=[dict(x) for x in objects]
        support=next(x for x in table if x['id']==target)
        if kind=='single' and support.get("support") in (None,'surface'):
            support.update(support='region_required')
        if prompt.isascii():
            text=f'Use the arm to place item(s) {ids} on support {target}. '+prompt
        else:
            text=f'用机械臂把编号{ids}的物体放到{support["label"]}上，'+prompt
        plan=dict(status='ready',skills=[dict(skill='PickAndPlace',item=x,step=1,target=target,relation='visual_placement',arm='arm1',description=text,group_id='pos',**(dict(layer=layer) if layer else {})) for x in ids])
        compile_preview(plan,table,1)
        groups[kind].append(dict(no=len(groups[kind])+1,kind=kind,key=key,frame=str(image.relative_to(ROOT.parent)),image_sha256=fingerprint(image),
                        table=table,source=origin,target=target,ids=ids,text=text,plan=plan,window=window,layer=layer))
    # Windows are external evaluation labels only, with no inference-time access.
    for key,ids,layer,l,r in [
        ('R007_032',[2,3,4],1,[124,391,395,512],[337,391,612,512]),
        ('R007_055',[2,2,3],1,[304,352,525,494],[465,352,624,494]),
        ('R007_083',[2,3,2],2,[276,214,530,440],[485,214,745,440]),
        ('R052_003',[2,3,4],2,[310,217,532,445],[409,217,551,445])]:
        add(key,[ids[0]],f'从下数第{layer}层，靠左一点。',l,layer)
        second='尽量在中间偏左，避开原来的饮料。' if key=='R052_003' else '靠右边的空位，避开已有的饮料。'
        add(key,[ids[1]],f'从下数第{layer}层，'+second,r,layer)
        add(key,[ids[2]],'Choose a free visible slot in another row.')
    for key,idxs,prompts in [
        ('B032_049',[2,2],[('放到左边的空格里。',[0,252,212,525]),('放到右侧靠前的空格。',[122,330,384,542])]),
        ('D000_001',[3,2],[('放在水槽旁边靠左的空位。',[95,648,312,940]),('Move it to a clear spot near the front edge.',[130,781,386,980])]),
        ('B101_004',[2,3],[('挑一个没放东西的格子。',[9,114,446,478]),('放到左边的空隙。',[5,133,257,423])]),
        ('B083_029',[2,3],[('靠桌面右下角。',[610,639,1000,1000]),('Near the left side of the table.',[0,293,409,1000])]),
        ('B112_018',[2,3],[('在桌子中间找个空位。',[313,470,642,776]),('在黄色布与蓝柄餐叉之间。',[280,462,604,782])]),
        ('T0',[1,4],[('靠左下角。',[115,516,440,800]),('Upper-right corner.',[585,199,890,461])]),
        ('T2',[3,4],[('选择托盘靠里面的空位。',[1,348,289,532]),('放在托盘右侧的空位。',[113,354,296,613])]),
        ('T3',[1,2],[('放在托盘左侧。',[576,181,753,445]),('Pick an open spot on the right side.',[722,181,879,441])]),
        ('T5',[1,2],[('靠桌面右下方。',[537,560,953,899]),('放在袋子右手边的空位。',[512,312,858,726])])]:
        for i,(goal,window) in zip(idxs,prompts):add(key,[i],goal,window)
    multis=[
        ('R007_083',[2,3],['在从下数第二层左右各放一罐。','从下数第二层靠左并排。','从下数第二层，靠右分两格放。'],2),
        ('R052_003',[2,3],['从下数第二层左侧依次排开。','从下数第二层找两个空位，绕开已有饮料。','从下数第二层找相邻格子摆放。'],2),
        ('T0',[1,2,3,4,5,6],['摆成字母S。','摆一个大字。','Arrange them in a semicircle.'],None),
        ('T1',list(range(2,9)),['拼出一个箭头。','摆成一颗心。','Make two separate groups.'],None),
        ('T2',[3,4],['沿托盘横向摆开。','斜对角分开。','摆在左右两边。'],None),
        ('T3',[1,2,3],['沿托盘后边缘排开。','放成三角形。','Arrange on a diagonal.'],None),
        ('T4',[1,2],['放到桌面左右两个区域。','放到右侧一前一后。','Spread them out along the front edge.'],None),
        ('T5',[1,2],['摆到桌子右半边并留出间隔。','沿着桌子边缘水平排列。','尽量避开食品袋，纵向放置。'],None),
        ('B112_018',[2,3],['在前侧留出的空位里并排放好。','把两件餐具靠近一点。','Line them up in front of the can.'],None),
        ('B083_017',[2,3,4],['尽量摆成三角形。','在桌子左边排成一列。','Line them up horizontally.'],None)]
    for key,ids,goals,layer in multis:
        for goal in goals:add(key,ids,goal,layer=layer)
    assert [len(v) for v in groups.values()]==[30,30]
    return groups

def audit(folder,case,frame):
    assert not (folder/'commands.json').exists()
    result=read(folder/'manifest.json')
    assert not result['executed'] and not result['dispatchable']
    assert result['observation_id']==frame.meta['observation_id'] and result['image_sha256']==case['image_sha256']
    assert result['camera_id']==frame.meta['camera_id'] and result['image_size']==list(frame.image.size)
    assert fingerprint(folder/'original.rgb')==case['image_sha256']
    obs=read(folder/'objects.json')
    assert obs['observation_id']==result['observation_id'] and obs['objects']==case['table']
    for name in ('numbered.png','placements.png','rgb.png'):
        from PIL import Image
        with Image.open(folder/name) as img:
            assert img.size==frame.image.size
            img.verify()
    points=read(folder/'placement_order.json')
    commands=read(folder/'commands.preview.json')['commands']
    coords={p['item_id']:p for p in points}
    assert len(points)==len(case['ids'])==len(commands) and sorted(coords)==sorted(case['ids'])
    assert len(set(tuple(p['pixel_xy']) for p in points))==len(points)
    assert sorted(c['parameters']['PickUp']['target'] for c in commands)==sorted(coords)
    for c in commands:
        params=c['parameters'];ref=params['PlaceOn']; item=params['PickUp']['target']
        p=coords[item];point=ref['placement_2d']
        assert ref['target']==p['support_id']==case['target']
        assert point['observation_id']==result['observation_id'] and point['image_sha256']==case['image_sha256']
        assert point['point_xy']==p['point_xy'] and list(px(p['point_xy'],frame.image.size))==list(p['pixel_xy'])
        assert point['image_size']==list(frame.image.size) and point['camera_id']==frame.meta['camera_id']
        assert point['pixel_xy']==p['pixel_xy'] and point['coordinate_system']=='image_normalized_1000'
        if case['layer']:assert p['layer']==case['layer']
    return points

def run(case,model):
    folder=R/'visual_placement'/case['kind']/f"{case['no']:02}"
    out=folder/'review.json'
    image=ROOT.parent/case['frame']
    assert fingerprint(image)==case['image_sha256']
    frame=SimulationVisionProvider(image.read_bytes(),5)
    if out.exists():
        entry=read(out);assert entry['case_sha']==sha(case)
        if entry['ok']:
            # Loading an image creates a new UUID. Validate the saved bundle
            # against its own observation, not a freshly generated UUID.
            observed=read(folder/'objects.json')
            assert entry['observation_id']==observed['observation_id']
            frame.meta['observation_id']=entry['observation_id']
            assert audit(folder,case,frame)==entry['points']
        else:
            assert (folder/'diagnostic.json').is_file() and not (folder/'manifest.json').exists()
            assert fingerprint(folder/'original.rgb')==case['image_sha256']
        return entry
    if folder.exists():folder.rename(folder.with_name(folder.name+'-partial-'+str(time.time_ns())))
    if shutil.disk_usage(R).free<RESERVE:raise RuntimeError('disk reserve')
    entry=dict(no=case['no'],kind=case['kind'],case_sha=sha(case),text=case['text'],key=case['key'],
               ok=False,reason=None,points=[],window_ok=None,evidence=str(folder.relative_to(R)))
    start=time.perf_counter()
    try:
        result=preview(model,folder,frame,case['text'],mode='sim_truth',observation=dict(frame.meta,objects=case['table']),plan_override=case['plan'])
    except Exception as exc:
        entry['reason']=str(exc)[:500]
        assert not (folder/'commands.json').exists() and not (folder/'manifest.json').exists()
    else:
        assert result['status']=='ready'
        points=audit(folder,case,frame)
        entry.update(ok=True,points=points)
        if case['window']:
            x,y=points[0]['point_xy'];l,t,r,b=case['window']
            entry.update(window_ok=l<=x<=r and t<=y<=b)
    calls=read(folder/'calls.json')
    entry.update(observation_id=frame.meta['observation_id'],seconds=time.perf_counter()-start,calls=len(calls),stages=[c['stage'] for c in calls])
    save(out,entry)
    print(entry['kind'],entry['no'],entry['key'],entry['ok'],entry['reason'],entry['window_ok'],entry['calls'],round(entry['seconds'],2),flush=True)
    return entry

if __name__=='__main__':
    dest=R/'inputs/points.json';lock=R/'inputs/points.freeze.json'
    if sys.argv[1]=='freeze':
        cases=build()
        if dest.exists():assert sha(cases)==sha(read(dest))
        else:save(dest,cases)
        rows=sum(cases.values(),[])
        save(lock,dict(hash=sha(cases),n=len(rows),frames=len({x['image_sha256'] for x in rows})))
        print(read(lock))
    else:
        cases=read(dest);assert sha(cases)==read(lock)['hash']
        model=QwenHTTPProvider(BIG,'v44-27b',live_catalog=False)
        rows=[run(c,model) for c in sum(cases.values(),[])]
        save(R/'visual_placement/scores.json',rows)
        save(R/'runtime/placements.json',[dict(path=str(R/e['evidence']/'placements.png'),label=f"{e['kind'][0]}{e['no']} {e['key']}") for e in rows if e['ok']])
