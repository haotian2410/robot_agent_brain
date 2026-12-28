/* Playwright QA of the deployed application against a dedicated, local test identity provider.
 * No reading or attaching to any existing browser or user account. */
const {chromium}=require("playwright");
const fs=require('node:fs');
const path=require('node:path');
(async()=>{
 const dir=process.argv[2];
 const pass=process.env.V44_EPHEMERAL;
 if(!pass) throw Error("test identity unavailable");
 delete process.env.V44_EPHEMERAL;
 const b=await chromium.launch({headless:true,args:["--enable-unsafe-swiftshader","--use-angle=swiftshader","--disable-dev-shm-usage","--disable-background-networking"]});
 const ctx=await b.newContext({viewport:{width:1440,height:1000},locale:"zh-CN",serviceWorkers:'block'});
 const p=await ctx.newPage();
 const seen=new Set();
 await ctx.route('**/*',route=>{
   const url=new URL(route.request().url());
   if(['http:','https:'].includes(url.protocol) && !['127.0.0.1:18098','127.0.0.1:18001','127.0.0.1:18544'].includes(url.host))return route.abort();
   return route.continue();
 });
 let bid;
 p.on('request',r=>{const v=r.headers()['x-webeditor-browser-id']; if(v)bid=v;});
 p.on('response',r=>{if(r.status()>=400){const key=r.status()+' '+new URL(r.url()).pathname;if(!seen.has(key)){console.log(key);seen.add(key)}}});
 p.on('pageerror',e=>console.log('pageError',e.message.slice(0,100)));
 try{
  await p.goto('http://127.0.0.1:18098/',{waitUntil:'domcontentloaded'});
  await p.locator('input[type=password]').first().waitFor({timeout:18000});
  await p.locator('input:visible').first().fill('qa44');
  await p.locator('input[type=password]').first().fill(pass);
  await p.locator('input[type=password]').first().press('Enter');
  await p.waitForURL(url=>url.pathname!='/login',{timeout:20000});
  await p.locator("canvas").first().waitFor({state:'attached',timeout:60000});
  await p.waitForTimeout(2000);
  if(!bid)throw Error('missing test browser ID');
  console.log('loaded',new URL(p.url()).pathname,(await p.locator('body').innerText()).slice(0,250));
  await p.screenshot({path:path.join(dir,'startup.png')});
  fs.writeFileSync(path.join(dir,'connected.json'),JSON.stringify({browser:bid,fixture:'localhost QA',profile:'new',softwareRendering:true}));
  await new Promise(resolve=>{process.stdin.once('end',resolve);process.stdin.once('data',resolve);p.once('close',resolve);process.stdin.resume()});
 }catch(e){
  console.error(e.message.slice(0,480));
  console.error((await p.locator('body').innerText()).slice(0,300));
  await p.screenshot({path:path.join(dir,'startup-failed.png')});
  process.exitCode=1;
 }finally{await b.close()}
})().catch(e=>{console.error(e.message.slice(0,160));process.exitCode=1})
