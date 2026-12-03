'use strict';
// Real frontend and isolated synthetic HTTP routes; never contacts the user service.
const {chromium}=require('playwright');
const http=require('node:http');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const output=path.join(root,'data','qa','session-recovery-'+new Date().toISOString().replace(/[:.]/g,'-'));
fs.mkdirSync(output,{recursive:true});
const server=http.createServer((req,res)=>{
  const file=req.url==='/'?'index.html':req.url.slice(1).split('?')[0];
  if(!['index.html','app.js','advisor.js','creed.js','monitor.js','styles.css'].includes(file)){res.writeHead(404);return res.end();}
  res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');
  res.end(fs.readFileSync(path.join(root,'web',file)));
});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(check,label){for(let i=0;i<250;i++){if(await check())return;await delay(20);}throw Error('Timed out: '+label);}
const requests=[],errors=[],checks=[],accepted=[];const handlers=new Map();
let currentToken='synthetic-token-1',sessionBehavior=null,statsBehavior=null;
const count=pathname=>requests.filter(item=>item.path===pathname).length;
const expired={error:'合成会话凭证已过期',code:'session_expired'};
(async()=>{
  let browser,page;
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const base=`http://127.0.0.1:${server.address().port}`;
    browser=await chromium.launch({headless:true,channel:process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome'});
    page=await browser.newPage({viewport:{width:1440,height:1050},timezoneId:'Asia/Shanghai'});page.setDefaultTimeout(7000);page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(()=>{
      // Observe the actual app helper passed to its real advisor, without a production hook.
      let advisor;Object.defineProperty(window,'StockAdvisor',{configurable:true,get:()=>advisor,set:value=>{advisor=value;const render=value.render;value.render=function(ctx){window.__sessionTestApi=ctx.api;return render.call(this,ctx);};}});
    });
    await page.route('**/api/**',async route=>{
      try{
        const request=route.request(),pathname=new URL(request.url()).pathname,method=request.method(),body=method==='GET'?null:request.postDataJSON(),token=request.headers()['x-stockreview-token'];requests.push({path:pathname,method,body,token,raw:request.postData()});
        const send=(data,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(data)});
        if(handlers.has(pathname))return await handlers.get(pathname)({send,route,body,token,method});
        if(pathname==='/api/bootstrap')return send({token:'synthetic-token-1',app:{version:'SYNTHETIC'},profile:{},reviews:[],rules:[],sources:[],watchlist:{items:[],version:1},stats:{articles:12,cases:3,candidate_cases:1,summary_only:true},import_job:{id:'synthetic-import',status:'completed',total:12,processed:12}});
        if(pathname==='/api/advisor/status')return send({available:true,consent:true,engine:'codex'});
        if(pathname==='/api/advisor/reports'||pathname==='/api/reviews'||pathname==='/api/research/studies')return send({items:[]});
        if(pathname==='/api/creed/latest')return send({report:null,today:'2026-12-03',generated_today:false});
        if(pathname==='/api/watchlist')return send({items:[],version:1});
        if(pathname==='/api/library/stats'){if(statsBehavior)return await statsBehavior(send);return send({articles:12,cases:3,sources:[]});}
        if(pathname==='/api/session'){if(sessionBehavior){const behavior=sessionBehavior;sessionBehavior=null;return await behavior(send);}return send({token:currentToken});}
        if(pathname.startsWith('/api/test/')){if(token!==currentToken)return send(expired,403);accepted.push({path:pathname,body});return send({saved:true,path:pathname});}
        throw Error(`Unexpected synthetic API ${method} ${pathname}`);
      }catch(error){if(!page.isClosed())errors.push(error.message);return route.abort().catch(()=>{});}
    });
    await page.goto(base+'/#advice');await page.getByLabel('粘贴你的复盘',{exact:true}).waitFor();await until(()=>page.evaluate(()=>Boolean(window.__sessionTestApi)),'real API helper captured');const draft='合成未提交草稿，服务重连不能清掉这些输入。';await page.getByLabel('粘贴你的复盘',{exact:true}).fill(draft);
    const call=(pathname,options={})=>page.evaluate(async({pathname,options})=>{try{return {ok:true,data:await window.__sessionTestApi(pathname,options)};}catch(error){return {ok:false,message:error.message,status:error.status,code:error.code};}},{pathname,options});
    const post=pathname=>call(pathname,{method:'POST',body:{note:pathname}});
    assert.equal(count('/api/library/stats'),0);assert.equal(count('/api/session'),0);
    currentToken='synthetic-token-2';const original=await page.evaluate(async()=>{const body={note:'原请求正文',amount:2};const pending=window.__sessionTestApi('/api/test/once',{method:'POST',body});body.note='请求发出后的编辑';return pending;});assert.equal(original.saved,true);assert.equal(count('/api/session'),1);assert.equal(count('/api/test/once'),2);const attempts=requests.filter(item=>item.path==='/api/test/once');assert.equal(attempts[0].raw,attempts[1].raw);assert.equal(attempts[1].token,currentToken);assert.equal(accepted.filter(item=>item.path==='/api/test/once').length,1);assert.equal(await page.getByLabel('粘贴你的复盘',{exact:true}).inputValue(),draft);assert.equal(count('/api/bootstrap'),1);
    checks.push('precise expiry refreshes only the token and retries the exact serialized original once, preserving the real page draft');
    currentToken='synthetic-token-3';let releaseShared;const sharedBefore=count('/api/session');sessionBehavior=send=>new Promise(resolve=>{releaseShared=async()=>{await send({token:currentToken});resolve();};});const concurrent=Promise.all(['/api/test/concurrent-a','/api/test/concurrent-b','/api/test/concurrent-c'].map(post));await until(()=>Boolean(releaseShared)&&['a','b','c'].every(suffix=>count('/api/test/concurrent-'+suffix)===1),'all concurrent requests rejected before refresh');assert.equal(count('/api/session'),sharedBefore+1);await releaseShared();assert.ok((await concurrent).every(result=>result.ok));assert.equal(count('/api/session'),sharedBefore+1);for(const suffix of ['a','b','c'])assert.equal(count('/api/test/concurrent-'+suffix),2);
    checks.push('concurrent expiry responses share one refresh and each rejected request is retried once');
    currentToken='synthetic-token-4';let releaseLate;handlers.set('/api/test/late',({send,token,body})=>{if(token===currentToken){accepted.push({path:'/api/test/late',body});return send({saved:true});}return new Promise(resolve=>{releaseLate=async()=>{await send(expired,403);resolve();};});});const lateBefore=count('/api/session');const late=post('/api/test/late');await until(()=>Boolean(releaseLate),'old response delayed');assert.equal((await post('/api/test/faster')).ok,true);assert.equal(count('/api/session'),lateBefore+1);await releaseLate();assert.equal((await late).ok,true);assert.equal(count('/api/session'),lateBefore+1);
    checks.push('a late old-token expiry reuses the already refreshed token instead of starting another refresh');
    currentToken='synthetic-token-5';handlers.set('/api/test/still-expired',({send})=>send(expired,403));const repeatBefore=count('/api/session');const repeated=await post('/api/test/still-expired');assert.equal(repeated.ok,false);assert.equal(repeated.status,403);assert.equal(repeated.code,'session_expired');assert.equal(count('/api/test/still-expired'),2);assert.equal(count('/api/session'),repeatBefore+1);
    checks.push('a second precise 403 is returned to the caller, with no third request or refresh loop');
    const unrelatedBefore=count('/api/session');for(const [name,status,data] of [['other-forbidden',403,{error:'合成来源拒绝'}],['other-code',403,{error:'合成权限拒绝',code:'origin_rejected'}],['unauthorized',401,expired],['server-failure',500,expired]]){handlers.set('/api/test/'+name,({send})=>send(data,status));const result=await post('/api/test/'+name);assert.equal(result.ok,false);assert.equal(result.status,status);assert.equal(count('/api/test/'+name),1);}assert.equal(count('/api/session'),unrelatedBefore);
    checks.push('other 403 codes, 401 and server failures are never refreshed or replayed');
    handlers.set('/api/test/network',({route})=>route.abort('failed'));assert.equal((await post('/api/test/network')).ok,false);handlers.set('/api/test/malformed',({route})=>route.fulfill({status:403,contentType:'application/json',body:'{ malformed'}));assert.equal((await post('/api/test/malformed')).ok,false);let releaseTimeout;handlers.set('/api/test/timeout',({send})=>new Promise(resolve=>{releaseTimeout=async()=>{await send({saved:true});resolve();};}));const timeout=await call('/api/test/timeout',{method:'POST',body:{note:'超时不重放'},timeout:50});assert.equal(timeout.ok,false);assert.match(timeout.message,/响应超时/);await releaseTimeout();for(const name of ['network','malformed','timeout'])assert.equal(count('/api/test/'+name),1);assert.equal(count('/api/session'),unrelatedBefore);
    checks.push('network loss, invalid JSON and timeout never replay a potentially uncertain mutation');
    currentToken='synthetic-token-6';sessionBehavior=send=>send({error:'合成凭证端点失败'},503);const failedRefresh=await post('/api/test/refresh-failure');assert.equal(failedRefresh.ok,false);assert.equal(failedRefresh.status,503);assert.equal(count('/api/test/refresh-failure'),1);sessionBehavior=send=>send({token:''});const missingToken=await post('/api/test/missing-token');assert.equal(missingToken.ok,false);assert.match(missingToken.message,/有效会话凭证/);assert.equal(count('/api/test/missing-token'),1);assert.equal((await post('/api/test/after-refresh-failure')).ok,true);
    checks.push('failed or malformed refresh does not replay the action, releases the shared lock, and allows a later explicit attempt');
    currentToken='synthetic-token-7';const keepaliveBefore=count('/api/session');const keepalive=await call('/api/test/keepalive',{method:'POST',body:{session_id:'synthetic'},keepalive:true});assert.equal(keepalive.ok,false);assert.equal(count('/api/test/keepalive'),1);assert.equal(count('/api/session'),keepaliveBefore);
    let releaseClosing;handlers.set('/api/test/closing',({send})=>new Promise(resolve=>{releaseClosing=async()=>{await send(expired,403);resolve();};}));const closing=post('/api/test/closing');await until(()=>Boolean(releaseClosing),'response pending at pagehide');await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));await releaseClosing();assert.equal((await closing).ok,false);assert.equal(count('/api/session'),keepaliveBefore);assert.equal(count('/api/test/closing'),1);await page.evaluate(()=>window.dispatchEvent(new Event('pageshow')));
    checks.push('keepalive and a request rejected after pagehide neither renew credentials nor replay');
    let releaseClosingRefresh;sessionBehavior=send=>new Promise(resolve=>{releaseClosingRefresh=async()=>{await send({token:currentToken});resolve();};});const closingRefresh=post('/api/test/closing-refresh');await until(()=>Boolean(releaseClosingRefresh),'refresh pending at pagehide');await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));await releaseClosingRefresh();assert.equal((await closingRefresh).ok,false);assert.equal(count('/api/test/closing-refresh'),1);await page.evaluate(()=>window.dispatchEvent(new Event('pageshow')));assert.equal((await post('/api/test/restored')).ok,true);assert.equal(await page.getByLabel('粘贴你的复盘',{exact:true}).inputValue(),draft);assert.equal(count('/api/bootstrap'),1);
    checks.push('pagehide during credential refresh cancels the replay; returning to the page retains the draft and usable API');
    const statsReleases=[];statsBehavior=send=>new Promise(resolve=>statsReleases.push(async source=>{await send({articles:12,cases:3,sources:[{source,count:12,first_date:'2020-01-01',last_date:'2026-12-03'}]});resolve();}));
    const nav=async name=>{await page.getByRole('link',{name:new RegExp(name)}).click();await page.getByRole('heading',{name,exact:true}).waitFor();};await nav('研究与设置');await page.getByLabel('其他约束',{exact:true}).waitFor();await until(()=>statsReleases.length===1,'optional stats hung');await page.getByLabel('其他约束',{exact:true}).fill('统计等待期间输入不能丢失');assert.equal(await page.getByRole('button',{name:'保存风险边界',exact:true}).isEnabled(),true);assert.equal(count('/api/bootstrap'),1);
    await nav('复盘建议');assert.equal(await page.getByLabel('粘贴你的复盘',{exact:true}).inputValue(),draft);await nav('研究与设置');await until(()=>statsReleases.length===2,'new optional stats request');await statsReleases[1]('较新统计来源');await page.getByText('较新统计来源',{exact:true}).waitFor();assert.equal(await page.getByLabel('其他约束',{exact:true}).inputValue(),'统计等待期间输入不能丢失');await statsReleases[0]('过期统计来源');await delay(30);assert.equal(await page.getByText('过期统计来源',{exact:true}).count(),0);assert.equal(await page.getByText('较新统计来源',{exact:true}).count(),1);assert.equal(await page.getByLabel('其他约束',{exact:true}).inputValue(),'统计等待期间输入不能丢失');
    checks.push('optional statistics never block home or settings forms; late older statistics cannot overwrite newer data or clear inputs');
    await page.screenshot({path:path.join(output,'session-recovery-settings.png'),fullPage:true});await nav('复盘建议');assert.equal(count('/api/bootstrap'),1);assert.equal(await page.getByLabel('粘贴你的复盘',{exact:true}).inputValue(),draft);assert.deepEqual(errors,[]);
    const result={ok:true,checks,sessionReads:count('/api/session'),bootstrapReads:count('/api/bootstrap'),statsReads:count('/api/library/stats'),errors,output};fs.writeFileSync(path.join(output,'result.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result,null,2));
  }catch(error){if(page&&!page.isClosed()){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(output,'failure-body.txt'),await page.locator('body').innerText().catch(()=>''));}console.error(error);console.error(JSON.stringify({output,checks,errors},null,2));process.exitCode=1;}
  finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})();
