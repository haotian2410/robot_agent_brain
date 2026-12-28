// Loopback UI acceptance for an isolated gateway with a disposable identity.
const fs = require("fs");
const {chromium}=require("playwright");
const root=process.env.O;
function localService(key,fallback){
  const port=Number(process.env[key] || fallback);
  if(!Number.isInteger(port) || port<1 || port>65535)throw new Error("Invalid port "+key);
  return "http://127.0.0.1:"+port;
}
const gateway=localService("QA_GATEWAY_PORT",18659);
const brain=localService("QA_BRAIN_PORT",18651);
const mode=process.env.MODE||"sim_truth";
const dir=root+"/accept/"+(process.env.SUITE||"browser")+"-"+mode;
fs.mkdirSync(dir,{recursive:true});
const save=(name,obj)=>fs.writeFileSync(dir+"/"+name+".json", JSON.stringify(obj,null,2));
(async()=>{
const browser = await chromium.launch({headless:true,args:["--enable-unsafe-swiftshader","--use-angle=swiftshader","--disable-dev-shm-usage"]});
const p=await browser.newPage({viewport:{width:1440,height:900},locale:"zh-CN"});
p.setDefaultTimeout(26000);
const screen=async name=>p.screenshot({path:dir+"/"+name+".png",timeout:15000});
const body=async()=> (await p.locator('body').innerText()).slice(-520);
p.on("pageerror",e=>console.log("page",e.message.slice(0,160)));
p.on("dialog",async d=>{console.log("dialog",d.message().slice(0,100));await d.accept()});
let i=0;
p.on("response",async r=>{const path=new URL(r.url()).pathname;
if(r.status()>=400 && !["/getCloudVersion","/ossUrl"].includes(path)) console.log('http',r.status(),path);
if(path==="/getWorld" && !r.ok()){
 try{const issue=await r.json();console.log("getWorld",r.request().method(),JSON.stringify(issue.error||issue.message||issue.code||Object.keys(issue)).slice(0,180))}catch{}
}
if(/(sessionState|agent\/sessions|api\/sessions|\/api\/agent\/jobs)/.test(path)&&r.ok()){
const index=++i;
try{const data=await r.json();save("resp-"+index,{path,status:r.status(),data})}catch{}}});
try{
await p.goto(gateway+"/");
await p.waitForTimeout(1000);
const cred=JSON.parse(fs.readFileSync(root+"/accept/ephemeral.json"));
console.log(await p.locator("input:visible").evaluateAll(ns=>ns.map(n=>[n.name,n.type,n.id])));
await p.locator('input[name=user]').fill(cred.username,{timeout:8000});
await p.locator('input[name=password]').fill(cred.password);
await p.locator('form button[type=submit]').click();
await p.locator('[data-runtime-mode="'+mode+'"]').click();
await p.waitForTimeout(4500);
const toggle=p.locator('.status-bar button').filter({hasText:/切换/}).last();
if(mode==='sim_vision' && await toggle.count() && (await toggle.innerText()).includes('纯仿真')){await toggle.click();await p.locator('[data-runtime-mode="'+mode+'"]').click();await p.waitForTimeout(4200)}
console.log("start",await body());
if(process.env.SCENE){
await p.locator('[data-asset-kind-nav="scene"]').click();
const target=p.locator('[data-asset-kind="scene"][data-asset-id="'+process.env.SCENE+'"]');
await p.locator('.asset-card').first().waitFor();
for(const category of await p.locator('.asset-category').all()){if(await target.count())break;await category.click()}
await target.click();await p.waitForTimeout(6200);
await p.locator('[data-asset-kind-nav="scene"]').click({timeout:22000});
}
await p.waitForTimeout(2800);
await screen("initial");
console.log("scene",await body());
const commands=JSON.parse(process.env.COMMANDS||"[]");
for(const [index,command] of commands.entries()){
if(Array.isArray(command)){
if(!await p.locator('[data-quick-command]').first().isVisible())await p.locator('[data-action="toggle-quick-commands"]').click();
for(const key of command) await p.locator('[data-quick-command="'+key+'"]').click()
}else await p.locator('#agent-input').fill(command);
const resp=p.waitForResponse(r=>r.url().endsWith('/api/agent/jobs')&&r.request().method()==='POST',{timeout:22000});
await p.locator('button.send').click();const answer=await resp;
const j=await answer.json();
const headers=await answer.request().allHeaders();
const read=async path=>{
const r=await p.request.get(gateway+"/api/"+path,
 {headers:{authorization:headers.authorization,"x-webeditor-browser-id":headers["x-webeditor-browser-id"]}});
if(!r.ok())throw Error(path+" "+r.status());
return r.json();
};
save(index+"-job",{body:answer.request().postDataJSON(),status:answer.status(),result:j});
if(!answer.ok())throw Error("gateway response "+JSON.stringify(j).slice(0,100));
const task=j.task_id||j.id||j.taskID;
if(!task)throw Error("gateway response fields "+Object.keys(j));
for(let n=0;n<310;n++){
await p.waitForTimeout(1000);
const r=await(await fetch(brain+'/queryTaskResult?taskID='+task)).json();
if(n===0) console.log("poll",task,Object.keys(r),r.status);
if(r.terminal===true||r.delivery_status||r.outcome){
 save(index+"-result",r); console.log("turn",index,r.delivery_status||r.outcome||r.state,r.reply||r.message); break}
if(n===309)throw Error("task polling timeout");
}
for(let poll=0;poll<80;poll++){
 const gw=await read("agent/jobs/"+task);
 if(gw.terminal){save(index+"-terminal",gw);break}
 if(poll===79)throw Error("Gateway did not publish the terminal result");
 await p.waitForTimeout(500);
}
if(process.env.REPLAY && (index===0||Array.isArray(command))){

 await screen("motion-"+index);
 await p.waitForTimeout(Number(process.env.REPLAY)*1000);
}
await p.waitForTimeout(2600);
save(index+"-state",await read("sessionState"));
await screen("step-"+index);
console.log("ui",(await body()).slice(-190));
}
}catch(e){console.log(e.message.slice(0,380),await body());await screen("issue");process.exitCode=1}
finally{await browser.close()}
})();
