"""Loopback-only browser QA. Real WebEditor build, real Gateway and Brain.
Ephemeral test XAuth protocol provider and read-only catalog copy. No external login.
"""
import os,sys,json,time,base64,hashlib,hmac,secrets,contextlib,subprocess,socket,signal
from pathlib import Path
from datetime import datetime, timezone
import httpx
from aiohttp import web
from common import R, ROOT, save, read
from full import config,configure,version,V
from robot_agent_brain.web.service import AgentService,create_http_app
D=Path(__file__).parent
GATE='http://127.0.0.1:18098'
AGENT='http://127.0.0.1:18544'
CATALOG='http://127.0.0.1:18001'
QA_LOGIN='http://127.0.0.1:18088'
def iso(epoch):return datetime.fromtimestamp(epoch,timezone.utc).isoformat()
def fixture():
    """An isolated test identity, in memory only, no access to shared credentials."""
    from cryptography.hazmat.primitives.asymmetric import rsa,padding
    from cryptography.hazmat.primitives import hashes,serialization as ser
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    def public(encoding):return key.public_key().public_bytes(encoding,ser.PublicFormat.SubjectPublicKeyInfo)
    info=dict(public_key_pem=public(ser.Encoding.PEM).decode(),scheme='RSA-OAEP-SHA256',key_id=hashlib.sha256(public(ser.Encoding.DER)).hexdigest()[:16])
    name='qa44';pwd=os.environ.pop('V44_EPHEMERAL')
    user=dict(user_id=44,username=name,display_name='V4.4 QA',is_active=True,role='user')
    tickets={};nonces=set()
    async def health(req):
        return web.json_response(dict(status='ok',password_encryption=info,server_time=iso(time.time())))
    async def login(req):
        body=await req.json()
        try:
            enc=base64.b64decode(body['password_encrypted'],validate=True)
            auth=json.loads(key.decrypt(enc,padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),algorithm=hashes.SHA256(),label=None)))
            ok=(body['user']==name and hmac.compare_digest(auth['p'],pwd) and abs(time.time()-auth['t'])<90 and auth['n'] not in nonces)
        except Exception:ok=False
        if not ok:return web.json_response(dict(error="invalid_credentials"),status=401)
        nonces.add(auth['n'])
        token=secrets.token_urlsafe(36)
        expire=tickets[token]=time.time()+3600*8
        return web.json_response(dict(ok=True,token=token,user=user,expires_at=iso(expire),expires_in=expire-time.time()))
    async def available(req):
        expire=tickets.get((await req.json()).get('token'),0)
        if expire<=time.time():return web.json_response(dict(available=False))
        return web.json_response(dict(available=True,user=user,session=dict(expires_at=iso(expire),expires_in=expire-time.time())))
    app=web.Application()
    app.router.add_get('/health',health);app.router.add_post('/login',login);app.router.add_post('/is_available',available)
    web.run_app(app,host='127.0.0.1',port=18088,access_log=None)

def gateway(folder):
    front=ROOT.parent/'web-frontend-master'
    sys.path.insert(0,str(front))
    from local_gateway import create_app,load_constant_config
    cfg=load_constant_config(front/'config/constant_config.json')
    cfg['gateway'].update(host='127.0.0.1',port=18098)
    cfg.update(agent_service_url=AGENT,library_server_url=CATALOG,speech_service_url='http://127.0.0.1:18088',
        browser_request_timeout_seconds=55, capture_timeout_seconds=65,agent_request_timeout_seconds=90)
    # Test-only quota in a new sqlite file, independent of all users and live services.
    cfg['agent_command_daily_limit']={'default':500,'user':500,'admin':500}
    folder.mkdir(parents=True,exist_ok=True)
    app=create_app(cfg,state_path=folder/'gateway_state.json',events_db_path=folder/'runtime_events.sqlite3')
    web.run_app(app,host='127.0.0.1',port=18098,access_log=None)

def brain(folder,path):
    cfg=config(folder,path,True)
    svc=AgentService(cfg,gateway_url=GATE,ols_url=CATALOG,joint_inventory=V/'runtime/catalog/joints.json')
    configure(svc.app.provider,path,version(path))
    assert not cfg.execution_enabled
    web.run_app(create_http_app(svc),host='127.0.0.1',port=18544,access_log=None)

@contextlib.contextmanager
def launch(path,folder):
    folder.mkdir(exist_ok=True,parents=True)
    for port in (18098,18544,18001,18088):
        with socket.socket() as sk:sk.bind(('127.0.0.1',port))
    secret=secrets.token_urlsafe(32)
    processes=[]
    def launch_child(name,cmd,port=None,login=False):
        env={k:v for k,v in os.environ.items() if not k.startswith(('XAUTH_','WEB_GATEWAY_','ROBOT_BRAIN_'))}
        env['XAUTH_BASE_URL']=QA_LOGIN
        if login:env['V44_EPHEMERAL']=secret
        with (folder/(name+'.log')).open("a") as log:
            proc=subprocess.Popen(cmd,env=env,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.PIPE)
        processes.append(proc)
        if port:
            end=time.monotonic()+70
            while time.monotonic()<end and proc.poll() is None:
                try:
                    with socket.create_connection(('127.0.0.1',port),.5):return proc
                except OSError:time.sleep(.25)
            raise RuntimeError('launch failed '+name)
        return proc
    try:
        launch_child('identity',[sys.executable,__file__,'identity'],18088,True)
        launch_child('ols',[sys.executable,__file__,'catalog'],18001)
        launch_child('agent',[sys.executable,__file__,'brain',str(folder/'brain'),path],18544)
        launch_child('gateway',[sys.executable,__file__,'gateway',str(folder/'gateway')],18098)
        ready=folder/'connected.json'
        if ready.exists():ready.unlink()
        p=launch_child('client',['node',str(D/'web_client.cjs'),str(folder)],login=True)
        end=time.monotonic()+120
        while time.monotonic()<end and not ready.is_file() and p.poll() is None:time.sleep(.5)
        if not ready.exists():raise RuntimeError('Browser QA startup failed')
        yield read(ready)['browser']
    finally:
        for proc in reversed(processes):
            if proc.poll() is not None:continue
            if proc is processes[-1]:
                proc.stdin.close()
                try:proc.wait(6)
                except subprocess.TimeoutExpired:pass
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(8)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(5)
if __name__=='__main__':
    kind=sys.argv[1]
    if kind=='identity':fixture()
    elif kind=='catalog':
        import catalog_server
        catalog_server.main(18001,'ols_web')
    elif kind=='gateway':gateway(Path(sys.argv[2]))
    elif kind=='brain':brain(Path(sys.argv[2]),sys.argv[3])
    elif kind=='check':
        with launch('B',R/'regression/webqa') as bid:
            for url in [GATE+'/brainCapabilities',GATE+'/getWorld',AGENT+'/health']:
                resp=httpx.get(url,headers={'X-WebEditor-Browser-ID':bid,'X-Browser-ID':bid},timeout=30,trust_env=False)
                print(url,resp.status_code,resp.text[:200],flush=True)
