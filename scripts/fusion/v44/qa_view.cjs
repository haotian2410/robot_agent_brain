const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");
const {pathToFileURL} = require('url')
const assert = require("node:assert/strict");
(async () => {
  const root = process.env.R, preview=process.argv.slice(2).includes("preview");
  const file=path.join(root,preview?"tools/qa/preview.html":"review.html");
  const browser=await chromium.launch({headless:true,args:["--disable-gpu","--disable-dev-shm-usage"]});
  try {
    const page=await browser.newPage({viewport:{width:1460,height:980},deviceScaleFactor:1});
    const issues=[];page.on("pageerror",e=>issues.push(String(e)));
    page.on("request",r=>{if (!r.url().startsWith("file://"))issues.push(r.url())});
    await page.goto(pathToFileURL(file).href);
    await page.locator("#paired tr").first().waitFor({timeout:4000});
    const n=await page.locator("#list button").count();
    if(!preview){assert.equal(n,180);assert.equal(await page.locator("#paired tbody tr").count(),9)}
    await page.locator('#needle').fill('drawer');
    assert.ok(await page.locator('#list button').count()>0);
    await page.locator('#needle').fill('');
    await page.locator('#risk').selectOption('rep');
    if(!preview)assert.equal(await page.locator("#list button").count(),17);
    await page.locator('#repeats').selectOption("2");
    assert.equal(await page.locator('#repeats').inputValue(),'2');
    await page.locator('#risk').selectOption('risk');
    assert.ok(await page.locator('#list button').count()>0);
    await page.locator("button[data-no='100']").click();
    assert.ok((await page.locator("#stage").innerText()).includes("drawer01"));
    await page.screenshot({path:path.join(root,"tools/qa/desktop.png")});
    await page.setViewportSize({width:414,height:865});
    await page.locator('#sec').selectOption('memory');
    await page.locator('#risk').selectOption('');
    assert.equal(await page.locator("#list button").count(),40);
    await page.screenshot({path:path.join(root,"tools/qa/mobile.png")});
    if(!preview){
      const hrefs=await page.locator("#stage a").evaluateAll(e=>e.map(x=>x.getAttribute("href")));
      assert.ok(hrefs.length>3);
      for(const href of hrefs)assert.ok(fs.existsSync(path.join(root,href)));
    }
    assert.deepEqual(issues,[]);
    console.log("OK",n);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
