// Anonymous smoke test. Never submits a login or writes a user scene.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const out = path.join(process.env.O,"tests");
const origin = "http://127.0.0.1:18659";

(async () => {
  const browser=await chromium.launch({headless:true,args:["--enable-unsafe-swiftshader","--use-angle=swiftshader","--disable-dev-shm-usage"]});
  try {
    const page=await browser.newPage({viewport:{width:1440,height:900},locale:"zh-CN"});
    const errors=[];
    page.on("pageerror", error => errors.push(error.name));
    const home=await page.goto(origin + "/");
    await page.locator('input[name=user]').waitFor({state:"visible"});
    await page.locator('input[name=password]').waitFor({state:"visible"});
    const login=await page.request.get(origin + "/api/auth/bootstrap");
    const session=await page.request.get(origin + "/api/sessionState");
    const result={home:home.status(),title:await page.title(),login_available:login.status(),anonymous_session:session.status(),errors};
    await page.screenshot({path:path.join(out,"login.png")});
    await fs.writeFile(path.join(out,"anonymous.json"),JSON.stringify(result,null,2));
    console.log(result);
    assert.equal(result.home,200);
    assert.equal(result.login_available,200);
    assert.equal(result.anonymous_session,401);
    assert.equal(errors.length,0);
  } finally {
    await browser.close();
  }
})().catch(e => {console.error(e.message);process.exitCode=1});

