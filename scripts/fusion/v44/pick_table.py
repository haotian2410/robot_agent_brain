"""Three-column export for Qwen3.5-4B. No inference or changes to scores."""
from common import R, read,sha,save,input_rows
from experiment import load_row,folder
import json, collections
from pathlib import Path
def expect(c,v):
    e=c['expected']
    if e is None:return '{"status":"fallback"}'
    ids={o['id']:o['name'] for o in c['objects']}
    arm=e.get('arm','arm1' if c['arms']==1 else None)
    if v in ('P6','P7'):
        hand={'arm1':'left','arm2':'right',None:'任一可用手'}[arm]
        d='null' if 'distance_m' not in e else str(round(100*e['distance_m']))+' cm'
        v1=f"source.id = {e['s']}（{ids[e['s']]}）"
        v2=f"destination.id = {e['d']}（{ids[e['d']]}）"
        label='description = null' if e['m']=='relation' else 'description 需非空，保留放置要求'
        return '\n'.join([v1,v2,f"relation = {e['r']}    mode = {e['m']}",f"distance = {d}    layer = {e.get('layer','null')}",label,f"arm = {hand}"])
    if v in ('P0','P1','P3'):
        lines=[f"s = {e['s']}（{ids[e['s']]}）    d = {e['d']}（{ids[e['d']]}）",f"r = {e['r']}    m = {e['m']}"]
        desc='desc'
    else:
        lines=[f"source_id = {e['s']}（{ids[e['s']]}）",f"destination_id = {e['d']}（{ids[e['d']]}）",f"relation = {e['r']}    placement_mode = {e['m']}"]
        desc='placement_description'
    if 'distance_m' in e:lines.append(f"distance_m = {e['distance_m']}")
    else:lines.append("不指定距离")
    if 'layer' in e:lines.append(f"layer = {e['layer']}")
    if e['m']=='visual':lines.append(desc+" 需非空，保留放置要求")
    if arm:lines.append('arm = '+arm)
    return '\n'.join(lines)
def build():
    tabs=collections.defaultdict(list)
    def add(tab,c,r,v):
        assert r.get('raw') and c['text']
        tabs[tab].append([c['text'],r['raw'],expect(c,v)])
    for name in ('test','blind','dev'):
        cases=input_rows(name)
        assert sha(cases)==read(R/'inputs/freeze.json')[name]
        for folder_ in sorted(folder(name,'F','P7').parent.glob('F-P?')):
            v=folder_.name.split('-')[1]
            for f in sorted(folder_.glob('???.json.gz')):
                r=load_row(f); c=cases[r['idx']]
                assert r['case_sha']==sha(c) and r['version']==v and r['body']['model']=='v44-Qwen3.5-4B'
                if c['task']=='PickAndPlace':
                    if name=='test':sheet=v+(' 独立抓放' if c['expected'] else ' 独立应回退')
                    elif name=='dev':sheet=v+' 开发集'
                    else:sheet=v+(' 盲测抓放' if c['expected'] else ' 盲测应回退')
                    add(sheet,c,r,v)
                if (r.get('system_result')or{}).get('gate')=='PickAndPlace':
                    assert name=='blind' and not c['expected']
                    add('P7 盲测应回退',c,r['system_result'],v)
    for name in ['probe','formal']:
        doc=read(R/f'gpu_performance/Qwen3.5-4B-{name}.json')
        assert doc['done']
        for b in doc['trials']:
            for r in b['records']:
                c=cases[r['idx']]
                if c['task']=='PickAndPlace':
                    add(('P2 测速探测' if name=='probe' else 'P2 正式测速')+' '+str(b['level'])+'路',c,r,'P2')
        assert cases[doc['cold']['idx']]['task']!='PickAndPlace'
    first=['P7 独立抓放','P7 盲测抓放','P6 独立抓放','P2 独立抓放','P7 独立应回退','P7 盲测应回退','P6 独立应回退','P2 独立应回退']
    out={k:tabs[k]for k in first+[k for k in tabs if k not in first]}
    assert sum(map(len,out.values()))==980
    print({k:len(rows) for k,rows in out.items()})
    save(R/'tools/pick_three_columns.json',out)
    return out
if __name__=='__main__':build()
