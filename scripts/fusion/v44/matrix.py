"""Freeze semantic expectations and pre-turn evidence before running any full-chain candidates."""
from pathlib import Path
from common import R,H,V,ROOT,read,save,sha
from robot_agent_brain.web.protocol import validate_web_scene
from robot_agent_brain.v4.light_truth import object_table

def data_path(n):
    if isinstance(n,str):
        return Path(read(V/f"comparison_ab/{int(n):02}-1-B.json")['scene'])
    return H/f"inputs/final/presets/{n:02}.json"

def pick(i,arm='arm1'):return {'skill':'PickUp','item':i,'arm':arm}
def place(i,t,rel=None,gap=None,arm='arm1'):
    a={'skill':'PickAndPlace','item':i,'target':t,'arm':arm,'relation':rel}
    if gap is not None:a['gap']=gap
    return a
def joint(kind,i,layer=None,distance=None):
    a={'skill':kind,'item':i,'arm':'arm1'}
    if layer is not None:a['layer']=layer
    if distance is not None:a['stroke']=distance
    return a

def history(n):
    # Deliberately exclude the current and future conversation turns. Preserve
    # only the projections the real service can read before planning.
    src=data_path(str(n)).parent
    before=read(V/f'sim_truth/{n:02}.json')
    task=read(src/'task_result.json')
    sid=task['sessionID']
    sess=read(src.parents[5]/'runtime/tasks'/sid/'session_state.json')
    prev=[]
    for turn in sess['conversation_memory']['recent_turns']:
        if int(turn['web_task_id'])>=int(task['taskID']):continue
        if turn['sequence']>=int(src.name):raise ValueError('turn crossed cutoff')
        prev.append({k:turn[k] for k in ('turn_id','session_id','sequence','client_request_id','web_task_id','raw_user_text','context_facts','effective_instruction','final_outcome','final_error_code','created_at','finalized_at')})
    assert len(prev)==int(src.name)-1,(n,len(prev),src)
    context=dict(recent_turns=prev,held=before.get('held'),by_arm=before.get('held_by_arm'),cutoff=str(task['taskID']))
    if prev and prev[-1]['final_outcome']=='clarification_required':
        f=prev[-1]['context_facts'][-1]
        context['pending']=dict(key='n1',instruction=f['instruction'],route='robot_task',roles=f['roles'])
    return read(src/'task_request.json')['instruction'],context,before['before']

def build():
    cases=[]
    def add(sec,scene,text,skills=None,**meta):
        p=data_path(scene)
        obj,ids,arms=object_table(validate_web_scene(read(p)))
        for step in skills or []:
            assert step['item'] in ids.values() and ('target' not in step or step['target'] in ids.values()),(text,ids)
            assert not(arms==1 and step['arm']=='arm2')
        cases.append(dict(no=len(cases)+1,section=sec,source=str(p.relative_to(ROOT)),scene_hash=sha(read(p)),text=text,
                          expected=skills or [],**meta))
    for n in range(1,53):
        text,pre,ref=history(n)
        add('history',str(n),text,context=pre,reference=ref,**({'edit':['color',8,'#0000FF'],'pending_tail':True} if n==7 else {}))
    more=[
        [place(7,13),place(8,13)],[place(8,7,'left')],[place(10,12)],[place(11,13,'behind')],
        [pick(9)],[place(7,12),place(8,13)],[place(7,12),place(8,12)],[place(10,13)]]
    for n,exp in enumerate(more,53):
        add('history',str(n),read(V/f'comparison_ab/{n:02}-1-B.json')['instruction'],exp)
    # Fourteen transfers, eight pickups, ten bilateral/color probes, eight mechanisms.
    for t,k in [('把篮子提起来',12),('帮忙拿一下螺丝刀',10),('抓起桌上的魔方',11),('Grab the marker.',9),
                ('拿起那根香蕉就好',8),('Could you pick up the apple?',7),('Pick up the screwdriver.',10),('拿一下记号笔',9)]:
        add('simple',3,t,[pick(k)])
    for text,src,dst,side,offset in [
        ('把魔方放进篮子',11,12,None,None),('把螺丝刀放到托盘上',10,13,None,None),
        ('Put the banana in the basket.',8,12,None,None),('Lay the marker on the tray.',9,13,None,None),
        ('把苹果放在托盘右边',7,13,'right',None),('香蕉放到魔方后面',8,11,'behind',None),
        ('Place the cube to the left of the basket.',11,12,'left',None),
        ('Put the apple in front of the screwdriver.',7,10,'front',None),
        ('把香蕉放在托盘左边，间隔5厘米',8,13,'left',.05),('请把记号笔放在魔方右边8厘米',9,11,'right',.08),
        ('Set the cube 4 cm behind the tray.',11,13,'behind',.04),('Put the apple 50 mm left of the basket.',7,12,'left',.05),
        ('把螺丝刀放在香蕉前面6厘米',10,8,'front',.06),('Place the marker 0.1 m to the right of the apple.',9,7,'right',.10)]:
        add('simple',3,text,[place(src,dst,side,offset)])
    for scene,text,s,a in [
        (5,'用左臂拿起魔方',9,1),(5,'用右臂拿起魔方',9,2),(6,'右手抓住杯子',15,2),
        (6,'Use the left arm to pick up the bottle.',10,1),(10,'右边的机械臂拿起糖盒',10,2),
        (10,'Pick up the screwdriver with your left arm.',11,1),('15','用右手抓起蓝色香蕉',8,2),
        ('15','Pick up the blue banana with your left hand.',8,1),(5,'Grab the apple with your right arm.',7,2),
        (5,'左手把螺丝刀拿起来',11,1)]:add('simple',scene,text,[pick(s,'arm'+str(a))])
    for scene,text,kind,s,l,d in [
        (4,'请把柜门打开','Open',9,None,None),('36','Close the cabinet door.','Close',9,None,None),
        (7,'打开微波炉','Open',8,None,None),(7,'拉开第一层抽屉','Open',9,1,None),
        (7,'Open the second drawer.','Open',9,2,None),(7,'把第二层抽屉拉开12厘米','Open',9,2,.12),
        ('26','关上第一层抽屉','Close',9,1,None),('26','Close the second drawer.','Close',9,2,None)]:
        add('simple',scene,text,[joint(kind,s,l,d)])
    def multi(sc,t,*args,**kw):add('complex',sc,t,list(args),**kw)
    multi(3,'把苹果放到托盘，再把香蕉放进篮子',place(7,13),place(8,12))
    multi(3,'把记号笔和螺丝刀都放进篮子',place(9,12),place(10,12),unordered=True)
    multi(3,'Put the banana and the cube on the tray.',place(8,13),place(11,13),unordered=True)
    multi(3,'把水果都装到篮子里，香蕉最后放',place(7,12),place(8,12))
    multi(3,'先把螺丝刀放到托盘上，再把魔方和苹果放进篮子',place(10,13),place(11,12),place(7,12))
    multi(3,'Put the apple in the basket, then pick up the marker.',place(7,12),pick(9))
    multi(3,'把香蕉放入篮子，接着把它拿出来放到托盘上',place(8,12),place(8,13))
    multi(4,'把糖盒放进柜子里',joint('Open',9),place(8,9))
    multi(4,'把苹果和糖盒放进柜子里，然后关门',joint('Open',9),place(7,9),place(8,9),joint('Close',9))
    multi(4,'Open the cabinet, put the apple inside and shut the door.',joint('Open',9),place(7,9),joint('Close',9))
    multi(7,'先打开第一层抽屉，再把苹果放进去',joint('Open',9,1),place(10,9))
    multi(5,'右手拿苹果，左手拿香蕉',pick(7,'arm2'),pick(8,'arm1'),unordered=True)
    multi(6,'Pick up the bottle with the right arm and the cup with the left.',pick(10,'arm2'),pick(15,'arm1'),unordered=True)
    multi(3,'先把香蕉改成蓝色，再用机械臂把苹果放到托盘上',place(7,13),edit=['color',8,'#0000FF'])
    multi(3,'先删除螺丝刀，然后把魔方放到篮子里',place(11,12),edit=['delete',10])
    multi(3,'先把苹果改成绿色，然后用机械臂拿起它',pick(7),edit=['color',7,'#00FF00'])
    multi(3,'Delete the banana, then pick up the marker.',pick(9),edit=['delete',8])
    multi(3,'告诉我有几个苹果，然后把那个苹果放到篮子里',place(7,12),query=True)
    multi(3,'桌面上有什么水果？把它们都放进篮子里',place(7,12),place(8,12),query=True,unordered=True)
    multi(3,'先把记号笔放进篮子，再把螺丝刀改成蓝色',place(9,12),pending_tail=True)
    for t,expected in [
        ('把香蕉改成蓝色',['color',8,'#0000FF']),('让苹果变成绿色',['color',7,'#00FF00']),
        ('把记号笔涂成红色',['color',9,'#FF0000']),('Change the banana to red.',['color',8,'#FF0000']),
        ('把苹果从场景中删除',['delete',7]),('把桌上的记号笔删掉',['delete',9]),
        ('Remove the cube from the scene.',['delete',11]),('再添加一个苹果',['add','Apple']),
        ('Add a banana on the table.',['add','Banana']),('在托盘左边新增一支记号笔',['add','Marker'])]:
        add('interference',3,t,edit=expected)
    for t in ['桌上有几根香蕉？','哪个物体在苹果左边？','桌上有螺丝刀吗？','篮子里有什么？',
              'How many apples are there?','Is the tray empty?','What fruit is on the table?',
              '桌面上有几种水果？','不要抓取，只告诉我有没有魔方。','Where is the marker relative to the tray?']:
        add('interference',3,t,query=True)
    texts=['拿起苹果','拿起记号笔','Pick up the apple','拿起香蕉','帮我拿起苹果','帮我拿起记号笔','抓起苹果','拿起香蕉']
    for i,first in enumerate(texts):
        a=[7,9,7,8][i%4]
        for j in range(5):
            b=(7 if a==8 else 8) if j==2 else (8 if a==7 else 7)
            alt='苹果' if b==7 else '香蕉'
            follow=['把它放到托盘里','算了，取消刚才的任务','改成拿起'+alt,'拿起'+alt,'改成把它放到篮子里'][j]
            exp=[[place(a,13)],[],[pick(b)],[pick(b)],[place(a,12)]][j]
            add('memory',3,first,[pick(a)],follow=dict(text=follow,expected=exp,cancel=j==1,restart=j==4,new_task=j==3),
                subtype=['reference','cancel','revision','fresh','restart'][j])
    assert len(cases)==180
    for row in cases:
        row['replicates']=3 if row['no'] in (5,9,10,17,54,64,75,84,94,98,102,108,114,128,139,141,145) else 1
    return cases

if __name__=='__main__':
    rows=build()
    p=R/'inputs/full.json'
    if p.exists():assert sha(read(p))==sha(rows)
    else:save(p,rows)
    save(R/'inputs/full.freeze.json',dict(hash=sha(rows),n=len(rows),conditions=sum(c['replicates'] for c in rows)))
    print(len(rows),len(set(x['scene_hash'] for x in rows)),len(set(x['text'] for x in rows)))
