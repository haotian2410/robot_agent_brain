"""Read-only offline quick-task validation (separate current, archived and corrected OLS)."""
from pathlib import Path
from types import SimpleNamespace
from common import R, ROOT, read, save, sha
from robot_agent_brain.web.quick_tasks import read_preset,validate_sequence
from collections import Counter

def check(root):
    base=root/'scenes'
    idx=read(base/'scene_index.json')['by_id']
    rows=[]; missing=[]
    for num,stem in idx.items():
        folder=base/num;doc=folder/(stem+'.json')
        if not doc.exists():
            missing.append(int(num))
            continue
        scene=read(doc)
        if not (folder/'quick_tasks.json').exists():
            missing.append(int(num))
            continue
        for opt in scene.get('quick_commands',[]):
            val=dict(scene=num,option=opt['id'],text=opt['command_zh'],sha256=sha(scene))
            try:
                p=read_preset(root,SimpleNamespace(scene=scene,quickCommandIds=[opt['id']],language='zh-CN'))
                validate_sequence(p.commands)
                val.update(outcome='ready',commands=[c.model_dump(mode='json',exclude_none=True) if hasattr(c,'model_dump') else c for c in p.commands])
            except Exception as exc:val.update(outcome='error',error=str(exc))
            rows.append(val)
    return dict(root=str(root),options=len(rows),scenes=len(idx),missing=missing,
                counts=dict(Counter(r['outcome'] for r in rows)),rows=rows)

if __name__=='__main__':
    base=ROOT/'var/quick-v4/20261223'
    for name,root in [('local',ROOT.parent/'ObjectLibraryServer/data'),('archived',base/'fixture/data'),('corrected',base/'checkdata'),('bundled',base/'data')]:
        result=check(root);save(R/f'regression/presets-{name}.json',result)
        print(name,result['scenes'],len(result['missing']),result['counts'], Counter(x.get('error') for x in result['rows']).most_common(3))
