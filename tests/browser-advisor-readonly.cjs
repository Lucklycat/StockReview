'use strict';

// Read an already generated report through the real API. Never starts a model job.
// All screenshots and any private rendered text stay under ignored data/qa/.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');

const root=path.resolve(__dirname,'..');
const base=new URL(process.env.STOCKREVIEW_BASE_URL||'http://127.0.0.1:8775');
const reportId=process.argv[2]||process.env.STOCKREVIEW_REPORT_ID;
if(base.protocol!=='http:'||!['127.0.0.1','localhost'].includes(base.hostname)){
  throw new Error('This read-only acceptance test requires a local StockReview URL.');
}
if(!reportId){
  throw new Error('Pass an existing report ID as the first argument or STOCKREVIEW_REPORT_ID. The test will not generate one.');
}
const output=path.join(root,'data','qa','advisor-readonly-'+new Date().toISOString().replace(/[:.]/g,'-'));
fs.mkdirSync(output,{recursive:true});
const checks=[];
const errors=[];
const writes=[];

(async()=>{
  let browser;
  let page;
  try{
    const channel=process.env.STOCKREVIEW_BROWSER_CHANNEL||'chrome';
    browser=await chromium.launch({headless:true,...(channel==='chromium'?{}:{channel})});
    page=await browser.newPage({viewport:{width:1440,height:1000},timezoneId:'Asia/Shanghai'});
    page.setDefaultTimeout(15000);
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/api/**',async route=>{
      if(route.request().method()!=='GET'){
        writes.push(route.request().method()+' '+new URL(route.request().url()).pathname);
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    const reportResponse=await page.request.get(new URL('/api/advisor/reports/'+encodeURIComponent(reportId),base).href);
    assert.equal(reportResponse.ok(),true,'The supplied report must already exist in the real API.');
    const report=await reportResponse.json();
    assert.equal(report.id,reportId);
    assert.ok(Array.isArray(report.cards)&&report.cards.length>0&&report.cards.length<=5,'Expected 1–5 saved advice cards.');
    const listResponse=await page.request.get(new URL('/api/advisor/reports',base).href);
    assert.equal(listResponse.ok(),true);
    const list=await listResponse.json();
    const index=list.items.findIndex(item=>item.id===reportId);
    assert.ok(index>=0,'Requested report is not in the visible report list.');
    const statusResponse=await page.request.get(new URL('/api/advisor/status',base).href);
    assert.equal(statusResponse.ok(),true);
    const status=await statusResponse.json();
    checks.push('existing report and engine state read through real local GET APIs');

    await page.goto(base.href,{waitUntil:'networkidle'});
    await page.getByRole('heading',{name:'复盘建议',exact:true}).waitFor();
    assert.equal(new URL(page.url()).hash,'#advice');
    await page.getByLabel('回看时间（北京时间，可选）',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('回看时间（北京时间，可选）',{exact:true}).inputValue(),'');
    if(status.consent===true||status.consent?.enabled===true){
      assert.equal(await page.getByLabel('允许发送本次输入与精选上下文',{exact:true}).count(),0);
      checks.push('existing consent does not trigger another authorization prompt');
    }
    await page.screenshot({path:path.join(output,'advisor-home.png'),fullPage:true});

    if(index<8){
      await page.locator('.advisor-history-item').nth(index).click();
    }else{
      await page.getByLabel('打开更早的建议',{exact:true}).selectOption(reportId);
    }
    await page.locator('.advisor-report-heading h2').waitFor();
    assert.equal(await page.locator('.advisor-report-heading h2').innerText(),report.title);
    const cards=page.locator('.advisor-advice-card');
    assert.equal(await cards.count(),report.cards.length);
    for(let index=0;index<report.cards.length;index++){
      const saved=report.cards[index];
      const text=await cards.nth(index).innerText();
      assert.ok(text.includes(saved.judgment),'Saved judgment must be rendered without substitution.');
      assert.ok(text.includes(saved.reason),'Saved reason must be visible before expanding evidence.');
    }
    const timeText=await page.locator('.advisor-report-time').innerText();
    assert.ok(timeText.includes('判断截至')&&timeText.includes('当前时间'));
    assert.ok(timeText.includes('这份记录不是对当前价格的重新判断。'));
    checks.push('saved report opens with exact cards and explicit historical cutoff versus current time');

    const evidence=Array.isArray(report.evidence)?report.evidence:[];
    const evidenceCardIndex=report.cards.findIndex(card=>(card.evidence_ids||[]).some(id=>evidence.some(item=>item.id===id&&item.article_id)));
    if(evidenceCardIndex>=0){
      const advice=report.cards[evidenceCardIndex];
      const referenced=advice.evidence_ids.map(id=>evidence.find(item=>item.id===id)).filter(Boolean);
      const item=referenced.find(e=>e.article_id);
      const card=cards.nth(evidenceCardIndex);
      await card.locator('.advisor-card-details>summary').click();
      assert.ok((await card.innerText()).includes(advice.condition));
      const responsePromise=page.waitForResponse(response=>{
        const url=new URL(response.url());
        return url.pathname==='/api/articles/'+item.article_id;
      });
      await card.getByRole('button',{name:'阅读原文',exact:true}).first().click();
      const response=await responsePromise;
      assert.equal(response.ok(),true,'Referenced original article should be accessible.');
      if(item.content_hash)assert.equal(new URL(response.url()).searchParams.get('content_hash'),item.content_hash);
      const article=await response.json();
      await page.getByRole('heading',{name:article.title,exact:true}).waitFor();
      await page.getByRole('button',{name:'关闭详情',exact:true}).click();
      checks.push('saved conditions expand and original evidence opens with its content hash');
    }else{
      checks.push('report has no linked original; UI preserves this absence instead of inventing evidence');
    }

    await page.locator('.advisor-report-details').filter({has:page.locator('summary',{hasText:'行情快照与数据缺口'})}).locator('summary').first().click();
    assert.ok((await page.locator('.advisor-report').innerText()).includes('行情截止'));
    checks.push('market snapshot and missing-data section opens');
    await page.screenshot({path:path.join(output,'advisor-report.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});
    const widths=await page.evaluate(()=>({document:document.documentElement.scrollWidth,viewport:innerWidth}));
    assert.ok(widths.document<=widths.viewport+1,'Advice page must not overflow at 390px.');
    await page.locator('.advisor-report').evaluate(node=>node.scrollIntoView({block:'start'}));
    await page.screenshot({path:path.join(output,'advisor-report-mobile.png')});
    checks.push('saved real report is readable at 390px without horizontal overflow');

    await page.getByRole('link',{name:/详细计划/}).click();
    await page.getByRole('heading',{name:'详细计划',exact:true}).waitFor();
    assert.equal(new URL(page.url()).hash,'#desk');
    checks.push('legacy detailed planning remains available at #desk');
    assert.deepEqual(writes,[],'Read-only acceptance must not authorize, submit, or alter any data.');
    assert.deepEqual(errors,[]);
    fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:true,report_id:reportId,checks,errors,writes},null,2));
    console.log(JSON.stringify({ok:true,checks,output},null,2));
  }catch(error){
    if(page){
      await page.screenshot({path:path.join(output,'failure.png'),fullPage:true}).catch(()=>{});
      fs.writeFileSync(path.join(output,'failure-body.txt'),await page.locator('body').innerText().catch(()=>''));
    }
    fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:false,checks,errors,writes,error:String(error)},null,2));
    console.error(error);console.log('Private acceptance artifacts:',output);process.exitCode=1;
  }finally{
    if(browser)await browser.close();
  }
})();
