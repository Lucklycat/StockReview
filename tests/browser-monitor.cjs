'use strict';
// Entirely synthetic API, isolated browser profile, no running application or model calls.
const {chromium}=require('playwright');
const http=require('node:http');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const output=path.join(root,'data','qa','monitor-'+new Date().toISOString().replace(/[:.]/g,'-'));
fs.mkdirSync(output,{recursive:true});
const server=http.createServer((req,res)=>{
  const filename=req.url==='/'?'index.html':req.url.slice(1).split('?')[0];
  if(!['index.html','app.js','advisor.js','creed.js','monitor.js','styles.css'].includes(filename)){res.writeHead(404);return res.end();}
  res.setHeader('Content-Type',filename.endsWith('.js')?'application/javascript':filename.endsWith('.css')?'text/css':'text/html');
  res.end(fs.readFileSync(path.join(root,'web',filename)));
});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(check,label){for(let i=0;i<150;i++){if(await check())return;await delay(20);}throw Error('Timed out: '+label);}
const copy=value=>JSON.parse(JSON.stringify(value));
const stamp='2026-11-30T10:00:00+08:00';
const review={id:'synthetic-review',date:'2026-11-29',phase:'盘前',journal_text:'合成验收复盘：原计划失效时复核持仓。',holdings:[{symbol:'sz000001',name:'合成持仓'}],candidates:[{symbol:'sh600001',name:'合成候选'}]};
const watchlist=Array.from({length:22},(_,i)=>({symbol:`sh${600000+i}`,name:`合成证券 ${i+1}`}));
const report={id:'synthetic-report',title:'合成验收 · 持仓与计划复核',mode:'trade',as_of:stamp,created_at:'2026-11-30T10:00:02+08:00',summary:'这里只验证显示与交互，不是投资建议。',cards:[{title:'原计划失效需要复核',judgment:'先检查失效条件，再考虑减仓。',reason:'合成观察中出现原计划需要重新核验的变化。',condition:'以原计划的失效条件和当时可交易性为准。',verdict:'reduce',evidence_ids:['evidence-1']},{title:'行情不等于结论',judgment:'价格短时变动本身不能决定卖出。',reason:'本条只展示当批行情与原计划推断。',condition:'观察缺口补齐后再改变判断。',verdict:'wait',evidence_ids:[]}],evidence:[{id:'evidence-1',article_id:'synthetic-article',title:'合成原文：计划与失效',quote:'原计划需要明确失效条件。',content_hash:'synthetic-hash',date:'2020-01-01',source:'合成验收'}],limitations:['全部证券、事件与报告均为合成验收数据。']};
const quote=(status='live')=>({symbol:'sh600000',name:'合成证券 1',price:10.12,change_pct:1.2,market_time:'2026-11-30T10:00:03+08:00',received_at:'2026-11-30T10:00:04+08:00',source:'合成行情接口',cached:false,status});
const event=id=>({id,symbol:'sh600000',name:'合成证券 1',kind:'quick_move',title:`合成变化 ${id}`,message:'仅用于验证关键变化提示，不代表真实行情。',severity:'warning',observed_at:'2026-11-30T10:00:03+08:00',source:'price_observation',metrics:{delta_pct:1.2}});
const initial=()=>({session_id:null,running:false,status:'stopped',config:{symbols:['sh600000'],review_id:'',auto_advice:true},watchlist:copy(watchlist),quotes:[],events:[],new_event_ids:[],advisor_job:null,latest_report:null,last_checked_at:null,next_poll_ms:3000,warning:'',pending_reassessment:false});
let snapshot=initial(),consent=true,startFailure=false,tickBehavior=null,startBehavior=null,stopBehavior=null,removeBehavior=null,watchBehavior=null,reviewBehavior=null,watchlistVersion=1;
const counts={start:0,tick:0,stop:0,watch:0,remove:0,watchSave:0,model:0,consent:0};
const requests=[],errors=[],checks=[];let inTick=0,maxTick=0;
async function routeApi(route){
  const request=route.request(),url=new URL(request.url()),name=url.pathname,method=request.method();
  const body=method==='GET'?null:request.postDataJSON();requests.push({name,method,body,query:url.search});
  const respond=(value,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(value)});
  if(method!=='GET')assert.equal(request.headers()['x-stockreview-token'],'synthetic-token');
  if(name==='/api/bootstrap')return respond({token:'synthetic-token',app:{version:'TEST'},profile:{},reviews:[review],rules:[],stats:{}});
  if(name==='/api/reviews')return respond({items:[review]});
  if(name==='/api/reviews/synthetic-review'){if(reviewBehavior){const behavior=reviewBehavior;reviewBehavior=null;return behavior(respond);}return respond(review);}
  if(name==='/api/advisor/status')return respond({available:true,consent,engine:'codex'});
  if(name==='/api/advisor/reports')return respond({items:[]});
  if(name==='/api/creed/latest')return respond({report:null,today:'2026-11-30',generated_today:false});
  if(name==='/api/advisor/jobs'&&method==='POST'){counts.model++;assert.equal(body.mode,'trade');return respond({id:'synthetic-job',status:'completed',result:report});}
  if(name==='/api/advisor/consent'){counts.consent++;return respond({error:'Unexpected consent request'},500);}
  if(name==='/api/articles/synthetic-article')return respond({id:'synthetic-article',title:'合成原文：计划与失效',content_hash:'synthetic-hash',source:'合成验收',body:'原计划需要明确失效条件。',images:[]});
  if(name==='/api/monitor'&&method==='GET')return respond(snapshot);
  if(name==='/api/research/studies')return respond({items:[]});
  if(name==='/api/library/stats')return respond({articles:0,cases:0,sources:[]});
  if(name==='/api/watchlist'&&method==='GET')return respond({items:snapshot.watchlist,version:watchlistVersion});
  if(name==='/api/watchlist'&&method==='PUT'){
    counts.watchSave++;if(body.expected_version!==watchlistVersion)return respond({error:'合成自选版本冲突，请重新读取后再保存'},409);
    watchlistVersion++;snapshot={...snapshot,watchlist:body.items};return respond({items:snapshot.watchlist,version:watchlistVersion});
  }
  if(name==='/api/monitor/watch'){
    counts.watch++;if(watchBehavior){const behavior=watchBehavior;watchBehavior=null;return behavior(respond,body);}const item={symbol:body.symbol,name:'核验后的合成证券'};snapshot.watchlist.push(item);watchlistVersion++;return respond({item,items:snapshot.watchlist});
  }
  if(name==='/api/monitor/watch/remove'){
    counts.remove++;if(removeBehavior){const behavior=removeBehavior;removeBehavior=null;return behavior(respond,body);}
    if(snapshot.running)return respond({error:'请先停止盯盘再删除关注'},409);
    watchlistVersion++;snapshot={...snapshot,watchlist:snapshot.watchlist.filter(item=>item.symbol!==body.symbol),config:{...snapshot.config,symbols:(snapshot.config.symbols||[]).filter(symbol=>symbol!==body.symbol)}};return respond(snapshot);
  }
  if(name==='/api/monitor/start'){
    counts.start++;if(startFailure){startFailure=false;return respond({error:'合成启动失败'},500);}
    snapshot={...snapshot,config:body,session_id:`synthetic-session-${counts.start}`,running:true,status:'running',quotes:[],events:[],new_event_ids:[],latest_report:null,advisor_job:null,next_poll_ms:3000,warning:''};
    if(startBehavior){const behavior=startBehavior;startBehavior=null;return behavior(respond,copy(snapshot));}
    return respond(snapshot);
  }
  if(name==='/api/monitor/stop'){counts.stop++;snapshot={...snapshot,running:false,status:'stopped',new_event_ids:[]};if(stopBehavior){const behavior=stopBehavior;stopBehavior=null;return behavior(respond,copy(snapshot),body);}return respond(snapshot);}
  if(name==='/api/monitor/tick'){
    counts.tick++;inTick++;maxTick=Math.max(maxTick,inTick);
    try{
      if(tickBehavior){const behavior=tickBehavior;tickBehavior=null;return await behavior(respond,copy(snapshot));}
      snapshot={...snapshot,quotes:[quote()],last_checked_at:'2026-11-30T10:00:04+08:00',new_event_ids:[]};return await respond(snapshot);
    }finally{inTick--;}
  }
  throw Error(`Unmocked API ${method} ${name}`);
}
async function prepare(page){
  page.setDefaultTimeout(7000);
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/**',route=>routeApi(route).catch(error=>{errors.push(error.message);return route.abort();}));
  await page.addInitScript(()=>{
    window.__sounds=0;window.__audioFailure=false;window.__resumeFailure=false;window.__visibility='visible';
    Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>window.__visibility});
    Object.defineProperty(document,'hidden',{configurable:true,get:()=>window.__visibility==='hidden'});
    class SyntheticAudioContext{
      constructor(){this.state='suspended';this.currentTime=0;this.destination={};}
      async resume(){if(window.__resumeFailure)throw Error('合成音频拒绝');this.state='running';}
      createOscillator(){if(window.__audioFailure)throw Error('合成播放失败');return {frequency:{value:0},connect(){},disconnect(){},start(){window.__sounds++;},stop(){}};}
      createGain(){return {gain:{setValueAtTime(){},linearRampToValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){},disconnect(){}};}
    }
    window.AudioContext=SyntheticAudioContext;
  });
  await page.clock.install({time:new Date('2026-11-30T02:00:00Z')});
  await page.clock.pauseAt(new Date('2026-11-30T02:00:00Z'));
  // Exercise timers independently while keeping synthetic supplier timestamps fresh.
  await page.clock.setFixedTime(new Date('2026-11-30T02:00:05Z'));
}
(async()=>{
  let browser,page;
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    const base=`http://127.0.0.1:${server.address().port}`;
    browser=await chromium.launch({headless:true,channel:process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome'});
    page=await browser.newPage({viewport:{width:1440,height:1050},timezoneId:'Asia/Shanghai'});await prepare(page);
    const nav=async name=>{await page.getByRole('link',{name:new RegExp(name)}).click();await page.getByRole('heading',{name,exact:true}).waitFor();};
    const advance=async ms=>{await page.clock.runFor(ms);await delay(35);};
    const sounds=()=>page.evaluate(()=>window.__sounds);
    const start=async()=>{const before=counts.start;await page.getByRole('button',{name:/^(开始|继续)盯盘$/}).click();await until(()=>counts.start===before+1,'start');await page.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();await delay(40);};
    const stop=async()=>{const before=counts.stop;await page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>counts.stop===before+1,'stop');await until(()=>page.getByRole('button',{name:'继续盯盘',exact:true}).isEnabled(),'continue enabled');};
    await page.goto(base+'/#monitor');await page.getByRole('heading',{name:'自动盯盘',exact:true}).waitFor();await page.getByLabel('关注 合成证券 1',{exact:true}).waitFor();
    await advance(10000);assert.equal(counts.start,0);assert.equal(counts.tick,0);assert.equal(counts.model,0);
    for(let i=2;i<=20;i++)await page.getByLabel(`关注 合成证券 ${i}`,{exact:true}).check();
    await page.getByLabel('关注 合成证券 21',{exact:true}).click();assert.equal(await page.getByLabel('关注 合成证券 21',{exact:true}).isChecked(),false);
    for(let i=2;i<=20;i++)await page.getByLabel(`关注 合成证券 ${i}`,{exact:true}).uncheck();
    checks.push('opening does not start polling or a model; at most 20 selected');
    await page.getByLabel('按代码添加关注',{exact:true}).fill('430001');await page.getByRole('button',{name:'核验并添加',exact:true}).click();await page.getByLabel('关注 核验后的合成证券',{exact:true}).waitFor();assert.equal(counts.watch,1);
    await page.getByLabel('关联复盘（可选）',{exact:true}).selectOption(review.id);await page.getByRole('button',{name:'载入持仓与候选',exact:true}).click();await page.getByLabel('关注 合成持仓',{exact:true}).waitFor();assert.equal(counts.watch,1);assert.equal(await page.getByLabel('关键变化后自动生成建议',{exact:true}).isChecked(),true);
    checks.push('code verification and saved review load; review symbols avoid duplicate watch requests');
    startFailure=true;await page.getByRole('button',{name:'开始盯盘',exact:true}).click();await page.getByText('合成启动失败',{exact:true}).waitFor();assert.equal(await page.getByLabel('关联复盘（可选）',{exact:true}).isEnabled(),true);
    await start();assert.equal(counts.consent,0);const startBody=requests.findLast(item=>item.name==='/api/monitor/start').body;assert.deepEqual(startBody.symbols,['sh600000','bj430001','sz000001','sh600001']);assert.equal(startBody.review_id,review.id);assert.equal(startBody.auto_advice,true);
    let release;
    tickBehavior=(respond,old)=>new Promise(resolve=>{release=async()=>{snapshot={...old,quotes:[quote()],events:[event('one')],new_event_ids:['one'],latest_report:report,advisor_job:{id:'auto-synthetic',status:'completed',stage:'合成分析已完成'},last_checked_at:'2026-11-30T10:00:04+08:00'};await respond(snapshot);resolve();};});
    await advance(3001);await until(()=>Boolean(release),'delayed first tick');await advance(9000);assert.equal(counts.tick,1);assert.equal(maxTick,1);await release();await until(async()=>await sounds()===2,'first event sound');
    await page.getByText('先检查失效条件，再考虑减仓。',{exact:true}).waitFor();await page.getByText('建议依据截至 2026/11/30 10:00:00',{exact:true}).waitFor();await page.getByText('供应商近期报价',{exact:true}).waitFor();await page.getByText('未命中缓存',{exact:true}).waitFor();
    checks.push('explicit start passes token/review/auto flag; only one quote request pending; report time remains separate');
    tickBehavior=async respond=>{snapshot={...snapshot,new_event_ids:['one']};await respond(snapshot);};await advance(3001);await until(()=>counts.tick===2,'repeat event');assert.equal(await sounds(),2);
    await page.getByRole('button',{name:'静音',exact:true}).click();tickBehavior=async respond=>{snapshot={...snapshot,events:[event('one'),event('two')],new_event_ids:['two']};await respond(snapshot);};await advance(3001);await page.getByText('合成变化 two',{exact:true}).waitFor();assert.equal(await sounds(),2);
    await page.getByRole('button',{name:'开启声音',exact:true}).click();await page.evaluate(()=>window.__audioFailure=true);await page.getByRole('button',{name:'试听提示音',exact:true}).click();await page.getByText(/提示音播放失败：合成播放失败/).waitFor();await page.evaluate(()=>window.__audioFailure=false);await page.getByRole('button',{name:'试听提示音',exact:true}).click();assert.equal(await sounds(),4);
    checks.push('same event does not ring twice; mute works; playback failure visible and retry succeeds');
    await page.locator('.monitor-advice').first().locator('summary').click();await page.getByRole('button',{name:'阅读原文',exact:true}).click();await page.getByRole('heading',{name:'合成原文：计划与失效',exact:true}).waitFor();assert.equal(requests.findLast(item=>item.name==='/api/articles/synthetic-article').query,'?content_hash=synthetic-hash');await page.getByRole('button',{name:'关闭详情',exact:true}).click();
    await page.locator('.monitor-advice').nth(1).locator('summary').click();await page.getByText('本条依据本次行情或原计划推断，没有引用历史原文。',{exact:true}).waitFor();
    await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:path.join(output,'monitor-desktop.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await page.screenshot({path:path.join(output,'monitor-mobile.png'),fullPage:true});await page.setViewportSize({width:1440,height:1050});
    checks.push('evidence drawer preserves content hash; market-only card honest; desktop and mobile layout');
    const beforeHidden=counts.tick,stopBefore=counts.stop;
    await page.evaluate(()=>{window.__visibility='hidden';document.dispatchEvent(new Event('visibilitychange'));});await advance(3001);await until(()=>counts.tick>beforeHidden,'hidden page still ticks');assert.equal(counts.stop,stopBefore);
    checks.push('hidden window does not POST stop and quote polling continues');
    let releaseVisible;tickBehavior=(respond,old)=>new Promise(resolve=>{releaseVisible=async()=>{snapshot={...old,quotes:[quote()],new_event_ids:[]};await respond(snapshot);resolve();};});const beforeVisible=counts.tick;
    await page.evaluate(()=>{window.__visibility='visible';document.dispatchEvent(new Event('visibilitychange'));});await advance(1);await until(()=>Boolean(releaseVisible),'visible page immediately refreshes');assert.equal(counts.tick,beforeVisible+1);
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));await nav('复盘建议');await nav('自动盯盘');await advance(6000);assert.equal(counts.tick,beforeVisible+1);assert.equal(maxTick,1);assert.equal(counts.stop,stopBefore);await releaseVisible();await until(()=>inTick===0,'visible refresh completed');await delay(40);
    await nav('复盘建议');let releaseReturn;tickBehavior=(respond,old)=>new Promise(resolve=>{releaseReturn=async()=>{snapshot={...old,new_event_ids:[]};await respond(snapshot);resolve();};});const beforeReturn=counts.tick;await nav('自动盯盘');await advance(1);await until(()=>Boolean(releaseReturn),'return to monitor immediately refreshes');assert.equal(counts.tick,beforeReturn+1);await nav('复盘建议');await nav('自动盯盘');await advance(6000);assert.equal(counts.tick,beforeReturn+1);assert.equal(maxTick,1);await releaseReturn();await until(()=>inTick===0,'return refresh completed');await delay(40);
    let releaseGetRace;tickBehavior=(respond,old)=>new Promise(resolve=>{snapshot={...old,events:[...old.events,event('get-race')],new_event_ids:['get-race']};const tickResult=copy(snapshot);releaseGetRace=async()=>{await respond(tickResult);resolve();};});await advance(3001);await until(()=>Boolean(releaseGetRace),'event created before delayed tick response');const soundsBeforeGetRace=await sounds();
    await page.evaluate(()=>{window.__raceToasts=0;window.__raceToastObserver=new MutationObserver(records=>{for(const record of records)for(const node of record.addedNodes)if(node.nodeType===1&&node.matches('.toast')&&node.textContent.includes('条新的价格变化'))window.__raceToasts++;});window.__raceToastObserver.observe(document.querySelector('#toast-region'),{childList:true});});
    await nav('复盘建议');await nav('自动盯盘');await page.getByText('合成变化 get-race',{exact:true}).waitFor();assert.equal(await sounds(),soundsBeforeGetRace);assert.equal(await page.evaluate(()=>window.__raceToasts),0);await releaseGetRace();await until(async()=>await sounds()===soundsBeforeGetRace+2,'GET-first event still rings on tick');await until(async()=>await page.evaluate(()=>window.__raceToasts)===1,'GET-first event toast once');await until(()=>inTick===0,'GET-first refresh settled');await delay(40);
    tickBehavior=async respond=>{snapshot={...snapshot,new_event_ids:['get-race']};await respond(snapshot);};const beforeRepeatGetRace=counts.tick;await advance(3001);await until(()=>counts.tick>beforeRepeatGetRace,'repeat GET-first event');await until(()=>inTick===0,'repeat event settled');assert.equal(await sounds(),soundsBeforeGetRace+2);assert.equal(await page.evaluate(()=>window.__raceToasts),1);await page.evaluate(()=>window.__raceToastObserver.disconnect());
    checks.push('active status GET may display an event before its delayed tick without consuming its one toast and sound');await stop();
    checks.push('visibility and returning to monitor refresh promptly without overlapping an in-flight batch; manual stop still works');
    await start();tickBehavior=async respond=>{snapshot={...snapshot,status:'closed',quotes:[quote('closed')],next_poll_ms:60000,warning:'合成休市快照',new_event_ids:[]};await respond(snapshot);};await advance(3001);await page.getByText('休市 · 降频检查',{exact:true}).waitFor();const closedCount=counts.tick;await advance(59000);assert.equal(counts.tick,closedCount);await advance(1001);await until(()=>counts.tick===closedCount+1,'closed 60 second backoff');await stop();
    checks.push('closed quotes labelled and server 60 second interval honored');
    await start();tickBehavior=async respond=>respond({error:'合成行情连接失败'},503);await advance(3001);await page.getByText(/本批报价未完成：合成行情连接失败/).waitFor();const failedCount=counts.tick;await advance(5000);assert.equal(counts.tick,failedCount);await advance(1001);await until(()=>counts.tick===failedCount+1,'error backoff');await stop();
    checks.push('failed request backs off without inventing quotes; retry resumes');
    await start();const stopCountBeforeMismatch=counts.stop;const soundsBeforeMismatch=await sounds();tickBehavior=async(respond,old)=>respond({...old,session_id:'foreign-session',quotes:[{...quote(),price:9999}],events:[event('foreign')],new_event_ids:['foreign']});await advance(3001);await page.getByText('这批响应不属于本页会话，未采用其报价、事件或建议。',{exact:true}).waitFor();const mismatchCount=counts.tick;await advance(9000);assert.equal(counts.tick,mismatchCount);assert.equal(counts.stop,stopCountBeforeMismatch);assert.equal(await sounds(),soundsBeforeMismatch);assert.equal(await page.getByText('合成变化 foreign',{exact:true}).count(),0);
    checks.push('foreign session response is discarded, local polling stops, other session is untouched');
    await start();const stopsBeforeConflict=counts.stop;tickBehavior=async respond=>respond({error:'盯盘会话已变化，请重新开始'},409);await advance(3001);await page.getByText('盯盘会话已被新会话替代，本页已暂停。请核对后手动继续。',{exact:true}).waitFor();const conflictCount=counts.tick;await advance(12000);assert.equal(counts.tick,conflictCount);assert.equal(counts.stop,stopsBeforeConflict);
    checks.push('HTTP 409 stops local polling immediately and never stops the replacement session');
    await start();let navigationRelease;tickBehavior=(respond,old)=>new Promise(resolve=>{navigationRelease=async()=>{snapshot={...old,events:[event('navigation')],new_event_ids:['navigation']};await respond(snapshot);resolve();};});await advance(3001);await until(()=>Boolean(navigationRelease),'pending navigation tick');const beforeNavigationSound=await sounds(),beforeNavigationStop=counts.stop;await nav('复盘建议');await page.locator('#monitor-global-status').waitFor();await page.getByRole('button',{name:'停止后台盯盘',exact:true}).waitFor();assert.equal(counts.stop,beforeNavigationStop);await navigationRelease();await until(async()=>await sounds()===beforeNavigationSound+2,'event sound while on advisor');await page.locator('.toast').filter({hasText:'条新的价格变化'}).last().waitFor();
    const backgroundTick=counts.tick;await advance(3001);await until(()=>counts.tick>backgroundTick,'internal page continues ticking');assert.equal(counts.stop,beforeNavigationStop);await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:path.join(output,'monitor-global-advisor.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await page.getByRole('button',{name:'停止后台盯盘',exact:true}).waitFor();await page.screenshot({path:path.join(output,'monitor-global-advisor-mobile.png'),fullPage:true});await page.setViewportSize({width:1440,height:1050});
    checks.push('internal navigation keeps polling, event sound, and global controls visible on desktop and mobile');
    let stoppedRelease;tickBehavior=(respond,old)=>new Promise(resolve=>{stoppedRelease=async()=>{await respond({...old,events:[event('after-manual-stop')],new_event_ids:['after-manual-stop']});resolve();};});await advance(3001);await until(()=>Boolean(stoppedRelease),'pending batch before global stop');const soundBeforeStop=await sounds(),stopBeforeGlobal=counts.stop;await page.getByRole('button',{name:'停止后台盯盘',exact:true}).click();await until(()=>counts.stop===stopBeforeGlobal+1,'global manual stop');await stoppedRelease();await delay(40);const globallyStoppedCount=counts.tick;await advance(12000);assert.equal(counts.tick,globallyStoppedCount);assert.equal(await sounds(),soundBeforeStop);
    checks.push('global manual stop works away from monitor and discards late events without restarting');
    await page.getByRole('tab',{name:'卖出 / 持有',exact:true}).click();await page.getByLabel('现在考虑减仓、退出，还是继续持有？',{exact:true}).fill('合成测试：持仓原计划失效后怎么核验？');await page.getByRole('button',{name:'看看卖出与持有',exact:true}).click();await page.getByText('考虑减仓/退出',{exact:true}).waitFor();assert.equal(counts.model,1);assert.equal(counts.consent,0);await page.getByText('交易建议',{exact:true}).first().waitFor();
    checks.push('trade tab sends mode=trade, shows reduce verdict, never repeats existing consent');
    await nav('自动盯盘');await until(()=>page.locator('#monitor-start').isEnabled(),'ready after return');let releaseStart;startBehavior=(respond,old)=>new Promise(resolve=>{releaseStart=async()=>{await respond(old);resolve();};});await page.locator('#monitor-start').click();await until(()=>Boolean(releaseStart),'pending start');await nav('复盘建议');await page.evaluate(()=>{window.__visibility='hidden';document.dispatchEvent(new Event('visibilitychange'));});const stopsBeforeLateStart=counts.stop,ticksBeforeLateStart=counts.tick;await releaseStart();await until(()=>page.getByRole('button',{name:'停止后台盯盘',exact:true}).isEnabled(),'pending start accepted across navigation');await delay(40);await advance(3001);await until(()=>counts.tick>ticksBeforeLateStart,'start continues after navigation and hiding');assert.equal(counts.stop,stopsBeforeLateStart);
    checks.push('switching page or hiding while start is pending still accepts the explicit start and begins polling');
    await page.evaluate(()=>{window.__visibility='visible';document.dispatchEvent(new Event('visibilitychange'));});await advance(1);await until(()=>inTick===0,'visible request settled');await delay(40);
    let closeRelease;tickBehavior=(respond,old)=>new Promise(resolve=>{closeRelease=async()=>{await respond({...old,events:[event('after-close')],new_event_ids:['after-close']});resolve();};});await advance(3001);await until(()=>Boolean(closeRelease),'pending batch before pagehide');const stopBeforeClose=counts.stop,soundBeforeClose=await sounds();await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));await until(()=>counts.stop===stopBeforeClose+1,'pagehide stops session');await closeRelease();await delay(40);const closedPageTicks=counts.tick;await advance(9000);assert.equal(counts.tick,closedPageTicks);assert.equal(await sounds(),soundBeforeClose);
    checks.push('pagehide still stops the session and ignores the final in-flight response');
    const closing=await browser.newPage({viewport:{width:1000,height:800},timezoneId:'Asia/Shanghai'});await prepare(closing);await closing.goto(base+'/#monitor');await until(()=>closing.locator('#monitor-start').isEnabled(),'fresh page ready for pending close');let closingStart;startBehavior=(respond,old)=>new Promise(resolve=>{closingStart=async()=>{await respond(old);resolve();};});await closing.locator('#monitor-start').click();await until(()=>Boolean(closingStart),'pending start before pagehide');const pendingCloseStops=counts.stop,pendingCloseTicks=counts.tick;await closing.evaluate(()=>window.dispatchEvent(new Event('pagehide')));await closingStart();await until(()=>counts.stop===pendingCloseStops+1,'returned session stopped after pagehide');await closing.clock.runFor(9000);await delay(35);assert.equal(counts.tick,pendingCloseTicks);await closing.close();
    checks.push('pagehide during a pending start stops the returned session without polling');
    const restarting=await browser.newPage({viewport:{width:1000,height:800},timezoneId:'Asia/Shanghai'});await prepare(restarting);await restarting.goto(base+'/#monitor');await until(()=>restarting.locator('#monitor-start').isEnabled(),'fresh page ready for pending-start stop');
    let releaseOldStart,oldSession,releaseCleanup;const startsBeforeRace=counts.start;
    startBehavior=(respond,old)=>new Promise(resolve=>{oldSession=old.session_id;releaseOldStart=async()=>{await respond(old);resolve();};});await restarting.locator('#monitor-start').click();await until(()=>Boolean(releaseOldStart),'start A pending');await restarting.getByRole('button',{name:'停止盯盘',exact:true}).click();assert.equal(await restarting.locator('#monitor-start').isDisabled(),true);assert.equal(await restarting.getByRole('button',{name:'核验并添加',exact:true}).isDisabled(),true);assert.equal(await restarting.getByRole('button',{name:'载入持仓与候选',exact:true}).isDisabled(),true);await restarting.evaluate(()=>document.querySelector('#monitor-start').click());assert.equal(counts.start,startsBeforeRace+1);
    stopBehavior=(respond,stopped)=>new Promise(resolve=>{releaseCleanup=async()=>{await respond(stopped);resolve();};});await releaseOldStart();await until(()=>Boolean(releaseCleanup),'late start A cleanup pending');assert.equal(requests.findLast(request=>request.name==='/api/monitor/stop').body.session_id,oldSession);assert.equal(await restarting.locator('#monitor-start').isDisabled(),true);assert.equal(await restarting.getByRole('button',{name:'核验并添加',exact:true}).isDisabled(),true);await restarting.evaluate(()=>document.querySelector('#monitor-start').click());assert.equal(counts.start,startsBeforeRace+1);
    await releaseCleanup();await until(()=>restarting.locator('#monitor-start').isEnabled(),'cleanup unlocks restart');await restarting.locator('#monitor-start').click();await restarting.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();assert.equal(counts.start,startsBeforeRace+2);assert.notEqual(snapshot.session_id,oldSession);await restarting.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>restarting.locator('#monitor-start').isEnabled(),'new session manually stopped');await restarting.close();
    checks.push('stopping a pending start blocks another start and edits until the old response and cleanup stop both finish');
    consent=false;const second=await browser.newPage({viewport:{width:390,height:844},timezoneId:'Asia/Shanghai'});await prepare(second);await second.goto(base+'/#monitor');await second.getByText(/尚未授权模型读取精选上下文/).waitFor();assert.equal(counts.consent,0);await second.close();
    checks.push('missing authorization explained without silently granting it or blocking quote-only use');
    // Removal uses a fresh synthetic view; no real watchlist or review is touched.
    consent=true;snapshot={...initial(),watchlist:copy(watchlist.slice(0,2)),config:{symbols:['sh600000','sh600001'],review_id:review.id,auto_advice:false}};
    const deletion=await browser.newPage({viewport:{width:390,height:844},timezoneId:'Asia/Shanghai'});await prepare(deletion);await deletion.goto(base+'/#monitor');await deletion.getByLabel('关注 合成证券 1',{exact:true}).waitFor();
    const deletionNav=async name=>{await deletion.getByRole('link',{name:new RegExp(name)}).click();await deletion.getByRole('heading',{name,exact:true}).waitFor();};
    await deletionNav('研究与设置');await deletion.getByLabel('代码，名称，板块',{exact:true}).waitFor();assert.ok((await deletion.getByLabel('代码，名称，板块',{exact:true}).inputValue()).includes('sh600000'));await deletionNav('自动盯盘');await deletion.getByLabel('关注 合成证券 1',{exact:true}).waitFor();
    const row=symbol=>deletion.locator(`[data-watch-symbol="${symbol}"]`);
    const remove=symbol=>row(symbol).getByRole('button',{name:/^删除关注 /});
    const deletionStart=()=>deletion.locator('#monitor-start');
    let rejectRemove;removeBehavior=respond=>new Promise(resolve=>{rejectRemove=async()=>{await respond({error:'合成删除失败'},500);resolve();};});
    const beforeRemove=counts.remove;await remove('sh600000').click();await until(()=>Boolean(rejectRemove),'pending failed removal');assert.equal(await row('sh600000').count(),1);assert.equal(await row('sh600000').locator('input').isChecked(),true);assert.equal(await deletionStart().isDisabled(),true);assert.equal(await deletion.getByRole('button',{name:'核验并添加',exact:true}).isDisabled(),true);assert.equal(await deletion.getByRole('button',{name:'载入持仓与候选',exact:true}).isDisabled(),true);assert.equal(await remove('sh600001').isDisabled(),true);
    await deletion.evaluate(()=>{document.querySelector('[data-watch-symbol="sh600000"] .monitor-remove').click();document.querySelector('#monitor-start').click();});assert.equal(counts.remove,beforeRemove+1);await rejectRemove();await deletion.locator('.toast.error').filter({hasText:'合成删除失败'}).waitFor();assert.equal(await row('sh600000').locator('input').isChecked(),true);assert.equal(await row('sh600000').count(),1);assert.equal(await deletionStart().isEnabled(),true);
    checks.push('pending removal locks start/add/load/other deletes; duplicate click is inert; failure preserves row and checkbox');
    removeBehavior=respond=>respond({error:'另一页面仍在盯盘，先停止后删除'},409);await remove('sh600000').click();await deletion.locator('.toast.error').filter({hasText:'另一页面仍在盯盘，先停止后删除'}).waitFor();assert.equal(await row('sh600000').locator('input').isChecked(),true);
    await remove('sh600000').click();await until(async()=>await row('sh600000').count()===0,'successful delete');assert.equal(snapshot.watchlist.some(item=>item.symbol==='sh600000'),false);assert.equal(snapshot.config.symbols.includes('sh600000'),false);
    await deletionNav('研究与设置');const watchText=deletion.getByLabel('代码，名称，板块',{exact:true});await watchText.waitFor();assert.equal((await watchText.inputValue()).includes('sh600000'),false);const readVersion=watchlistVersion;const staleText=(await watchText.inputValue())+'\nsh600000,不应复活的旧记录,';await watchText.fill(staleText);watchlistVersion++;await deletion.getByRole('button',{name:'保存自选',exact:true}).click();await deletion.locator('.toast.error').filter({hasText:'合成自选版本冲突'}).waitFor();assert.equal(requests.findLast(request=>request.name==='/api/watchlist'&&request.method==='PUT').body.expected_version,readVersion);assert.equal(await watchText.inputValue(),staleText);assert.equal(snapshot.watchlist.some(item=>item.symbol==='sh600000'),false);
    await deletionNav('自动盯盘');await deletion.getByLabel('关注 合成证券 2',{exact:true}).waitFor();await deletionNav('研究与设置');await watchText.waitFor();const beforeSaveVersion=watchlistVersion;for(let save=0;save<2;save++){const done=deletion.waitForResponse(response=>response.url().endsWith('/api/watchlist')&&response.request().method()==='PUT');await deletion.getByRole('button',{name:'保存自选',exact:true}).click();assert.equal((await done).status(),200);await until(()=>deletion.getByRole('button',{name:'保存自选',exact:true}).isEnabled(),'save unlocked');}assert.equal(watchlistVersion,beforeSaveVersion+2);assert.equal(requests.findLast(request=>request.name==='/api/watchlist'&&request.method==='PUT').body.expected_version,beforeSaveVersion+1);
    checks.push('settings re-reads after deletion; stale-version save is rejected without clearing textarea or resurrecting rows; successful save advances version');
    await deletionNav('自动盯盘');await deletion.reload();await deletion.getByLabel('关注 合成证券 2',{exact:true}).waitFor();assert.equal(await row('sh600000').count(),0);assert.equal(await row('sh600001').locator('input').isChecked(),true);
    checks.push('409 preserves selection; successful removal persists through reload and removes configured selection');
    await deletion.getByRole('button',{name:'载入持仓与候选',exact:true}).click();await deletion.getByLabel('关注 合成持仓',{exact:true}).waitFor();await remove('sz000001').click();await until(async()=>await row('sz000001').count()===0,'remove review-derived row');await deletion.getByRole('button',{name:'刷新状态',exact:true}).click();assert.equal(await row('sz000001').count(),0);assert.equal(review.holdings[0].symbol,'sz000001');await deletion.getByRole('button',{name:'载入持仓与候选',exact:true}).click();await deletion.getByLabel('关注 合成持仓',{exact:true}).waitFor();
    checks.push('review-derived row is removed locally, stays absent on refresh, and returns only after explicit review load');
    await deletionStart().click();await deletion.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();await deletion.locator('.monitor-config-details>summary').click();assert.equal(await remove('sh600001').isDisabled(),true);const runningRemoves=counts.remove;await deletion.evaluate(()=>document.querySelector('[data-watch-symbol="sh600001"] .monitor-remove').click());assert.equal(counts.remove,runningRemoves);await deletion.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>remove('sh600001').isEnabled(),'stop unlocks removal');
    await remove('sh600001').click();await until(async()=>await row('sh600001').count()===0,'delete saved last row');await remove('sz000001').click();await deletion.getByText('还没有关注证券',{exact:true}).waitFor();assert.equal(await deletionStart().isDisabled(),true);assert.equal(await deletion.getByRole('button',{name:'核验并添加',exact:true}).isEnabled(),true);await deletion.reload();await deletion.getByText('还没有关注证券',{exact:true}).waitFor();assert.equal(await deletionStart().isDisabled(),true);
    checks.push('running disables removal; deleting all rows persists an empty list and disables start while add remains available');
    let releaseAdd;watchBehavior=(respond,body)=>new Promise(resolve=>{releaseAdd=async()=>{const item={symbol:body.symbol,name:'核验后的合成证券'};snapshot.watchlist.push(item);await respond({item,items:snapshot.watchlist});resolve();};});await deletion.getByLabel('按代码添加关注',{exact:true}).fill('430001');await deletion.getByRole('button',{name:'核验并添加',exact:true}).click();await until(()=>Boolean(releaseAdd),'delayed add');assert.equal(await deletionStart().isDisabled(),true);assert.equal(await deletion.getByRole('button',{name:'载入持仓与候选',exact:true}).isDisabled(),true);await releaseAdd();await deletion.getByLabel('关注 核验后的合成证券',{exact:true}).waitFor();assert.equal(await deletionStart().isEnabled(),true);
    let releaseReview;reviewBehavior=respond=>new Promise(resolve=>{releaseReview=async()=>{await respond(review);resolve();};});await deletion.getByRole('button',{name:'载入持仓与候选',exact:true}).click();await until(()=>Boolean(releaseReview),'delayed review load');assert.equal(await remove('bj430001').isDisabled(),true);assert.equal(await deletionStart().isDisabled(),true);assert.equal(await deletion.getByRole('button',{name:'核验并添加',exact:true}).isDisabled(),true);await releaseReview();await deletion.getByLabel('关注 合成持仓',{exact:true}).waitFor();assert.equal(await remove('bj430001').isEnabled(),true);assert.ok(await deletion.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await deletion.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await deletion.screenshot({path:path.join(output,'monitor-remove-mobile.png'),fullPage:true});
    assert.equal(requests.some(request=>request.name.startsWith('/api/reviews/')&&request.method!=='GET'),false);await deletion.close();
    checks.push('adding to an empty list works; add and review load share the edit lock; original review never written; mobile delete layout fits');
    assert.equal(maxTick,1);assert.deepEqual(errors,[]);assert.equal(counts.consent,0);
    fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:true,checks,counts,errors},null,2));console.log(JSON.stringify({ok:true,checks,counts,output},null,2));
  }catch(error){
    if(page){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(output,'failure-body.txt'),await page.locator('body').innerText().catch(()=>''));}
    fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:false,checks,counts,errors,error:String(error)},null,2));console.error(error);console.log('Artifacts:',output);process.exitCode=1;
  }finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
})();
