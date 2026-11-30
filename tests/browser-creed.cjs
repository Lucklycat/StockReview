'use strict';
// Independent static server and fully synthetic APIs. No user DB or model is used.
const {chromium}=require('playwright');
const http=require('node:http');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const output=path.join(root,'data','qa','creed-'+new Date().toISOString().replace(/[:.]/g,'-'));
fs.mkdirSync(output,{recursive:true});
const server=http.createServer((req,res)=>{const file=req.url==='/'?'index.html':req.url.slice(1).split('?')[0];if(!['index.html','app.js','advisor.js','creed.js','monitor.js','styles.css'].includes(file)){res.writeHead(404);return res.end();}res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(path.join(root,'web',file)));});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const review={id:'synthetic-review',date:'2026-11-30',authored_date:'2026-11-29',journal_text:'合成复盘原文，准备观察确认。',candidates:[]};
const sentences=['先看原计划是否失效，再谈临时加减仓。','价格变快时，先核实变化发生的时点。','不知道的条件先留空，不用情绪补上。','把观察信号和实际成交分开记录。','强弱比较要限定在同一组和同一时点。','原计划改变时，写清改变的原因。','判断正确不保证买点合适。','发生例外时，先核对规则适用范围。','看见失败案例后，再理解成功经验。','行情缺失时，保留信息缺口。','一段短时波动不能代表全天结构。','历史经验需要在当前条件下重新核验。','复盘时也记录错过机会的原因。','交易结果与执行质量分开评价。','更新依据后，再更新原有判断。'];
function report(id,{date='2026-11-29',replay=false,missing=false}={}){return {id,mode:'creed',title:'合成每日祖训',as_of:date+'T10:00:00+08:00',created_at:'2026-11-30T10:05:00+08:00',precepts:sentences.map((text,i)=>({text,priority:i<3?'today':'standing',basis:i===0?'review':i===1?'market':'general',reason:`合成相关原因 ${i+1}：本条只用于验证阅读交互。`,condition:`合成适用条件 ${i+1}：原计划和时点均可核验。`,exception:`合成例外 ${i+1}：条件变化后需要重新分析。`,evidence_ids:['evidence-1'],symbols:[]})),evidence:[{id:'evidence-1',article_id:'synthetic-article',content_hash:'synthetic-content-hash',title:'合成原文：观察与执行',quote:'观察信号应与实际成交分开记录。',date:'2020-01-01',source:'合成验收',role:'counter'}],market:{as_of:date+'T10:00:00+08:00',data_cutoff:date+'T09:59:00+08:00',replay,items:missing?[]:[{symbol:'sh000001',name:'合成指数',status:replay?'historical':'live',observed_at:date+'T09:59:00+08:00',price:3000}],missing:missing?['合成行情缺失']:[]},input_summary:{review_id:review.id,review_date:review.date,review_authored_date:review.authored_date,review_selection:'latest_available'},limitations:['本清单为合成验收资料，不是交易建议。']};}
let latest=report('creed-old'),consent=true,posts=0,latestReads=0,pollReads=0;
const requests=[],errors=[],checks=[];
async function mock(route){
  const request=route.request(),url=new URL(request.url()),name=url.pathname,method=request.method();const body=method==='GET'?null:request.postDataJSON();requests.push({name,method,body,query:url.search});
  const respond=(data,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(data)});
  if(method!=='GET')assert.equal(request.headers()['x-stockreview-token'],'synthetic-token');
  if(name==='/api/bootstrap')return respond({token:'synthetic-token',app:{version:'TEST'},profile:{},reviews:[review],rules:[],stats:{}});
  if(name==='/api/reviews')return respond({items:[review]});
  if(name==='/api/reviews/synthetic-review')return respond(review);
  if(name==='/api/advisor/status')return respond({available:true,consent,engine:'codex'});
  if(name==='/api/advisor/reports')return respond({items:[]});
  if(name==='/api/creed/latest'){latestReads++;return respond({report:latest,today:'2026-11-30',generated_today:Boolean(latest&&latest.as_of.startsWith('2026-11-30')&&!latest.market.replay)});}
  if(name==='/api/articles/synthetic-article')return respond({id:'synthetic-article',title:'合成原文：观察与执行',content_hash:'synthetic-content-hash',source:'合成验收',body:'观察信号应与实际成交分开记录。',images:[]});
  if(name==='/api/advisor/jobs'&&method==='POST'){
    posts++;assert.equal(body.mode,'creed');
    if(posts<=2)return respond({id:'creed-job-'+posts,status:'pending',stage:'等待整理合成资料'});
    latest=report('creed-today',{date:'2026-11-30',missing:true});latest.input_summary.review_selection='edited_selected';latest.market.items=[{symbol:'sh000001',name:'合成缺时点指数',price:3000,status:'live',observed_at:null}];return respond({id:'creed-job-'+posts,status:'completed',result:latest});
  }
  if(name==='/api/advisor/jobs/creed-job-1'){
    pollReads++;if(pollReads===1)return respond({error:'合成进度读取暂时失败'},503);
    latest=report('creed-replay',{replay:true});return respond({id:'creed-job-1',status:'completed',result:latest});
  }
  if(name==='/api/advisor/jobs/creed-job-2'){pollReads++;return respond({id:'creed-job-2',status:'failed',stage:'合成更新失败',error:'合成模型没有通过引用核验'});}
  throw Error(`Unexpected API ${method} ${name}`);
}
async function prepare(page){
  page.setDefaultTimeout(7000);page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/**',route=>mock(route).catch(error=>{errors.push(error.message);return route.abort();}));
  await page.clock.install({time:new Date('2026-11-30T02:10:00Z')});await page.clock.pauseAt(new Date('2026-11-30T02:10:00Z'));
}
(async()=>{
  let browser,page;
  try{
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const base=`http://127.0.0.1:${server.address().port}`;
    browser=await chromium.launch({headless:true,channel:process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome'});page=await browser.newPage({viewport:{width:1440,height:1050},timezoneId:'Asia/Shanghai'});await prepare(page);
    const panel=()=>page.getByRole('region',{name:'每日祖训阅读清单'});
    const read=i=>page.getByLabel(`已读第 ${i} 条祖训`,{exact:true});
    const advance=async ms=>{await page.clock.runFor(ms);await delay(50);};
    await page.goto(base);await page.getByRole('heading',{name:'每日祖训',exact:true}).waitFor();await page.getByText('上次清单 · 需更新',{exact:true}).waitFor();assert.equal(await panel().locator('.creed-item').count(),3);assert.equal(posts,0);assert.equal(latestReads,1);await advance(15000);assert.equal(posts,0);
    const positions=await page.evaluate(()=>({creed:document.querySelector('.creed-panel').getBoundingClientRect().top,composer:document.querySelector('.advisor-composer').getBoundingClientRect().top}));assert.ok(positions.creed<positions.composer);
    checks.push('saved list precedes input; old date labelled; default shows at most five priorities; no automatic generation');
    await read(1).check();await page.getByText('已读 1 / 15',{exact:true}).waitFor();await page.getByRole('button',{name:'展开全部 15 条祖训',exact:true}).click();assert.equal(await panel().locator('.creed-item').count(),15);await read(15).check();await page.getByText('已读 2 / 15',{exact:true}).waitFor();
    await panel().locator('.creed-item').first().locator('summary').click();await page.getByText('合成适用条件 1：原计划和时点均可核验。',{exact:true}).waitFor();await page.getByText('合成例外 1：条件变化后需要重新分析。',{exact:true}).waitFor();await page.getByRole('button',{name:'查看祖训原文',exact:true}).click();await page.getByRole('heading',{name:'合成原文：观察与执行',exact:true}).waitFor();assert.equal(requests.findLast(value=>value.name==='/api/articles/synthetic-article').query,'?content_hash=synthetic-content-hash');await page.getByRole('button',{name:'关闭详情',exact:true}).click();
    await page.getByRole('tab',{name:'买入前问一下',exact:true}).click();await page.getByRole('tab',{name:'复盘建议',exact:true}).click();assert.equal(latestReads,1);assert.equal(await panel().locator('.creed-item').count(),15);assert.equal(await read(15).isChecked(),true);assert.equal(await panel().locator('.creed-item').first().locator('details').getAttribute('open'),'');
    checks.push('15 items expand; checks and details survive advisor redraw; source drawer passes content hash');
    await page.reload();await page.getByText('已读 2 / 15',{exact:true}).waitFor();assert.equal(await read(1).isChecked(),true);
    await page.clock.setSystemTime(new Date('2026-12-01T02:10:00Z'));await page.getByRole('tab',{name:'买入前问一下',exact:true}).click();await page.getByText('已读 0 / 15',{exact:true}).waitFor();assert.equal(await read(1).isChecked(),false);await page.clock.setSystemTime(new Date('2026-11-30T02:10:00Z'));await page.getByRole('tab',{name:'复盘建议',exact:true}).click();await page.getByText('已读 2 / 15',{exact:true}).waitFor();
    checks.push('reading progress persists across reload and is isolated by reading date');
    await page.getByLabel('载入已有复盘',{exact:true}).selectOption(review.id);await page.getByLabel('粘贴你的复盘',{exact:true}).fill('合成修改后的当日复盘，测试祖训上下文。');await page.getByLabel('回看时间（北京时间，可选）',{exact:true}).fill('2026-11-29T14:00');
    await page.getByRole('button',{name:'更新今日祖训',exact:true}).click();await page.getByText('等待整理合成资料',{exact:true}).waitFor();assert.equal(posts,1);const request=requests.findLast(value=>value.name==='/api/advisor/jobs').body;assert.equal(request.review_id,review.id);assert.equal(request.journal_text,'合成修改后的当日复盘，测试祖训上下文。');assert.equal(request.as_of,'2026-11-29T14:00:00+08:00');await page.getByText('已读 2 / 15',{exact:true}).waitFor();
    await advance(10001);await page.getByText(/祖训更新进度暂不可读取：合成进度读取暂时失败/).waitFor();assert.equal(posts,1);await page.getByRole('button',{name:'查看祖训更新进度',exact:true}).click();await page.getByText('已读 0 / 15',{exact:true}).waitFor();await page.getByText('这是历史回放清单，不能当作今日盘面提醒；需要时更新今日祖训。',{exact:true}).waitFor();assert.equal(posts,1);
    checks.push('update uses current journal/review/replay; polling retry never creates a duplicate job; replay and new report progress explicit');
    await read(1).check();await page.getByLabel('回看时间（北京时间，可选）',{exact:true}).fill('');await page.getByRole('button',{name:'更新今日祖训',exact:true}).click();await page.getByText('等待整理合成资料',{exact:true}).waitFor();await advance(10001);await page.getByText('本次更新失败，保留上次清单',{exact:true}).waitFor();await page.getByText('合成模型没有通过引用核验',{exact:true}).waitFor();assert.equal(await read(1).isChecked(),true);await page.getByText('已读 1 / 15',{exact:true}).waitFor();
    await page.getByRole('button',{name:'重试上次祖训更新',exact:true}).click();await page.getByText('今日清单',{exact:true}).waitFor();await page.getByText('已读 0 / 15',{exact:true}).waitFor();assert.equal(posts,3);assert.equal(requests.findLast(value=>value.name==='/api/advisor/jobs').body.as_of,undefined);await page.getByText('未取得判断日的可用行情；这些提醒不代表已核实今日盘面。',{exact:true}).waitFor();assert.equal(await read(1).isChecked(),false);
    await page.getByText('关联复盘的修改稿 · 原记录 2026-11-29 · 改写时间未核验',{exact:true}).waitFor();
    checks.push('failed model keeps previous report and checks; successful retry resets only new report; missing observation time and edited source are labelled');
    await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:path.join(output,'creed-desktop.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await page.screenshot({path:path.join(output,'creed-mobile.png'),fullPage:true});await page.getByRole('button',{name:'展开全部 15 条祖训',exact:true}).click();assert.equal(await panel().locator('.creed-item').count(),15);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await page.screenshot({path:path.join(output,'creed-mobile-expanded.png'),fullPage:true});
    checks.push('compact desktop, mobile, and all 15 expanded items have no horizontal overflow');
    const storage=await page.evaluate(()=>Object.keys(localStorage).filter(key=>key.startsWith('stockreview.creed.read.')));assert.ok(storage.includes('stockreview.creed.read.creed-old'));assert.ok(storage.includes('stockreview.creed.read.creed-replay'));assert.equal(requests.filter(value=>value.name==='/api/advisor/consent').length,0);
    const overnight=await browser.newPage({viewport:{width:390,height:844},timezoneId:'Asia/Shanghai'});await prepare(overnight);await overnight.goto(base);await overnight.getByLabel('已读第 1 条祖训',{exact:true}).check();await overnight.clock.setSystemTime(new Date('2026-12-01T02:10:00Z'));await overnight.getByLabel('已读第 2 条祖训',{exact:true}).check();assert.equal(await overnight.getByLabel('已读第 1 条祖训',{exact:true}).isChecked(),false);await overnight.getByText('已读 1 / 15',{exact:true}).waitFor();await overnight.close();checks.push('checking after midnight clears previous-day checkboxes without requiring page reload');
    latest=null;consent=false;const emptyPage=await browser.newPage({viewport:{width:390,height:844},timezoneId:'Asia/Shanghai'});await prepare(emptyPage);await emptyPage.goto(base);await emptyPage.getByText('还没有保存的每日祖训。',{exact:true}).waitFor();assert.equal(await emptyPage.getByRole('button',{name:'更新今日祖训',exact:true}).isDisabled(),true);await emptyPage.getByText(/更新需要发送本次输入与精选历史摘录/).waitFor();await emptyPage.getByLabel('允许发送本次输入与精选上下文',{exact:true}).check();assert.equal(await emptyPage.getByRole('button',{name:'更新今日祖训',exact:true}).isEnabled(),true);assert.equal(posts,3);await emptyPage.close();
    checks.push('existing consent reused without new prompt; empty/unauthorized state uses existing opt-in and never generates automatically');
    assert.deepEqual(errors,[]);fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:true,checks,posts,latestReads,pollReads,errors},null,2));console.log(JSON.stringify({ok:true,checks,posts,latestReads,pollReads,output},null,2));
  }catch(error){if(page){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(output,'failure-body.txt'),await page.locator('body').innerText().catch(()=>''));}fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:false,checks,posts,latestReads,pollReads,errors,error:String(error)},null,2));console.error(error);console.log('Artifacts:',output);process.exitCode=1;}
  finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
})();
