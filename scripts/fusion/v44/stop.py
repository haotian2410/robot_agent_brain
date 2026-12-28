"""Stop only a run-owned listening process."""
import os,signal,sys,time
from common import R
from pathlib import Path
port=sys.argv[1]
if port not in {"18127","18100","18112"}:
    raise ValueError("not a V4.4 isolated server port")
pidfile=R/"runtime"/(port+".pid")
pid=int(pidfile.read_text())
proc=Path(f"/proc/{pid}")
def active():
    try:return not any(l.startswith("State:") and l.split()[1] in {"X","Z"} for l in (proc/"status").read_text().splitlines())
    except FileNotFoundError:return False
if active():
    args=(proc/"cmdline").read_bytes().decode().split("\0")
    if (Path(args[0]).name!="llama-server" or args[args.index("--port")+1]!=port or
        (b"R="+str(R).encode()+b"\0") not in (proc/"environ").read_bytes()):
        raise RuntimeError('process identity changed')
    os.kill(pid,signal.SIGTERM)
    for i in range(150):
        if not active():break
        time.sleep(.2)
    if active():raise RuntimeError("server still running")
pidfile.unlink()
