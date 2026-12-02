'use strict';
// Independent static server, synthetic API and browser profile. No real DB or model.
const {chromium}=require('playwright');
const http=require('node:http');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const output=path.join(root,'data','qa','review-capture-'+new Date().toISOString().replace(/[:.]/g,'-'));
fs.mkdirSync(output,{recursive:true});
const server=http.createServer((req,res)=>{
  const file=req.url==='/'?'index.html':req.url.slice(1).split('?')[0];
  if(!['index.html','app.js','advisor.js','creed.js','monitor.js','styles.css'].includes(file)){res.writeHead(404);return res.end();}
  res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');
  res.end(fs.readFileSync(path.join(root,'web',file)));
});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(check,label){for(let i=0;i<200;i++){if(await check())return;await delay(20);}throw Error('Timed out: '+label);}
const copy=value=>JSON.parse(JSON.stringify(value));
const stamp='2026-12-02T10:00:05+08:00';
const original={id:'review-original',date:'2026-12-01',authored_date:'2026-12-01',phase:'盘后',journal_text:'原始合成复盘，不能被修改覆盖。',holdings:[{symbol:'sh600010',name:'合成原持仓'}],candidates:[{symbol:'sh600011',name:'合成原候选'}],monitor_targets:[{symbol:'sh600011',name:'重复候选',source:'explicit_code'},{symbol:'sz000001',name:'合成补充证券',source:'explicit_code'},{symbol:'invalid-code',name:'不可确认对象'}],monitor_extraction:{status:'partial',unresolved:['合成未确认对象']}};
const report=(id,mode='review')=>({id,title:`合成建议 ${id}`,mode,as_of:stamp,created_at:stamp,summary:'只用于验证保存顺序与页面交互。',cards:[{judgment:'先核对已保存的原文与当时条件。',reason:'合成资料不代表投资结论。',condition:'条件不明时继续观察。',verdict:'wait',evidence_ids:[]}],evidence:[],market:{as_of:stamp,replay:false,items:[],missing:[]},limitations:[]});
const creed=id=>({id,mode:'creed',title:'合成祖训',as_of:stamp,created_at:stamp,precepts:Array.from({length:15},(_,index)=>({text:index===0?'原文与判断分开保存。':`合成长期提醒 ${index+1}`,priority:index===0?'today':'standing',basis:'general',reason:'验证生成入口隔离。',condition:'仅供合成验收。',exception:'无',evidence_ids:[]})),evidence:[],market:{as_of:stamp,replay:false,items:[],missing:[]},input_summary:{review_selection:'pasted'},limitations:[]});
const monitor=()=>({session_id:null,running:false,status:'stopped',config_revision:1,config:{symbols:['sh600099'],ideas:[],review_id:original.id,auto_advice:true},watchlist:[{symbol:'sh600099',name:'原盯盘合成股'}],quotes:[],events:[],new_event_ids:[],advisor_job:null,latest_report:null,last_checked_at:null,next_poll_ms:3000,warning:'',pending_reassessment:false});
const checks=[],errors=[],harnesses=[];
async function harness(browser,base){
  const page=await browser.newPage({viewport:{width:1440,height:1050},timezoneId:'Asia/Shanghai'});
  const h={page,reviews:[copy(original)],reports:[report('saved-history')],snapshot:monitor(),requests:[],counts:{capture:0,created:0,jobs:0,start:0,stop:0,tick:0},captureBehavior:null,reviewBehavior:null,jobFailure:false};harnesses.push(h);
  h.capture=body=>{
    const existing=h.reviews.find(item=>item.journal_text===body.journal_text);
    if(existing)return {review:copy(existing),reused:true};
    const review={id:`captured-${++h.counts.created}`,date:'2026-12-02',authored_date:'2026-12-02',phase:'盘后',journal_text:body.journal_text,holdings:[],candidates:[],monitor_targets:[{symbol:'sh600000',name:'合成文本证券甲',source:'explicit_code'},{symbol:'sz000001',name:'合成文本证券乙',source:'exact_name'},{symbol:'sh600000',name:'合成文本证券甲',source:'explicit_code'},{symbol:'invalid-code',name:'未核对代码'}],monitor_extraction:{status:'partial',unresolved:['合成待确认公司']}};
    h.reviews.unshift(review);return {review:copy(review),reused:false};
  };
  page.setDefaultTimeout(7000);page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/**',async route=>{
    try{
      const request=route.request(),url=new URL(request.url()),name=url.pathname,method=request.method();const body=method==='GET'?null:request.postDataJSON();h.requests.push({name,method,body});
      const send=(value,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(value)});
      if(method!=='GET')assert.equal(request.headers()['x-stockreview-token'],'synthetic-capture-token');
      if(name==='/api/bootstrap')return send({token:'synthetic-capture-token',app:{version:'SYNTHETIC'},profile:{},reviews:h.reviews,rules:[],stats:{}});
      if(name==='/api/reviews/capture'){
        h.counts.capture++;if(h.captureBehavior){const behavior=h.captureBehavior;h.captureBehavior=null;return await behavior(send,body);}return send(h.capture(body));
      }
      if(name==='/api/reviews'&&method==='GET')return send({items:h.reviews});
      if(name.startsWith('/api/reviews/')&&method==='GET'){const item=h.reviews.find(review=>review.id===decodeURIComponent(name.slice('/api/reviews/'.length)));assert.ok(item,'unknown review');if(h.reviewBehavior){const behavior=h.reviewBehavior;h.reviewBehavior=null;return await behavior(send,copy(item));}return send(item);}
      if(name==='/api/advisor/status')return send({available:true,consent:true,engine:'codex'});
      if(name==='/api/advisor/reports')return send({items:h.reports});
      if(name.startsWith('/api/advisor/reports/')){const item=h.reports.find(saved=>saved.id===decodeURIComponent(name.slice('/api/advisor/reports/'.length)));assert.ok(item,'unknown report');return send(item);}
      if(name==='/api/creed/latest')return send({report:null,today:'2026-12-02',generated_today:false});
      if(name==='/api/advisor/jobs'&&method==='POST'){
        h.counts.jobs++;const id=`synthetic-job-${h.counts.jobs}`;
        if(body.mode==='review'){const saved=h.reviews.find(item=>item.id===body.review_id);assert.ok(saved,'model request needs captured review');assert.equal(saved.journal_text,body.journal_text);}
        if(h.jobFailure){h.jobFailure=false;return send({id,status:'failed',stage:'failed',error:'合成模型生成失败，原复盘应仍在本机。'});}
        const result=body.mode==='creed'?creed(id):report(id,body.mode);if(body.mode!=='creed')h.reports.unshift(result);return send({id,status:'completed',result});
      }
      if(name==='/api/monitor'&&method==='GET')return send(h.snapshot);
      if(name==='/api/monitor/start'){h.counts.start++;h.snapshot={...h.snapshot,session_id:`capture-session-${h.counts.start}`,running:true,status:'running',config:{...h.snapshot.config,...body}};return send(h.snapshot);}
      if(name==='/api/monitor/stop'){h.counts.stop++;h.snapshot={...h.snapshot,running:false,status:'stopped'};return send(h.snapshot);}
      if(name==='/api/monitor/tick'){h.counts.tick++;return send(h.snapshot);}
      throw Error(`Unexpected API ${method} ${name}`);
    }catch(error){errors.push(error.message);return route.abort();}
  });
  await page.addInitScript(()=>{
    class SyntheticAudioContext{constructor(){this.state='suspended';this.currentTime=0;this.destination={};}async resume(){this.state='running';}createOscillator(){return {frequency:{value:0},connect(){},disconnect(){},start(){},stop(){}};}createGain(){return {gain:{setValueAtTime(){},linearRampToValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){},disconnect(){}};}}
    window.AudioContext=SyntheticAudioContext;
  });
  await page.clock.install({time:new Date('2026-12-02T02:00:05Z')});await page.clock.pauseAt(new Date('2026-12-02T02:00:05Z'));await page.clock.setFixedTime(new Date('2026-12-02T02:00:05Z'));
  await page.goto(base+'/#advice');await page.getByLabel('粘贴你的复盘',{exact:true}).waitFor();await until(()=>page.getByRole('button',{name:'生成简短建议',exact:true}).isEnabled(),'advisor ready');
  h.advance=async ms=>{await page.clock.runFor(ms);await delay(40);};
  h.nav=async name=>{await page.getByRole('link',{name:new RegExp(name)}).click();await page.getByRole('heading',{name,exact:true}).waitFor();};
  h.generated=async()=>{await until(async()=>{const titles=await page.locator('.advisor-report-heading h2').allTextContents();return titles.length===1&&titles[0]===`合成建议 synthetic-job-${h.counts.jobs}`;},'current generated report');};
  return h;
}
(async()=>{
  let browser,active;
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const base=`http://127.0.0.1:${server.address().port}`;browser=await chromium.launch({headless:true,channel:process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome'});
    const h=active=await harness(browser,base);const {page}=h;const pasted='合成完整复盘：关注 600000 与合成待确认公司，计划还需核验。';
    await page.getByLabel('粘贴你的复盘',{exact:true}).fill(pasted);await page.locator('[data-report-id="saved-history"]').click();await page.getByRole('tab',{name:'买入前问一下',exact:true}).click();await page.getByRole('tab',{name:'卖出 / 持有',exact:true}).click();await page.getByRole('tab',{name:'复盘建议',exact:true}).click();await h.advance(15000);assert.equal(h.counts.capture,0);assert.equal(h.counts.jobs,0);assert.equal(h.reviews.length,1);
    checks.push('opening, pasting, switching modes and reading saved advice never capture a review');
    for(const mode of ['buy','trade']){
      await page.getByRole('tab',{name:mode==='buy'?'买入前问一下':'卖出 / 持有',exact:true}).click();await page.getByLabel(mode==='buy'?'现在想买什么，犹豫在哪里？':'现在考虑减仓、退出，还是继续持有？',{exact:true}).fill('合成问题：当前条件尚未确认。');await page.getByRole('button',{name:mode==='buy'?'看看这笔买入':'看看卖出与持有',exact:true}).click();await h.generated();assert.equal(h.requests.findLast(item=>item.name==='/api/advisor/jobs').body.mode,mode);assert.equal(h.counts.capture,0);
    }
    await page.getByRole('button',{name:'更新今日祖训',exact:true}).click();await page.getByText('原文与判断分开保存。',{exact:true}).waitFor();assert.equal(h.counts.capture,0);assert.equal(h.reviews.length,1);assert.equal(h.requests.findLast(item=>item.name==='/api/advisor/jobs').body.mode,'creed');
    checks.push('buy, trade and creed generation can use pasted context without creating a review');
    await page.getByRole('tab',{name:'复盘建议',exact:true}).click();await page.getByLabel('回看时间（北京时间，可选）',{exact:true}).fill('2026-12-01T14:00');let releaseCapture;
    h.captureBehavior=(send,body)=>new Promise(resolve=>{releaseCapture=async()=>{await send(h.capture(body));resolve();};});const jobsBefore=h.counts.jobs;await page.getByRole('button',{name:'生成简短建议',exact:true}).click();await until(()=>Boolean(releaseCapture),'capture before model');assert.equal(h.counts.jobs,jobsBefore);assert.equal(await page.getByRole('button',{name:'生成简短建议',exact:true}).isDisabled(),true);await page.evaluate(()=>document.querySelector('#advisor-generate').click());assert.equal(h.counts.capture,1);await releaseCapture();await until(()=>h.counts.jobs===jobsBefore+1,'model after capture');await h.generated();
    const saved=h.reviews[0];const captureRequest=h.requests.findLast(item=>item.name==='/api/reviews/capture');const modelRequest=h.requests.findLast(item=>item.name==='/api/advisor/jobs');assert.equal(captureRequest.body.as_of,'2026-12-01T14:00:00+08:00');assert.equal(captureRequest.body.journal_text,pasted);assert.equal(modelRequest.body.review_id,saved.id);assert.equal(await page.getByLabel('载入已有复盘',{exact:true}).inputValue(),saved.id);assert.deepEqual(saved.holdings,[]);assert.deepEqual(saved.candidates,[]);await page.getByText('复盘已保存到本机',{exact:true}).waitFor();await page.getByRole('button',{name:'去自动盯盘',exact:true}).waitFor();
    checks.push('review generation awaits one capture, passes saved ID and replay time, and exposes the saved source without inventing holdings');
    await page.getByRole('button',{name:'去自动盯盘',exact:true}).click();await page.getByRole('heading',{name:'自动盯盘',exact:true}).waitFor();await until(()=>page.getByLabel('关联复盘（可选）',{exact:true}).inputValue().then(id=>id===saved.id),'captured review selected in monitor');await page.getByLabel('关注 合成文本证券甲',{exact:true}).waitFor();assert.equal(await page.locator('[data-watch-symbol="sh600000"]').count(),1);assert.equal(await page.getByLabel('关注 合成文本证券甲',{exact:true}).isChecked(),true);assert.equal(await page.getByLabel('关注 合成文本证券乙',{exact:true}).isChecked(),true);assert.equal(await page.locator('[data-watch-symbol="invalid-code"]').count(),0);await page.getByText(/合成待确认公司/).waitFor();assert.equal(h.counts.start,0);assert.equal(h.counts.stop,0);
    checks.push('saved review jump preselects and loads deduplicated valid monitor targets, shows unresolved names, and does not start');
    await page.getByLabel('关联复盘（可选）',{exact:true}).selectOption(original.id);await page.getByLabel('关注 合成原持仓',{exact:true}).waitFor();await page.getByLabel('关注 合成原候选',{exact:true}).waitFor();assert.equal(await page.locator('[data-watch-symbol="sh600011"]').count(),1);await page.getByText(/合成未确认对象/).waitFor();assert.equal(h.counts.start,0);
    checks.push('selecting an existing review merges holdings, candidates and targets once, without starting');
    await h.nav('复盘建议');await page.getByLabel('载入已有复盘',{exact:true}).selectOption(original.id);await until(()=>page.getByLabel('粘贴你的复盘',{exact:true}).inputValue().then(value=>value===original.journal_text),'original loaded');await page.getByLabel('回看时间（北京时间，可选）',{exact:true}).fill('');await page.getByLabel('粘贴你的复盘',{exact:true}).fill('改写后的合成复盘，保存为独立记录。');const originalBefore=copy(h.reviews.find(item=>item.id===original.id));await page.getByRole('button',{name:'生成简短建议',exact:true}).click();await until(()=>h.counts.created===2,'edited original captured separately');await h.generated();assert.deepEqual(h.reviews.find(item=>item.id===original.id),originalBefore);assert.notEqual(h.requests.findLast(item=>item.name==='/api/advisor/jobs').body.review_id,original.id);assert.equal(h.requests.findLast(item=>item.name==='/api/reviews/capture').body.review_id,original.id);
    checks.push('editing a linked old review captures another record and never PUTs or mutates the original');
    const failText='合成保存失败时必须保留的复盘正文。';await page.getByLabel('粘贴你的复盘',{exact:true}).fill(failText);h.captureBehavior=async send=>send({error:'合成本机复盘保存失败'},500);const beforeFailedJobs=h.counts.jobs,beforeFailedCreated=h.counts.created;await page.getByRole('button',{name:'生成简短建议',exact:true}).click();await page.getByText(/合成本机复盘保存失败/).waitFor();assert.equal(h.counts.jobs,beforeFailedJobs);assert.equal(h.counts.created,beforeFailedCreated);assert.equal(await page.getByLabel('粘贴你的复盘',{exact:true}).inputValue(),failText);
    checks.push('capture failure preserves the draft and prevents any model job');
    h.jobFailure=true;await page.getByRole('button',{name:'重试本次请求',exact:true}).click();await page.getByText('合成模型生成失败，原复盘应仍在本机。',{exact:true}).waitFor();const capturedAfterModelFailure=h.reviews.find(item=>item.journal_text===failText);assert.ok(capturedAfterModelFailure);await page.getByText('复盘已保存到本机',{exact:true}).waitFor();const recordsBeforeRetry=h.reviews.length;await page.getByRole('button',{name:'重试本次请求',exact:true}).click();await h.generated();assert.equal(h.reviews.length,recordsBeforeRetry);assert.equal(h.requests.findLast(item=>item.name==='/api/advisor/jobs').body.review_id,capturedAfterModelFailure.id);assert.equal(await page.getByLabel('载入已有复盘',{exact:true}).inputValue(),capturedAfterModelFailure.id);
    checks.push('model failure keeps the captured source; explicit retry captures idempotently and reuses its review ID');
    await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:path.join(output,'review-capture-desktop.png'),fullPage:true});await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await page.getByRole('button',{name:'去自动盯盘',exact:true}).waitFor();await page.screenshot({path:path.join(output,'review-capture-mobile.png'),fullPage:true});await page.close();
    checks.push('saved-source message and monitor entry fit desktop and 390px layouts');
    const switching=active=await harness(browser,base);switching.snapshot.config.review_id='';await switching.nav('自动盯盘');let releaseOldReview;switching.reviewBehavior=(send,review)=>new Promise(resolve=>{assert.equal(review.id,original.id);releaseOldReview=async()=>{await send(review);resolve();};});await switching.page.getByLabel('关联复盘（可选）',{exact:true}).selectOption(original.id);await until(()=>Boolean(releaseOldReview),'old review load held');await switching.nav('复盘建议');await switching.page.getByLabel('粘贴你的复盘',{exact:true}).fill('慢复盘载入途中保存的新复盘 B，只加载 B 的证券。');await switching.page.getByRole('button',{name:'生成简短建议',exact:true}).click();await until(()=>switching.counts.jobs===1,'new review B captured while A is pending');await switching.generated();const nextReview=switching.reviews[0];await switching.page.getByRole('button',{name:'去自动盯盘',exact:true}).click();await switching.page.getByRole('heading',{name:'自动盯盘',exact:true}).waitFor();assert.equal(switching.counts.start,0);await releaseOldReview();await until(()=>switching.page.getByLabel('关联复盘（可选）',{exact:true}).inputValue().then(id=>id===nextReview.id),'deferred jump selects new review B');await switching.page.getByLabel('关注 合成文本证券甲',{exact:true}).waitFor();assert.equal(await switching.page.getByLabel('关注 合成文本证券乙',{exact:true}).isChecked(),true);assert.equal(await switching.page.getByLabel('关注 原盯盘合成股',{exact:true}).isChecked(),true);assert.equal(await switching.page.locator('[data-watch-symbol="sh600010"]').count(),0);assert.equal(await switching.page.locator('[data-watch-symbol="sh600011"]').count(),0);assert.equal(switching.counts.start,0);assert.equal(switching.counts.stop,0);await switching.page.close();
    checks.push('slow old review load cannot consume a saved-review jump or add obsolete stocks; new review and original manual selection win without starting');
    const running=active=await harness(browser,base);await running.nav('自动盯盘');await running.page.getByRole('button',{name:'开始盯盘',exact:true}).click();await running.page.locator('#monitor-runtime').getByText('正在检查报价',{exact:true}).waitFor();const session=running.snapshot.session_id,scope=copy(running.snapshot.config);await running.nav('复盘建议');await running.page.getByLabel('粘贴你的复盘',{exact:true}).fill('运行中另存的合成复盘，跳转不应改变当前盯盘。');await running.page.getByRole('button',{name:'生成简短建议',exact:true}).click();await until(()=>running.counts.jobs===1,'running context review job');await running.generated();await running.page.getByRole('button',{name:'去自动盯盘',exact:true}).click();await running.page.getByRole('heading',{name:'自动盯盘',exact:true}).waitFor();assert.equal(running.counts.start,1);assert.equal(running.counts.stop,0);assert.equal(running.snapshot.session_id,session);assert.deepEqual(running.snapshot.config,scope);assert.equal(await running.page.getByLabel('关联复盘（可选）',{exact:true}).inputValue(),original.id);assert.equal(await running.page.getByLabel('关注 原盯盘合成股',{exact:true}).isChecked(),true);const beforeTick=running.counts.tick;await running.advance(3001);await until(()=>running.counts.tick>beforeTick,'running session continues after jump');await running.page.getByRole('button',{name:'停止盯盘',exact:true}).click();await until(()=>running.counts.stop===1,'cleanup running harness');await running.page.close();
    checks.push('jumping from newly captured advice while monitoring preserves the active session, review and scope without stop/restart');
    assert.deepEqual(errors,[]);for(const item of harnesses){assert.equal(item.requests.some(request=>request.method!=='GET'&&request.name.startsWith('/api/reviews/')&&request.name!=='/api/reviews/capture'),false);assert.equal(item.requests.some(request=>request.name==='/api/advisor/consent'),false);}
    const result={ok:true,checks,counts:harnesses.map(item=>item.counts),errors,output};fs.writeFileSync(path.join(output,'result.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result,null,2));
  }catch(error){if(active&&!active.page.isClosed()){await active.page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(output,'failure-body.txt'),await active.page.locator('body').innerText().catch(()=>''));}console.error(error);console.error(JSON.stringify({output,errors,checks},null,2));process.exitCode=1;}
  finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})();
