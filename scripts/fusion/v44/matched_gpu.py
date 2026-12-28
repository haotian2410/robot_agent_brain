"""Matched resident vs dedicated placement in VRAM. Protocol failures stay in means."""
from common import R,input_rows,sha,read,save
from metrics44 import dist
from profile44 import aggregate,read_service,ROOT
from hardware44 import layer
import re

def trial(name,strategy):
    f=ROOT/f'{name}-{strategy}.json'
    e=read(f)
    assert e["done"] and e["model"]==name and e["label"]==strategy
    assert len(e["trials"])==3
    for i,r in enumerate(e["trials"],1):
        assert r["rep"]==i and r["level"]==1 and [k["idx"] for k in r["records"]]==list(range(16))

    # Older timestamps followed a dotted model name. Path.with_suffix used
    # to trim the suffix; never pair telemetry with a different model.
    samples=[]
    for j in (ROOT/'sessions').glob('*.json'):
        if not j.with_suffix('.csv').exists():continue
        meta=read(j)
        if meta['label']!=strategy+'-'+name or meta.get('exit_code')!=0:continue
        samples.append(read_service(j))
    times=[g[0]for r in e["trials"] for g in r['gpu']]
    assert times
    if samples:
        sample=next(z for z in samples if z and z['start']<=min(times)and read(R/z['source'])['end']>=max(times))
        entry=sample["services"]["18112"]
        meta=read(R/sample["source"])
        args=meta["services"]["18112"]["command"]
        assert args[args.index("--ctx-size")+1]=='4096' and args[args.index('--parallel')+1]=='1'
        assert ('18127' in sample['services'])==(strategy=="shared")
        method="process_meter"
    else:
        matches=[f for f in (R/'logs').glob('serve-18112-'+name+'-*.log') if
                 int(f.stem.rsplit('-',1)[1])<=min(times)and f.stat().st_mtime>=max(times)-1]
        assert len(matches)==1,(name,strategy,matches)
        log=matches[0]
        text=log.read_text()
        assert name+'.gguf' in text and re.search(r'n_ctx\s+= 4096\b',text) and re.search(r'n_seq_max\s+= 1\b',text)
        entries=[f for f in (R/'logs').glob('serve-18127-*.log')if int(f.stem.rsplit('-',1)[1])<=min(times)and f.stat().st_mtime>=max(times)-1]
        # Confirm the actual resident 27B lifetime from its subsequent
        # full-scene session. A quiet llama-server may not emit records.
        if strategy=='shared':
            session=next(read(j)for j in (ROOT/'sessions').glob('4b-description-*.json')
                         if read(j)['services']['18112']['log']==str(log.relative_to(R)))
            assert '18127' in session['services']
            assert int(session['services']['18127']['log'].rsplit('-',1)[-1].split('.')[0])<=min(times)
        else:
            assert not entries and max(z[1]for r in e["trials"]for z in r['gpu']) < 16000
        sample=dict(source=str(log.relative_to(R)))
        entry=dict(layers=text.splitlines(),mean_cpu_pct=None,rss_mib=None)
        method="timestamp_matched_llama_log_no_cpu_or_ram"
    assert layer(entry)
    summary=aggregate(e["trials"])
    rows=[k for r in e["trials"]for k in r['records']]
    summary.update(evidence=str(f.relative_to(R)),telemetry=method,device=sample['source'],layers=layer(entry),
        cpu_pct=entry['mean_cpu_pct'],rss_mib=entry['rss_mib'],first=e['cold']['seconds'])
    return summary,rows
def compare():
    report=dict(sha=sha(input_rows('dev')[:16]),template="P2",arms="per fixture",context=4096,slots=1,
          note="Resident 27B is kept idle. Same input order. Speed includes schema validation, all attempts, first warmup excluded.",models={})
    for tag in read(R/'weights.json'):
        a,x=trial(tag,"shared");b,y=trial(tag,"dedicated")
        pairs=list(zip(x,y,strict=True))
        for o,p in pairs:
            assert o['idx']==p["idx"]
            assert o.get('usage',{}).get("prompt_tokens")==p.get('usage',{}).get("prompt_tokens")
        exact=[u['seconds']-v['seconds'] for u,v in pairs if u.get("raw") is not None and u.get('raw')==v.get('raw')]
        report['models'][tag]=dict(shared=a,dedicated=b,ratio=a["latency"]["mean"]/b["latency"]["mean"],
            matched_seconds=dist(u['seconds']-v['seconds'] for u,v in pairs),raw_matched=len(exact),exact_seconds=dist(exact))
        print(tag,a["layers"],b["layers"],report['models'][tag]['ratio'],len(exact))
    save(ROOT/'matched.json',report)
    return report
if __name__=="__main__":compare()

