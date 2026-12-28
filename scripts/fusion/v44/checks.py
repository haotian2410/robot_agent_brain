from common import R, sha, input_rows,read,save,MODELS,GATED
from experiment import load_row,folder,summary
from collections import Counter
from pathlib import Path
import sys

def inventory(paths):
    reports={}
    for split in ('dev','test','blind'):
        rows=input_rows(split)
        assert read(R/'inputs/freeze.json')[split]==sha(rows)
        for path in paths:
            if path=='C' and split=='dev':continue
            best=read(R/f"model_comparison/{path}.json")['best'] if path!='C' else 'original'
            versions=(['original'] if path=='C' else ([best] if split=='blind' else
                (list(dict.fromkeys([best,'P2','P6','P7'])) if split=='test' else [f'P{i}' for i in range(8)])))
            for v in versions:
                fold=folder(split,path,v)
                limited=(fold/'stopped.json').exists()
                n=20 if limited else len(rows)
                if limited:assert split=='dev'
                assert len(list(fold.glob('*.json.gz')))==n,(fold,n)
                rescored=[]
                for idx in range(n):
                    row=rows[idx]
                    sample=load_row(fold/f"{idx:03}.json.gz")
                    assert (sample['case_sha'],sample['path'],sample['version'],sample['idx'])==(sha(row),path,v,idx)
                    assert sample["body"]["model"]=="v44-"+MODELS[path]
                    assert not sample['hit'] or sample['accepted'] and not sample['risky']
                    if sample['accepted'] and not (sample['risky'] or sample['hit']):raise ValueError('ungraded')
                    if path in GATED:assert sample["gate"]==read(R/f"classification/{split}/{idx:03}.json")["task"]
                    rescored.append(sample)
                s=summary(rescored)
                raw=read(fold/('initial20.json' if limited else 'summary.json'))
                assert all(raw[k]==v for k,v in s.items()),(fold,s,raw)
                reports[f"{split}/{path}-{v}"]=raw
    return reports

if __name__=="__main__":
    for path in sys.argv[1]:
        rep=inventory(path)
        save(R/f"regression/integrity-{path}.json",rep)
        print(path,len(rep),sum(s['n'] for s in rep.values()),sum(s['status'].get('technical',0) for s in rep.values()))
