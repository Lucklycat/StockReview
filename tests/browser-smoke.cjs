'use strict';
const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const runId=new Date().toISOString().replace(/[:.]/g,'-');
const output=path.join(root,'data','qa','browser-'+runId);
fs.mkdirSync(output,{recursive:true});
const python=process.env.STOCKREVIEW_PYTHON||path.join(root,'.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python');
const server=spawn(fs.existsSync(python)?python:'python',['-u','tests/serve_test_app.py'],{cwd:root,env:{...process.env,PYTHONIOENCODING:'utf-8',STOCKREVIEW_DATA_DIR:path.join(output,'database')},windowsHide:true,stdio:['pipe','pipe','pipe']});
let log='';server.stdout.on('data',d=>log+=d);server.stderr.on('data',d=>log+=d);
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function ready(){for(let i=0;i<100;i++){const match=log.match(/READY (http:\/\/127\.0\.0\.1:\d+)/);if(match)return match[1];if(server.exitCode!==null)throw Error(log);await sleep(100);}throw Error('Test server did not start: '+log);}

(async()=>{
 let browser;let page;const checks=[];const errors=[];const advisorWrites=[];
 try{
  const base=await ready();
  const channel=process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome';
  browser=await chromium.launch({headless:true,...(channel==='chromium'?{}:{channel})});
  page=await browser.newPage({viewport:{width:1440,height:1000},timezoneId:'Asia/Shanghai'});
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});
  page.on('dialog',dialog=>dialog.accept());
  page.setDefaultTimeout(12000);
  await page.route('**/api/advisor/**',async route=>{if(route.request().method()!=='GET'){advisorWrites.push(route.request().method()+' '+new URL(route.request().url()).pathname);return route.abort('blockedbyclient');}return route.continue();});
  async function nav(name){await page.getByRole('link',{name:new RegExp(name)}).click();await page.getByRole('heading',{name,exact:true}).waitFor();}
  async function clickSave(name,urlPart){const response=page.waitForResponse(r=>r.url().includes(urlPart)&&['POST','PUT'].includes(r.request().method()));await page.getByRole('button',{name,exact:true}).click();const r=await response;const body=await r.json();assert.ok(r.ok(),JSON.stringify(body));return body;}
  await page.goto(base,{waitUntil:'networkidle'});
  await page.getByRole('heading',{name:'复盘建议',exact:true}).waitFor();
  await page.getByRole('tab',{name:'复盘建议',exact:true}).waitFor();
  await page.getByLabel('粘贴你的复盘',{exact:true}).fill('仅用于页面切换验收的合成文本，不调用模型。');
  await page.getByRole('tab',{name:'买入前问一下',exact:true}).click();
  await page.getByLabel('现在想买什么，犹豫在哪里？',{exact:true}).fill('仅验证表单保留，不提交买入问题。');
  await page.getByRole('tab',{name:'卖出 / 持有',exact:true}).click();
  await page.getByLabel('现在考虑减仓、退出，还是继续持有？',{exact:true}).waitFor();
  await page.getByRole('tab',{name:'复盘建议',exact:true}).click();
  assert.equal(await page.getByLabel('粘贴你的复盘',{exact:true}).inputValue(),'仅用于页面切换验收的合成文本，不调用模型。');
  checks.push('advisor is default; modes preserve draft without model request');
  await nav('研究与设置');
  await page.getByLabel(/^最大持仓数量/).fill('4');await page.getByLabel(/^最大总仓位/).fill('60');await page.getByLabel(/^最大单日亏损/).fill('2');
  await clickSave('保存风险边界','/api/settings/profile');checks.push('risk settings persisted');
  await page.getByLabel(/^代码，名称，板块/).fill('sh600000,浦发银行,银行');
  await clickSave('保存自选','/api/watchlist');
  await nav('详细计划');
  await page.getByLabel('市场阶段',{exact:true}).selectOption('震荡');
  await page.getByLabel(/^今日账户涨跌幅/).fill('0');
  await page.getByLabel('当日复盘',{exact:true}).fill('今天操作：测试记录，不生成新开仓。\n明日计划\n新开：\n浦发银行：观察低吸，等待条件确认。');
  await page.getByRole('button',{name:'从文字整理候选（待确认）',exact:true}).click();
  await page.getByRole('heading',{name:'确认文本整理结果',exact:true}).waitFor();
  await page.getByRole('button',{name:'将勾选项追加到草稿',exact:true}).click();
  await page.getByLabel('代码',{exact:true}).fill('sh600000');
  await page.getByLabel('名称',{exact:true}).fill('浦发银行');
  await page.getByLabel('所属板块',{exact:true}).fill('银行');
  await page.getByLabel('参与逻辑',{exact:true}).fill('软件验收合成计划，测试已有条件能被保存。');
  await page.getByLabel('策略 / 形态',{exact:true}).fill('低吸');
  await page.getByLabel('入场触发条件',{exact:true}).fill('人工观察条件A');
  await page.getByLabel('失效 / 放弃条件',{exact:true}).fill('人工观察条件B');
  await page.getByLabel('退出计划',{exact:true}).fill('第二天重新评估，条件B发生则按计划退出');
  await page.getByLabel('持有周期',{exact:true}).fill('2个交易日');
  await page.getByLabel(/^计划新增仓位/).fill('10');
  await page.getByLabel('原始计划',{exact:true}).fill('仅在A发生且B未发生时评估；本条仅测试。');
  await clickSave('保存复盘','/api/reviews');
  const aresponse=page.waitForResponse(r=>r.url().endsWith('/analyze'));await page.getByRole('button',{name:'保存并核对',exact:true}).click();
  const analysis=await (await aresponse).json();assert.equal(analysis.assessments.length,1);assert.equal(analysis.assessments[0].status,'insufficient');
  checks.push('text extraction + review + unknown condition analysis');
  await page.getByLabel('市场补充说明',{exact:true}).fill('保存后再次修改，检验闭包与版本更新。');
  await clickSave('保存复盘','/api/reviews');checks.push('continuous edit after analyze');
  const reviews=await (await page.request.get(base+'/api/reviews')).json();assert.equal(reviews.items.length,1);const rid=reviews.items[0].id;
  await page.screenshot({path:path.join(output,'desk.png'),fullPage:true});
  await nav('盘中核验');
  await page.getByLabel('选择复盘',{exact:true}).selectOption(rid);
  await page.getByLabel(/入场条件/).selectOption('true');
  await page.getByLabel(/失效条件/).selectOption('false');
  await page.getByLabel(/观察依据|观察备注/).fill('合成观察：A已发生，B未发生。');
  await page.getByLabel(/新增信息/).fill('与原计划相比，测试条件已更新。');
  await clickSave('保存核验记录','/checkpoint');checks.push('intraday checkpoint saved');
  await page.screenshot({path:path.join(output,'intraday.png'),fullPage:true});
  await nav('详细计划');
  await page.getByLabel('入场触发条件',{exact:true}).fill('人工观察条件A已修改，必须重新确认');
  await clickSave('保存复盘','/api/reviews');
  await nav('盘中核验');
  assert.equal(await page.getByLabel('入场条件',{exact:true}).inputValue(),'');
  assert.equal(await page.getByLabel('失效条件',{exact:true}).inputValue(),'');
  checks.push('changed plan clears observations and stale checkpoint draft');
  await nav('复盘与统计');await page.getByLabel('选择复盘',{exact:true}).selectOption(rid);
  await page.getByLabel('执行情况',{exact:true}).selectOption('未交易');
  await page.getByLabel('结果与复盘备注',{exact:true}).fill('合成测试：没有真实下单，盈亏留空。');
  await clickSave('保存执行与结果','/outcome');
  const metrics=await (await page.request.get(base+'/api/analytics')).json();assert.equal(metrics.counts.no_trade,1);assert.equal(metrics.realized_pnl.samples,0);checks.push('outcome preserves unknown pnl');
  await nav('经验与原文');
  await page.getByRole('button',{name:/原文资料|文章原文|原文库|原文检索/}).first().click().catch(()=>{});
  await page.getByText('浏览器验收合成资料',{exact:false}).first().click();
  await page.getByRole('heading',{name:/浏览器验收合成资料/}).waitFor();
  await page.getByRole('button',{name:'以此原文建立候选规则',exact:true}).click();
  await page.getByLabel('规则标题',{exact:true}).fill('浏览器验收规则');
  await clickSave('保存规则','/api/rules');checks.push('article to candidate rule');
  await page.screenshot({path:path.join(output,'library.png'),fullPage:true});
  await nav('研究与设置');await page.getByRole('button',{name:'+ 新研究',exact:true}).click();
  await page.getByLabel('研究标题',{exact:true}).fill('合成季节研究');
  await clickSave('保存研究','/api/research/studies');checks.push('incomplete study draft saves');
  await page.getByLabel('板块',{exact:true}).fill('合成板块');await page.getByLabel('日历 / 事件窗口',{exact:true}).fill('每年固定5个交易日，仅用于验收');
  await page.getByLabel('待检验假设',{exact:true}).fill('合成假设');await page.getByLabel('比较基准',{exact:true}).fill('合成基准');await page.getByLabel('持有天数',{exact:true}).fill('5');
  await page.getByRole('button',{name:'+ 添加年度观察',exact:true}).click();
  await page.getByLabel('年份',{exact:true}).fill('2025');await page.getByLabel('实际窗口',{exact:true}).fill('2025-01-06至2025-01-10');
  await page.getByLabel(/^板块收益/).fill('3');await page.getByLabel(/^基准收益/).fill('1');await page.getByLabel(/^交易成本/).fill('0.2');await page.getByLabel('可交易性',{exact:true}).selectOption('true');
  const calc=page.waitForResponse(r=>r.url().includes('/api/research/studies/')&&r.url().endsWith('/analyze'));
  await page.getByRole('button',{name:'保存并计算证据',exact:true}).click();
  const summary=await (await calc).json();assert.equal(summary.mean_excess_pct,1.8);assert.equal(summary.independent_years,1);checks.push('seasonal benchmark and cost arithmetic');
  await page.screenshot({path:path.join(output,'research.png'),fullPage:true});
  const downloadPromise=page.waitForEvent('download');await page.getByRole('button',{name:'复盘记录',exact:true}).click();const download=await downloadPromise;await download.saveAs(path.join(output,'export.json'));assert.ok(JSON.parse(fs.readFileSync(path.join(output,'export.json'),'utf8')).items.length===1);checks.push('export actual records');
  await page.setViewportSize({width:390,height:844});
  for(const name of ['复盘建议','自动盯盘','详细计划','盘中核验','经验与原文','复盘与统计','研究与设置']){
    await nav(name);const widths=await page.evaluate(()=>({body:document.documentElement.scrollWidth,viewport:innerWidth}));assert.ok(widths.body<=widths.viewport+1,`${name} overflows: ${JSON.stringify(widths)}`);
  }
  await page.screenshot({path:path.join(output,'mobile.png'),fullPage:true});checks.push('seven pages mobile no horizontal overflow');
  assert.deepEqual(advisorWrites,[]);checks.push('advisor never starts model or changes consent during regression');
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:true,checks,errors},null,2));
  console.log(JSON.stringify({ok:true,checks,output},null,2));
 }catch(error){
  if(page){await page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(output,'failure-body.txt'),await page.locator('body').innerText().catch(()=>''));}
  fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:false,checks,errors,error:String(error)},null,2));console.error(error);console.log('Artifacts:',output);process.exitCode=1;
 }finally{
  if(browser)await browser.close();server.stdin.end();await Promise.race([new Promise(resolve=>server.on('exit',resolve)),sleep(3000)]);fs.writeFileSync(path.join(output,'server.log'),log);
 }
})();
