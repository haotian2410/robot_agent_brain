"""Use OLS's own catalog code with private, writable index DBs and GETs only."""
import os, sys, shutil, json, signal
from pathlib import Path
base=Path(__file__).resolve().parents[4]/"ObjectLibraryServer"
sys.path.insert(0,str(base))
import server

def main(port=18000, directory="ols"):
    root=Path(os.environ['R'])/'runtime'
    target=root/directory
    target.mkdir(exist_ok=True)
    cfg=json.loads((base/'config.json').read_text())
    cfg.update(host='127.0.0.1',port=port,data_dir=str(target))
    for src in (base/'data').iterdir():
        p=target/src.name
        if src.is_file():
            if p.is_symlink():raise ValueError('unexpected symlink')
            shutil.copyfile(src,p)
        elif src.is_dir() and not p.exists():p.symlink_to(src,target_is_directory=True)
    httpd=server.make_server(cfg)
    handler=httpd.RequestHandlerClass
    handler.do_POST=lambda self:self.send_error(405)
    handler.log_message=lambda *args:None
    (root/(directory+'.pid')).write_text(str(os.getpid()))
    try:httpd.serve_forever()
    finally:httpd.server_close()
if __name__=="__main__":main()
