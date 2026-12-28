"""A separate process records actual model and machine resources around a bounded run."""
from common import R, save
import csv, os, time, subprocess, sys, shutil, json
from pathlib import Path
from storage import RESERVE
HZ=os.sysconf('SC_CLK_TCK')
def stat(pid):
    try:
        parts = (Path('/proc')/str(pid)/'stat').read_text().split(') ',1)[1].split()
        return (int(parts[11])+int(parts[12]))/HZ,int(parts[21])*os.sysconf('SC_PAGE_SIZE')/1048576
    except (FileNotFoundError, ProcessLookupError):return None,None
def devices():
    try:
        s=subprocess.check_output(['nvidia-smi','--query-gpu=memory.used,memory.free,utilization.gpu,power.draw','--format=csv,noheader,nounits'],timeout=4,text=True)
        return list(map(float,s.splitlines()[0].split(',')))
    except Exception:return [None]*4
def run(label,cmd):
    if shutil.disk_usage(R).free<RESERVE:raise RuntimeError('disk reserve')
    out=R/'gpu_performance'/'sessions'/f'{label}-{time.time_ns()}'
    out.parent.mkdir(exist_ok=True,parents=True)
    meta=dict(label=label,start=time.time(),cmd=cmd,services={})
    pids={}
    for port in ('18127','18112','embed'):
        file=R/f'runtime/{port}.pid'
        if not file.exists():continue
        pid=int(file.read_text())
        proc=Path('/proc')/str(pid)
        if not proc.is_dir():raise RuntimeError('stale model pid')
        log=R/f'runtime/{port}.log'
        pids[port]=pid
        entry=meta['services'][port]=dict(pid=pid,command=(proc/'cmdline').read_bytes().decode().split('\0'))
        if log.exists():
            f=Path(log.read_text().strip())
            entry.update(log=str(f.relative_to(R)),layers=[l.strip() for l in f.read_text().splitlines() if any(k in l for k in ('offloaded ','model buffer size','KV buffer size','n_ctx_per_seq ='))][:10])
    save(Path(str(out)+'.json'),meta)
    proc=subprocess.Popen(cmd)
    pids['runner']=proc.pid
    with Path(str(out)+'.csv').open('w') as f:
        log=csv.writer(f)
        log.writerow(['utc_epoch','disk_free_bytes','gpu_used_mib','gpu_free_mib','gpu_percent','watts']+[k+'_'+n for k in pids for n in ['user_system_seconds','rss_mib']])
        while proc.poll() is None:
            log.writerow([time.time(),shutil.disk_usage(R).free,*devices(),*[x for v in pids.values() for x in stat(v)]])
            f.flush()
            try:proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:pass
    meta.update(end=time.time(),exit_code=proc.returncode)
    save(Path(str(out)+'.json'),meta)
    return proc.returncode
if __name__=='__main__':
    raise SystemExit(run(sys.argv[1],sys.argv[2:]))
