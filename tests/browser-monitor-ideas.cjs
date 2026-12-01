'use strict';
// Isolated synthetic API only. Never connects to the application DB, quotes, or model.
const {chromium}=require('playwright');
const http=require('node:http');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const output=path.join(root,'data','qa','monitor-ideas-'+new Date().toISOString().replace(/[:.]/g,'-'));
fs.mkdirSync(output,{recursive:true});
const server=http.createServer((req,res)=>{
  const file=req.url==='/'?'index.html':req.url.slice(1).split('?')[0];
  if(!['index.html','app.js','advisor.js','creed.js','monitor.js','styles.css'].includes(file)){res.writeHead(404);return res.end();}
  res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');
  res.end(fs.readFileSync(path.join(root,'web',file)));
});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(check,label){for(let i=0;i<200;i++){if(await check())return;await delay(20);}throw Error('Timed out: '+label);}
const clone=value=>JSON.parse(JSON.stringify(value));
const stamp='2026-11-30T10:00:05+08:00';
const names={sh600000:'合成机会甲',sh600001:'合成机会乙',sh600002:'合成机会丙'};
const idea=(symbol,logic,updated=stamp)=>({symbol,name:names[symbol]||`合成 ${symbol}`,logic,created_at:updated,updated_at:updated});
const initial=(extra={})=>({session_id:null,running:false,status:'stopped',config_revision:1,config:{symbols:[],ideas:[],review_id:'',auto_advice:true},watchlist:[],quotes:[],events:[],new_event_ids:[],advisor_job:null,latest_report:null,last_checked_at:null,next_poll_ms:3000,warning:'',pending_reassessment:false,...extra});
const quote=symbol=>({symbol,name:names[symbol]||`合成 ${symbol}`,price:10.12,change_pct:1.2,market_time:'2026-11-30T10:00:04+08:00',received_at:stamp,source:'合成行情',cached:false,status:'live'});
const report=(id,revision,verdict='wait')=>({id,title:'合成机会逻辑复核',mode:'trade',as_of:stamp,created_at:stamp,monitor_config_revision:revision,summary:'仅用于验收，不是投资建议。',cards:[{title:'合成判断',judgment:`${id} 合成判断`,reason:'本次逻辑与模拟行情需要共同核对。',condition:'仅按合成条件验证交互。',symbols:['sh600000'],verdict,evidence_ids:[]}],evidence:[],limitations:[]});
const checks=[],errors=[],harnesses=[];
async function harness(browser,base,seed=initial()){
  const page=await browser.newPage({viewport:{width:1440,height:1050},timezoneId:'Asia/Shanghai'});
  const h={page,snapshot:clone(seed),counts:{start:0,stop:0,tick:0,ideas:0,model:0},requests:[],inTick:0,maxTick:0,ideaBehavior:null,tickBehavior:null,startBehavior:null};
  harnesses.push(h);page.setDefaultTimeout(7000);page.on('pageerror',error=>errors.push(error.message));
  h.applyIdea=body=>{
    const current=h.snapshot;
    if(body.expected_revision!==current.config_revision)return {error:'合成版本冲突，请重新读取',httpStatus:409};
    if(current.running&&body.session_id!==current.session_id)return {error:'合成会话已被替代',httpStatus:409};
    const baseSymbols=!current.running&&Array.isArray(body.base_symbols)?body.base_symbols:current.config.symbols;
    const symbols=[...new Set([...baseSymbols,body.symbol])];
    if(symbols.length>20)return {error:'每批最多关注 20 只，请先减少本次选择。',httpStatus:400};
    const prior=current.config.ideas.find(item=>item.symbol===body.symbol);
    const nextIdea={...idea(body.symbol,body.logic),created_at:prior?.created_at||stamp};
    h.snapshot={...current,config_revision:current.config_revision+1,config:{...current.config,symbols,ideas:[...current.config.ideas.filter(item=>item.symbol!==body.symbol),nextIdea]},watchlist:[...current.watchlist.filter(item=>item.symbol!==body.symbol),{symbol:body.symbol,name:nextIdea.name}],latest_report:null};
    return clone(h.snapshot);
  };
  await page.route('**/api/**',async route=>{
    try{
      const request=route.request(),url=new URL(request.url()),name=url.pathname,method=request.method();
      const body=method==='GET'?null:request.postDataJSON();h.requests.push({name,method,body});
      const send=(value,status=200)=>route.fulfill({status:value.httpStatus||status,contentType:'application/json',body:JSON.stringify(value)});
      if(method!=='GET')assert.equal(request.headers()['x-stockreview-token'],'synthetic-ideas-token');
      if(name==='/api/bootstrap')return send({token:'synthetic-ideas-token',app:{version:'SYNTHETIC'},profile:{},reviews:[],rules:[],stats:{}});
      if(name==='/api/reviews')return send({items:[]});
      if(name==='/api/advisor/status')return send({available:true,consent:true,engine:'codex'});
      if(name==='/api/advisor/reports')return send({items:[]});
      if(name==='/api/creed/latest')return send({report:null,today:'2026-11-30',generated_today:false});
      if(name==='/api/monitor'&&method==='GET')return send(h.snapshot);
      if(name==='/api/monitor/watch'){
        const item={symbol:body.symbol,name:`部分响应核验 ${body.symbol}`};h.snapshot={...h.snapshot,watchlist:[...h.snapshot.watchlist.filter(row=>row.symbol!==body.symbol),item]};
        return send(h.watchShape==='item'?{item}:h.watchShape==='items'?{item,items:h.snapshot.watchlist}:{item,watchlist:h.snapshot.watchlist});
      }
      if(name==='/api/monitor/ideas'){
        h.counts.ideas++;
        if(h.ideaBehavior){const behavior=h.ideaBehavior;h.ideaBehavior=null;return await behavior(send,body);}
        return send(h.applyIdea(body));
      }
      if(name==='/api/monitor/start'){
        h.counts.start++;
        h.snapshot={...h.snapshot,session_id:`ideas-session-${h.counts.start}`,running:true,status:'running',config:{...h.snapshot.config,...body},quotes:[],events:[],new_event_ids:[],latest_report:null};
        if(h.startBehavior){const behavior=h.startBehavior;h.startBehavior=null;return await behavior(send,clone(h.snapshot));}
        return send(h.snapshot);
      }
      if(name==='/api/monitor/stop'){h.counts.stop++;h.snapshot={...h.snapshot,running:false,status:'stopped'};return send(h.snapshot);}
      if(name==='/api/monitor/tick'){
        h.counts.tick++;h.inTick++;h.maxTick=Math.max(h.maxTick,h.inTick);
        try{
          if(h.tickBehavior){const behavior=h.tickBehavior;h.tickBehavior=null;return await behavior(send,clone(h.snapshot));}
          h.snapshot={...h.snapshot,quotes:h.snapshot.config.symbols.map(quote),last_checked_at:stamp,new_event_ids:[]};return await send(h.snapshot);
        }finally{h.inTick--;}
      }
      if(name==='/api/advisor/jobs'){h.counts.model++;throw Error('No direct model request expected');}
      throw Error(`Unmocked API ${method} ${name}`);
    }catch(error){errors.push(error.message);return route.abort();}
  });
  await page.addInitScript(()=>{
    window.__sounds=0;window.__visibility='visible';window.__adviceToasts=0;
    Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>window.__visibility});
    Object.defineProperty(document,'hidden',{configurable:true,get:()=>window.__visibility==='hidden'});
    class SyntheticAudioContext{
      constructor(){this.state='suspended';this.currentTime=0;this.destination={};}
      async resume(){this.state='running';}
      createOscillator(){return {frequency:{value:0},connect(){},disconnect(){},start(){window.__sounds++;},stop(){}};}
      createGain(){return {gain:{setValueAtTime(){},linearRampToValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){},disconnect(){}};}
    }
    window.AudioContext=SyntheticAudioContext;
  });
  await page.clock.install({time:new Date('2026-11-30T02:00:05Z')});await page.clock.pauseAt(new Date('2026-11-30T02:00:05Z'));await page.clock.setFixedTime(new Date('2026-11-30T02:00:05Z'));
  await page.goto(base+'/#monitor');await page.getByLabel('股票代码',{exact:true}).waitFor();
  await page.evaluate(()=>{window.__adviceObserver=new MutationObserver(records=>{for(const record of records)for(const node of record.addedNodes)if(node.nodeType===1&&node.matches('.toast')&&node.textContent.includes('盯盘建议更新：'))window.__adviceToasts++;});window.__adviceObserver.observe(document.querySelector('#toast-region'),{childList:true});});
  h.advance=async ms=>{await page.clock.runFor(ms);await delay(40);};
  h.fill=async(symbol,logic)=>{await page.getByLabel('股票代码',{exact:true}).fill(symbol);await page.getByLabel('买入逻辑',{exact:true}).fill(logic);};
  h.save=()=>page.getByRole('button',{name:/^(加入盯盘|保存逻辑)$/,exact:true}).click();
  h.sounds=()=>page.evaluate(()=>window.__sounds);
  h.notices=()=>page.evaluate(()=>window.__adviceToasts);
  h.nav=async name=>{await page.getByRole('link',{name:new RegExp(name)}).click();await page.getByRole('heading',{name,exact:true}).waitFor();};
  h.settled=async()=>{await until(()=>h.inTick===0,'tick settled');await delay(40);};
  return h;
}
(async()=>{
  let browser,active;
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const base=`http://127.0.0.1:${server.address().port}`;
    browser=await chromium.launch({headless:true,channel:process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome'});
    const h=active=await harness(browser,base);const {page}=h;
    await h.advance(9000);assert.deepEqual(h.counts,{start:0,stop:0,tick:0,ideas:0,model:0});
    await h.fill('600000','合成逻辑甲：承接确认后再观察，失效条件另行复核。');await h.save();
    await until(()=>h.counts.start===1,'inactive save auto-starts once');await page.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();
    assert.equal(h.requests.find(item=>item.name==='/api/monitor/ideas').body.session_id,null);assert.equal(h.requests.find(item=>item.name==='/api/monitor/ideas').body.expected_revision,1);assert.equal(h.snapshot.config.review_id,'');assert.deepEqual(h.snapshot.config.symbols,['sh600000']);
    checks.push('no automatic request on open; code plus logic starts once without a saved review or second click');
    const session=h.snapshot.session_id;await h.fill('600001','合成逻辑乙：仅核验相对强弱。');await h.save();await page.getByRole('button',{name:'修改买入逻辑 sh600001',exact:true}).waitFor();
    assert.equal(h.counts.start,1);assert.equal(h.counts.stop,0);assert.equal(h.snapshot.session_id,session);assert.equal(h.requests.findLast(item=>item.name==='/api/monitor/ideas').body.session_id,session);assert.equal(h.snapshot.config.ideas.length,2);
    checks.push('adding a second idea while active preserves the session and makes no stop or start call');
    await h.fill('600002','尚未提交的草稿必须保留。');const beforeDraftTick=h.counts.tick;await h.advance(3001);await until(()=>h.counts.tick>beforeDraftTick,'tick with draft');
    assert.equal(await page.getByLabel('股票代码',{exact:true}).inputValue(),'600002');assert.equal(await page.getByLabel('买入逻辑',{exact:true}).inputValue(),'尚未提交的草稿必须保留。');
    checks.push('quote refresh preserves unsubmitted stock and logic fields');
    await page.getByRole('button',{name:'修改买入逻辑 sh600000',exact:true}).click();assert.match(await page.getByLabel('买入逻辑',{exact:true}).inputValue(),/合成逻辑甲/);await page.getByLabel('买入逻辑',{exact:true}).fill('合成逻辑甲修订：跌破原计划条件就重新核验。');await page.getByRole('button',{name:'保存逻辑',exact:true}).click();
    await until(()=>h.snapshot.config.ideas.some(item=>item.logic==='合成逻辑甲修订：跌破原计划条件就重新核验。'),'logic saved');assert.equal(h.snapshot.config.ideas.length,2);assert.equal(h.counts.start,1);
    checks.push('editing an existing stock updates one logic record without duplicate rows or restarting');
    h.ideaBehavior=async send=>send({error:'合成保存失败'},500);await h.fill('600002','保存失败应完整留下这段草稿。');const failedRevision=h.snapshot.config_revision;await h.save();await page.getByText('合成保存失败',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('股票代码',{exact:true}).inputValue(),'600002');assert.equal(await page.getByLabel('买入逻辑',{exact:true}).inputValue(),'保存失败应完整留下这段草稿。');assert.equal(h.snapshot.config_revision,failedRevision);assert.equal(h.snapshot.config.ideas.length,2);
    checks.push('failed save preserves input, existing ideas, and the active session');
    const beforeConflict=h.counts.ideas,conflictBase=h.snapshot.config_revision;await h.fill('600002','冲突后保留，核对后由我再次保存。');h.tickBehavior=async send=>{h.snapshot={...h.snapshot,config_revision:conflictBase+1,config:{...h.snapshot.config,ideas:h.snapshot.config.ideas.map(item=>item.symbol==='sh600000'?{...item,logic:'另一页面已保存的合成逻辑。'}:item)}};await send(h.snapshot);};const beforeConflictTick=h.counts.tick;await h.advance(3001);await until(()=>h.counts.tick>beforeConflictTick,'new config arrives while old draft is edited');await h.settled();h.ideaBehavior=async(send,body)=>{assert.equal(body.expected_revision,conflictBase);return send({error:'合成逻辑版本冲突'},409);};await h.save();await page.getByText(/核对下方逻辑后可再次保存/).waitFor();await page.locator('[data-idea-symbol="sh600000"]').getByText('另一页面已保存的合成逻辑。',{exact:true}).waitFor();await h.advance(3001);assert.equal(h.counts.ideas,beforeConflict+1);assert.equal(await page.getByLabel('股票代码',{exact:true}).inputValue(),'600002');assert.equal(await page.getByLabel('买入逻辑',{exact:true}).inputValue(),'冲突后保留，核对后由我再次保存。');await h.save();await until(()=>h.counts.ideas===beforeConflict+2,'manual retry after conflict');await page.getByRole('button',{name:'修改买入逻辑 sh600002',exact:true}).waitFor();assert.equal(h.requests.findLast(item=>item.name==='/api/monitor/ideas').body.expected_revision,conflictBase+1);
    checks.push('409 reads latest logic and preserves the draft without automatic retry; a second explicit save uses the new revision');
    let releaseOldTick;h.tickBehavior=(send,old)=>new Promise(resolve=>{const stale={...old,latest_report:report('stale-report',old.config_revision,'consider')};releaseOldTick=async()=>{await send(stale);resolve();};});await h.advance(3001);await until(()=>Boolean(releaseOldTick),'old tick pending');const oldRevision=h.snapshot.config_revision;
    await h.fill('600002','合成逻辑丙：新版本不能被旧 tick 覆盖。');await h.save();await page.getByRole('button',{name:'修改买入逻辑 sh600002',exact:true}).waitFor();assert.equal(h.snapshot.config_revision,oldRevision+1);const beforeOldSound=await h.sounds();await releaseOldTick();await h.settled();
    assert.equal(await page.getByRole('button',{name:'修改买入逻辑 sh600002',exact:true}).count(),1);assert.equal(await page.getByText('stale-report 合成判断',{exact:true}).count(),0);assert.equal(await h.sounds(),beforeOldSound);assert.equal(await h.notices(),0);
    checks.push('older revision tick cannot overwrite new ideas or display and announce its obsolete report');
    async function deliver(id,verdict='wait',cards=null){
      h.tickBehavior=async send=>{h.snapshot={...h.snapshot,latest_report:{...report(id,h.snapshot.config_revision,verdict),...(cards?{cards}:{})}};await send(h.snapshot);};const prior=h.counts.tick;await h.advance(3001);await until(()=>h.counts.tick>prior,'report '+id);await h.settled();
    }
    h.tickBehavior=async send=>{const missing=report('unversioned-report',h.snapshot.config_revision);delete missing.monitor_config_revision;h.snapshot={...h.snapshot,latest_report:missing};await send(h.snapshot);};const beforeUnversionedTick=h.counts.tick;await h.advance(3001);await until(()=>h.counts.tick>beforeUnversionedTick,'unversioned report');await h.settled();assert.equal(await page.getByText('unversioned-report 合成判断',{exact:true}).count(),0);assert.equal(await h.notices(),0);assert.equal(await h.sounds(),beforeOldSound);
    checks.push('a legacy report without config revision is hidden and silent when tracked ideas exist');
    const beforeReports=await h.sounds();await deliver('first-current');await until(async()=>await h.notices()===1,'first current report notice');assert.equal(await h.sounds(),beforeReports+2);
    await deliver('first-current');assert.equal(await h.notices(),1);assert.equal(await h.sounds(),beforeReports+2);
    await deliver('same-direction');assert.equal(await h.notices(),1);assert.equal(await h.sounds(),beforeReports+2);
    await h.nav('复盘建议');await deliver('changed-direction','consider');await until(async()=>await h.notices()===2,'changed direction notice across page');assert.equal(await h.sounds(),beforeReports+4);assert.equal(h.counts.stop,0);await page.getByRole('button',{name:'停止后台盯盘',exact:true}).waitFor();
    checks.push('first current report and changed direction notify once; repeat IDs and same-direction reports stay quiet across internal pages');
    const card=(symbol,verdict,judgment)=>({...report('card',h.snapshot.config_revision,verdict).cards[0],symbols:[symbol],judgment});const firstUnchanged=card('sh600000','consider','甲的方向保持不变');
    await deliver('multi-baseline','wait',[firstUnchanged,card('sh600001','wait','乙首次进入合成观察')]);await until(async()=>await h.notices()===3,'second symbol first notice');assert.equal(await h.sounds(),beforeReports+6);
    await deliver('multi-second-changed','wait',[firstUnchanged,card('sh600001','consider','乙的方向本次改变，需要核验')]);await until(async()=>await h.notices()===4,'second symbol changed notice');assert.equal(await h.sounds(),beforeReports+8);await page.locator('.toast').filter({hasText:'盯盘建议更新：乙的方向本次改变，需要核验'}).waitFor();assert.equal(await page.locator('.toast').filter({hasText:'盯盘建议更新：甲的方向保持不变'}).count(),0);
    await deliver('multi-only-first','wait',[firstUnchanged]);assert.equal(await h.notices(),4);assert.equal(await h.sounds(),beforeReports+8);await deliver('multi-second-returns','wait',[firstUnchanged,card('sh600001','consider','乙仍保持此前方向')]);assert.equal(await h.notices(),4);assert.equal(await h.sounds(),beforeReports+8);
    checks.push('multi-stock alert names the changed second card; partial coverage and an unchanged returning card do not notify again');
    await h.nav('自动盯盘');await h.settled();await page.screenshot({path:path.join(output,'monitor-ideas-desktop.png'),fullPage:true});await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await page.getByLabel('股票代码',{exact:true}).waitFor();await page.screenshot({path:path.join(output,'monitor-ideas-mobile.png'),fullPage:true});await page.setViewportSize({width:1440,height:1050});
    checks.push('quick-entry form, saved logic, report and controls fit desktop and 390px layout');
    let releaseSave;h.ideaBehavior=(send,body)=>new Promise(resolve=>{const saved=h.applyIdea(body);releaseSave=async()=>{await send(saved);resolve();};});await h.fill('600002','提交中按停止，不得被迟到响应重新启动。');await h.save();await until(()=>Boolean(releaseSave),'save response delayed');const beforeStopStart=h.counts.start;await page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>h.counts.stop===1,'stop while saving');await releaseSave();await delay(50);const stoppedTicks=h.counts.tick;await h.advance(12000);assert.equal(h.counts.start,beforeStopStart);assert.equal(h.counts.tick,stoppedTicks);assert.equal(await page.locator('#monitor-global-status').isVisible(),false);
    checks.push('manual stop during an idea submission prevents its delayed response from reviving monitoring');
    await page.close();
    const old=idea('sh600000','昨日合成逻辑，需要今天重新核验。','2026-11-29T10:00:05+08:00');const oldHarness=active=await harness(browser,base,initial({config:{symbols:['sh600000'],ideas:[old],review_id:'',auto_advice:true},watchlist:[{symbol:old.symbol,name:old.name}]}));
    await oldHarness.page.getByText(/历史逻辑，修改保存后参与今日判断/).first().waitFor();await oldHarness.page.getByRole('button',{name:'修改买入逻辑 sh600000',exact:true}).click();await oldHarness.page.getByLabel('买入逻辑',{exact:true}).fill('今天重新核验后的合成逻辑。');await oldHarness.save();await until(()=>oldHarness.counts.start===1,'old idea saved and monitoring started');assert.equal(oldHarness.snapshot.config.ideas[0].updated_at,stamp);await oldHarness.page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>oldHarness.counts.stop===1,'stop old-idea harness');await oldHarness.page.close();
    checks.push('previous-day logic is labelled for updating and a save refreshes its date');
    const selected=active=await harness(browser,base,initial({config:{symbols:['sh600000'],ideas:[],review_id:'',auto_advice:true},watchlist:[{symbol:'sh600000',name:names.sh600000},{symbol:'sh600001',name:names.sh600001}]}));await selected.page.getByLabel('关注 合成机会乙',{exact:true}).check();await selected.fill('600002','与本页勾选的原关注一起启动。');await selected.save();await until(()=>selected.counts.start===1,'start with unsaved local selection');assert.deepEqual(selected.requests.find(item=>item.name==='/api/monitor/ideas').body.base_symbols,['sh600000','sh600001']);assert.deepEqual(selected.snapshot.config.symbols,['sh600000','sh600001','sh600002']);await selected.page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>selected.counts.stop===1,'stop local-selection harness');await selected.page.close();
    checks.push('inactive one-click entry preserves locally selected stocks through base_symbols');
    for(const cancel of ['complete','stop','pagehide']){
      const waiting=active=await harness(browser,base,initial({config:{symbols:['sh600000'],ideas:[],review_id:'',auto_advice:true},watchlist:[{symbol:'sh600000',name:names.sh600000}]}));
      await waiting.page.getByRole('button',{name:'开始盯盘',exact:true}).click();await waiting.page.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();let releaseStoppedTick;
      waiting.tickBehavior=(send,old)=>new Promise(resolve=>{releaseStoppedTick=async()=>{await send(old);resolve();};});await waiting.advance(3001);await until(()=>Boolean(releaseStoppedTick),'old active tick held for '+cancel);
      await waiting.page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>waiting.counts.stop===1,'first stop before '+cancel);await until(()=>waiting.page.getByLabel('股票代码',{exact:true}).isEnabled(),'idea entry unlocked after stop');
      await waiting.fill('600001','等待停止前的旧报价结束后，一键启动仍应生效。');await waiting.save();await until(()=>waiting.counts.ideas===1,'stopped idea saved for '+cancel);await until(()=>waiting.snapshot.config.ideas.length===1,'idea persisted while old tick pending');assert.equal(waiting.counts.start,1);assert.equal(await waiting.page.locator('#monitor-idea-submit').isDisabled(),true);await waiting.advance(6000);assert.equal(waiting.counts.start,1);assert.equal(waiting.counts.tick,1);
      if(cancel==='stop')await waiting.page.getByRole('button',{name:'停止盯盘',exact:true}).click();
      if(cancel==='pagehide')await waiting.page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));
      await releaseStoppedTick();await waiting.settled();
      if(cancel==='complete'){
        await until(()=>waiting.counts.start===2,'one-click start resumes after old tick completes');await waiting.page.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();assert.deepEqual(waiting.requests.findLast(item=>item.name==='/api/monitor/start').body.symbols,['sh600000','sh600001']);await waiting.advance(3001);await until(()=>waiting.counts.tick===2,'new session gets its first tick');await waiting.page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>waiting.counts.stop===2,'cleanup restarted session');
      }else{await waiting.advance(9000);assert.equal(waiting.counts.start,1);assert.equal(waiting.counts.tick,1);assert.equal(await waiting.page.locator('#monitor-global-status').isVisible(),false);}
      await waiting.page.close();checks.push(cancel==='complete'?'stopped one-click idea waits for an old pending tick and then starts exactly once':`while a stopped idea waits for the old tick, ${cancel} cancels the deferred start without revival`);
    }
    const partial=active=await harness(browser,base,initial({config_revision:7,config:{symbols:['sh600000'],ideas:[],review_id:'',auto_advice:true},watchlist:[{symbol:'sh600000',name:names.sh600000}]}));
    for(const [index,shape] of ['watchlist','items','item'].entries()){
      partial.watchShape=shape;const symbol=`sh${600010+index}`;await partial.page.getByLabel('按代码添加关注',{exact:true}).fill(symbol);await partial.page.getByRole('button',{name:'核验并添加',exact:true}).click();await partial.page.getByLabel(`关注 部分响应核验 ${symbol}`,{exact:true}).waitFor();assert.equal(await partial.page.getByLabel(`关注 部分响应核验 ${symbol}`,{exact:true}).isChecked(),true);
    }
    assert.equal(partial.counts.start,0);assert.equal(partial.snapshot.config_revision,7);await partial.page.close();checks.push('legacy verification responses with watchlist, items or item and no revision still display verified names when config revision is positive');
    const twenty=Array.from({length:20},(_,i)=>idea(`sh${600100+i}`,`合成逻辑 ${i+1}`));const full=active=await harness(browser,base,initial({config:{symbols:twenty.map(item=>item.symbol),ideas:twenty,review_id:'',auto_advice:true},watchlist:twenty.map(({symbol,name})=>({symbol,name}))}));
    assert.equal(await full.page.locator('details.monitor-ideas').evaluate(node=>node.open),false);checks.push('saved idea lists longer than three are collapsed by default');
    await full.fill('600002','第二十一只不能被加入。');const addButton=full.page.getByRole('button',{name:'加入盯盘',exact:true});if(await addButton.isEnabled())await addButton.click();await delay(60);assert.equal(full.snapshot.config.symbols.length,20);assert.equal(full.snapshot.config.ideas.length,20);assert.equal(full.counts.start,0);assert.equal(await full.page.getByLabel('买入逻辑',{exact:true}).inputValue(),'第二十一只不能被加入。');await full.page.close();
    checks.push('20-stock limit prevents a twenty-first entry without discarding the draft or starting an invalid batch');
    assert.deepEqual(errors,[]);for(const item of harnesses){assert.equal(item.counts.model,0);assert.ok(item.maxTick<=1);assert.equal(item.requests.some(request=>request.name.startsWith('/api/reviews/')&&request.method!=='GET'),false);}
    const result={ok:true,checks,counts:harnesses.map(({counts,maxTick})=>({counts,maxTick})),errors,output};fs.writeFileSync(path.join(output,'result.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result,null,2));
  }catch(error){
    if(active&&!active.page.isClosed()){await active.page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(output,'failure-body.txt'),await active.page.locator('body').innerText().catch(()=>''));}
    console.error(error);console.error(JSON.stringify({output,errors,checks},null,2));process.exitCode=1;
  }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})();
