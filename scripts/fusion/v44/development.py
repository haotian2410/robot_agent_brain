"""Expand the old development set only. Never inspect scores to generate examples."""
import random
from common import R, read, save, input_rows, sha

def make():
    rng = random.Random(72527)
    rows = input_rows("dev60")
    for i in range(20):
        n = i % 5
        for english in (False,True):
            def x(c,e):
                return e if english else c
            item=x(["胶水","骰子","线轴","海星","肥皂"][n],["glue","die","spool","starfish","soap"][n])
            other=x("蓝盒","blue box")
            source,ref,extra = rng.sample(range(1,19),3)
            objects=[dict(id=source,name=item),dict(id=ref,name=other),dict(id=extra,name=x("胶带座","tape holder"))]
            expected=None
            task="PickAndPlace"
            arms=1
            if i<5:
                group=8
                dest=x("多层置物台","tiered stand")
                objects[1].update(name=dest,support="multiple_surfaces")
                layer=[None,3,1,2,None][i]
                where=x("第%d层"%layer if layer else "", f" level {layer}" if layer else "")
                text=x(f"请把{item}搁到{dest}{where}上",f"Place the {item} on the {dest}{where}")
                expected=dict(s=source,d=ref,r="on",m="visual")
                if layer: expected["layer"]=layer
            elif i<10:
                group=2
                d=[2,12,8,6,20][n]
                word,prep,rel=[("后面","behind","behind"),("左侧","to the left of","left"),("前面","in front of","front"),("右边","to the right of","right"),("左侧","to the left of","left")][n]
                text=x(f"让机械臂把{item}放到{other}{word}{d}厘米",f"Set the {item} {d} cm {prep} the {other}")
                expected=dict(s=source,d=ref,r=rel,m="relation",distance_m=d/100)
            elif i<14:
                group=4
                arms=2
                arm=x("右","right") if n%2 else x("左","left")
                color=x("紫色","purple")
                objects[0].update(color="purple")
                objects[2].update(name=item,color="orange")
                text=x(f"{arm}手把{color}{item}放入{other}",f"Use your {arm} hand to put the {color} {item} into the {other}")
                expected=dict(s=source,d=ref,r="inside",m="relation",arm="arm2" if n%2 else "arm1")
            else:
                group=6
                text=[x(f"别碰{item}",f"Leave the {item} alone"),x(f"给{item}换个颜色",f"Recolor the {item}"),x(f"拿起{item}再去抓{other}",f"Pick up the {item}, then grab the {other}"),x(f"换成那个{item}",f"Use that {item} instead"),x(f"{item}在{other}里吗",f"Is the {item} inside the {other}?"),x(f"把{item}放到没打开的{other}内",f"Put the {item} in the closed {other}")][i-14]
                if i==19: objects[1]['open']=[False]
            rng.shuffle(objects)
            rows.append(dict(group=group,text=text,task=task,expected=expected,arms=arms,objects=objects,guarded=i==17))
    first=[0,1,10,11,20,23,30,33,38,41,44,47,52,57,62,65,72,81,89,98]
    assert len(rows)==len(set(range(100))) and len(set(first))==20
    return [rows[i] for i in first]+[r for i,r in enumerate(rows) if i not in first]

if __name__=="__main__":
    rows=make()
    assert not {x['text'] for x in rows}.intersection(r['text'] for r in input_rows("test"))
    dest=R/'inputs/dev.json'
    if dest.exists():assert sha(rows)==sha(read(dest))
    else:save(dest,rows)
    fp=R/'inputs/freeze.json'; locked=read(fp) if fp.exists() else {}
    for k in ('dev','test'):
        value=sha(input_rows(k))
        if k in locked:assert locked[k]==value
        else:locked[k]=value
    if not fp.exists() or read(fp)!=locked:save(fp,locked)
