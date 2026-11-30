'use strict';

// Saved, conditional reading reminders. Checking an item is never trade approval.
(() => {
  const JOB_KEY='stockreview.creed.job';
  const READ_KEY='stockreview.creed.read.';
  const POLL_MS=10000;
  const arr=value=>Array.isArray(value)?value:[];
  const text=value=>value==null?'':typeof value==='string'?value:JSON.stringify(value);
  const day=value=>{const date=new Date(value||Date.now());return Number.isNaN(date.getTime())?'':new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(date);};
  const time=value=>{if(!value)return '未提供';const date=new Date(value);return Number.isNaN(date.getTime())?text(value):date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});};
  const readSession=()=>{try{return JSON.parse(sessionStorage.getItem(JOB_KEY))||null;}catch{return null;}};
  const state={report:null,today:'',generatedToday:false,loading:false,loadError:'',loaded:false,job:readSession(),jobError:'',starting:false,lastRequest:null,showAll:false,expanded:new Set(),read:new Set(),readingDate:'',storageError:'',revision:0};
  let ctx,host,loadingPromise,timer,readingJob=false;
  const activeJob=()=>state.starting||['pending','queued','running'].includes(state.job?.status);
  const usable=()=>Boolean(ctx?.canGenerate());
  const readingDay=()=>day();
  function persistJob(){try{sessionStorage.setItem(JOB_KEY,JSON.stringify(state.job));}catch{/* Job polling still works in this page. */}}
  function loadRead(){
    state.read=new Set();state.readingDate=readingDay();state.storageError='';
    if(!state.report?.id)return;
    try{const saved=JSON.parse(localStorage.getItem(READ_KEY+state.report.id));if(saved?.date===state.readingDate)state.read=new Set(arr(saved.indices).filter(value=>Number.isInteger(value)&&value>=0&&value<arr(state.report.precepts).length));}
    catch{state.storageError='浏览器未能读取阅读进度；本页仍可勾选。';}
  }
  function saveRead(){
    if(!state.report?.id)return;
    try{localStorage.setItem(READ_KEY+state.report.id,JSON.stringify({date:state.readingDate,indices:[...state.read]}));state.storageError='';}
    catch{state.storageError='阅读进度只暂存在本页，浏览器未能保存。';}
  }
  function applyReport(report,{generatedToday}={}){
    if(report&&(!report.id||!Array.isArray(report.precepts)||report.precepts.length<10||report.precepts.length>20))throw new Error('保存的清单结构或条数不完整，请重新更新。');
    const changed=state.report?.id!==report?.id;
    state.report=report;state.revision++;
    state.generatedToday=typeof generatedToday==='boolean'?generatedToday:Boolean(report?.as_of&&day(report.as_of)===day()&&!report.market?.replay);
    if(changed){state.showAll=false;state.expanded.clear();loadRead();}
  }
  function staleReport(){return Boolean(state.report&&(!state.report.as_of||day(state.report.as_of)!==day()||state.report.market?.replay===true||!state.generatedToday));}
  function sourceDescription(report){
    const input=report.input_summary||{};
    const date=input.review_authored_date||input.review_date;
    if(input.review_selection==='edited_selected')return `关联复盘的修改稿${date?` · 原记录 ${date}`:''} · 改写时间未核验`;
    const labels={selected:'关联原复盘',latest_available:'最近可用原复盘',pasted:'本次粘贴文字',none:'未关联原复盘'};
    return `${labels[input.review_selection]||(input.review_id?'关联原复盘':'本次输入')}${date?` · ${date}`:input.review_selection==='pasted'?'': ' · 原复盘日期未提供'}`;
  }
  function marketNote(report){
    const market=report.market||{};
    const targetDay=report.as_of?day(report.as_of):'';
    const items=arr(market.items);
    const hasObservation=items.some(item=>{const observed=item.observed_at||item.market_time;return Boolean(observed&&targetDay&&['live','historical','historical_as_of','replay','closed','as_of','available'].includes(item.status)&&day(observed)===targetDay&&item.price!=null);});
    if(!hasObservation)return market.replay?'回放时点的行情资料不足，重点仍需按当时信息核验。':'未取得判断日的可用行情；这些提醒不代表已核实今日盘面。';
    if(arr(market.missing).length)return '部分行情资料缺失；展开时点与来源查看限制。';
    return '';
  }
  function evidenceNode(item){
    const {el,button,tag}=ctx;
    return el('div',{class:'creed-evidence'},el('div',{class:'tag-row'},tag(item.role==='counter'?'反例材料':item.role==='support'?'支持材料':'原文材料'),el('span',{},[item.date,item.source].filter(Boolean).join(' · '))),el('strong',{},item.title||'历史原文'),item.quote?el('blockquote',{},text(item.quote)):null,item.article_id?button('查看祖训原文',()=>ctx.articleDrawer(item.article_id,item.content_hash),'ghost',true):el('p',{},'未提供可打开的原文编号。'));
  }
  function itemNode(item,index,report){
    const {el,tag,note}=ctx;
    const evidence=arr(report.evidence);
    const cited=arr(item.evidence_ids).map(id=>evidence.find(value=>String(value.id)===String(id))).filter(Boolean);
    const incomplete=!cited.length||cited.length!==arr(item.evidence_ids).length;
    const check=el('input',{type:'checkbox','aria-label':`已读第 ${index+1} 条祖训`,checked:state.read.has(index),onchange:event=>{
      const changedDay=state.readingDate!==readingDay();if(changedDay)loadRead();
      if(event.target.checked)state.read.add(index);else state.read.delete(index);
      saveRead();if(changedDay){refresh();return;}event.target.closest('.creed-item')?.classList.toggle('is-read',event.target.checked);updateProgress();
    }});
    const details=el('details',{class:'creed-item-details',open:state.expanded.has(index),ontoggle:event=>{if(event.target.open)state.expanded.add(index);else state.expanded.delete(index);}},
      el('summary',{},'原因、条件与原文'),el('div',{class:'creed-item-expanded'},
        tag({market:'与行情有关',review:'与复盘有关',general:'长期提醒'}[item.basis]||'条件性提醒'),
        el('dl',{},el('div',{},el('dt',{},item.priority==='today'?'为什么是本次重点':'长期用途'),el('dd',{},text(item.reason)||'尚未说明')),el('div',{},el('dt',{},'适用条件'),el('dd',{},text(item.condition)||'尚未说明')),el('div',{},el('dt',{},'反例或例外'),el('dd',{},text(item.exception)||'尚未说明，不应当作通用规则'))),
        incomplete?note('本条原文引用不完整，暂不能核实全部依据。','warning'):null,cited.map(evidenceNode)));
    return el('article',{class:`creed-item ${state.read.has(index)?'is-read':''}`,'data-precept-index':index},el('div',{class:'creed-item-line'},el('label',{class:'creed-read-control'},check,el('span',{},String(index+1).padStart(2,'0'))),el('p',{},text(item.text))),details);
  }
  function updateProgress(){
    if(!host?.isConnected)return;
    const count=arr(state.report?.precepts).length;
    const progress=host.querySelector('[data-creed-progress]');if(progress)progress.textContent=`已读 ${state.read.size} / ${count}`;
    const bar=host.querySelector('.creed-progress-fill');if(bar)bar.style.width=`${count?state.read.size/count*100:0}%`;
    const message=host.querySelector('[data-creed-storage]');if(message){message.textContent=state.storageError;message.hidden=!state.storageError;}
  }
  function jobNode(){
    if(!state.job&&!state.starting&&!state.jobError)return null;
    const {el,button}=ctx;
    if(state.job?.status==='completed'&&!state.jobError)return null;
    if(state.job?.status==='failed')return el('div',{class:'creed-job creed-job-failed',role:'status'},el('div',{},el('strong',{},'本次更新失败，保留上次清单'),el('p',{},text(state.job.error)||'没有获得可核验的新清单。')),button('重试上次祖训更新',retry,'',true));
    const stage=typeof state.job?.stage==='object'?state.job.stage.label||state.job.stage.detail:state.job?.stage;
    return el('div',{class:'creed-job',role:'status'},el('div',{},el('strong',{},state.starting?'正在提交祖训更新':text(stage)||'正在整理经验与当时行情'),el('p',{},state.jobError||'可先阅读上次清单。新清单通过引用核验后才会替换。')),state.job?.id?button('查看祖训更新进度',()=>poll(true),'ghost',true):null);
  }
  function renderBody(){
    const {el,tag,button,note}=ctx;
    const report=state.report;
    const update=button(activeJob()?'正在更新祖训':'更新今日祖训',()=>generate(),'primary',true);update.id='creed-update';update.disabled=activeJob()||!usable();
    const heading=el('div',{class:'creed-heading'},el('div',{},el('div',{class:'eyebrow'},'DAILY READING'),el('h2',{},'每日祖训'),el('p',{},'先读经验，再核对今天的条件。')),el('div',{class:'creed-actions'},report?tag(staleReport()?'上次清单 · 需更新':'今日清单',staleReport()?'amber':'teal'):tag('尚未生成'),update));
    const status=ctx.getStatus();
    const authorization=!ctx.hasConsent()&&status?el('p',{class:'creed-authorization'},'更新需要发送本次输入与精选历史摘录。请在下方建议输入区勾选用途授权；已保存清单仍可阅读。'):null;
    const unavailable=status?.available===false?el('p',{class:'creed-authorization'},'本机 Codex 暂不可用；已保存清单仍可阅读。'):null;
    const loadError=state.loadError?note(el('div',{},state.loadError,button('重新读取祖训',()=>load(),'ghost',true)),'warning'):null;
    if(!report)return [heading,authorization,unavailable,loadError,jobNode(),el('div',{class:'creed-empty'},el('strong',{},state.loading?'正在读取已保存清单…':'还没有保存的每日祖训。'),el('p',{},'点击更新后整理约 15 条有出处的提醒；未填写正文时，按判断日选取最近可用复盘。'))];
    const items=arr(report.precepts).map((item,index)=>({item,index}));
    const today=items.filter(({item})=>item.priority==='today');
    const standing=items.filter(({item})=>item.priority!=='today');
    const first=today.length?today.slice(0,5):standing.slice(0,5);
    const warning=marketNote(report);
    const metadata=el('div',{class:'creed-meta'},el('span',{},sourceDescription(report)),el('span',{},`判断截至 ${time(report.as_of)}`),el('span',{},`生成 ${time(report.created_at)}`));
    const stale=staleReport()?el('p',{class:'creed-age-warning'},report.market?.replay?'这是历史回放清单，不能当作今日盘面提醒；需要时更新今日祖训。':'这是上次保存的清单，尚未针对今天更新。'):null;
    const list=el('div',{class:'creed-list'},first.map(({item,index})=>itemNode(item,index,report)));
    if(state.showAll){
      const shown=new Set(first.map(({index})=>index));
      const rest=items.filter(({index})=>!shown.has(index));
      if(rest.length)list.append(el('h3',{class:'creed-list-divider'},'其余经验 · 同样需要适用条件'),...rest.map(({item,index})=>itemNode(item,index,report)));
    }
    const disclosures=el('details',{class:'creed-source-details',open:state.expanded.has('source'),ontoggle:event=>{if(event.target.open)state.expanded.add('source');else state.expanded.delete('source');}},el('summary',{},'时点、来源与限制'),el('div',{},el('p',{},`行情请求截至 ${time(report.market?.as_of||report.as_of)}；已完成分钟边界 ${time(report.market?.data_cutoff)}。`),el('p',{},'本清单是条件性经验提醒，不是永远正确的规律，也不代表已验证收益。'),arr(report.market?.items).length?el('div',{class:'creed-market-items'},arr(report.market.items).map(item=>el('p',{},`${item.name||item.symbol||'行情'} · ${item.status||'状态未提供'} · 观察 ${time(item.observed_at||item.market_time)}`))):null,el('ul',{},[...arr(report.market?.missing),...arr(report.limitations)].filter(Boolean).map(value=>el('li',{},text(value))))));
    return [heading,authorization,unavailable,loadError,jobNode(),metadata,stale,warning?el('p',{class:'creed-market-warning'},warning):null,
      el('div',{class:'creed-list-heading'},el('strong',{},today.length?`${staleReport()?'当时重点':'今日重点'} · ${Math.min(today.length,5)} 条`:'常驻提醒 · 今日相关依据不足'),el('span',{'data-creed-progress':''},`已读 ${state.read.size} / ${items.length}`)),
      el('div',{class:'creed-progress-track','aria-hidden':'true'},el('div',{class:'creed-progress-fill',style:`width:${state.read.size/items.length*100}%`})),list,
      el('div',{class:'creed-bottom'},button(state.showAll?'收起清单':`展开全部 ${items.length} 条祖训`,()=>{state.showAll=!state.showAll;refresh();},'ghost',true),el('span',{},'勾选仅记录阅读，不是交易条件确认。')),
      el('p',{class:'creed-storage-warning','data-creed-storage':'',hidden:!state.storageError},state.storageError),disclosures];
  }
  function refresh(){
    if(!host?.isConnected||!ctx)return;
    if(state.report&&state.readingDate!==readingDay())loadRead();
    host.replaceChildren(...renderBody().filter(Boolean));
  }
  function mount(helpers){ctx=helpers;host=ctx.el('section',{class:'creed-panel','aria-label':'每日祖训阅读清单'});if(state.report&&state.readingDate!==readingDay())loadRead();host.append(...renderBody().filter(Boolean));return host;}
  async function load(){
    if(loadingPromise)return loadingPromise;
    const revision=state.revision;state.loading=true;refresh();
    loadingPromise=(async()=>{
      try{const result=await ctx.api('/api/creed/latest');state.today=result.today||day();if(revision===state.revision)applyReport(result.report||null,{generatedToday:result.generated_today});state.loaded=true;state.loadError='';}
      catch(error){state.loadError=`已保存祖训暂时无法读取：${error.message}`;}
      finally{state.loading=false;loadingPromise=null;refresh();}
      if(state.job?.id&&['pending','running','queued'].includes(state.job.status))await poll(false);
    })();
    return loadingPromise;
  }
  function payloadFromDraft(){
    const draft=ctx.getDraft()||{},payload={mode:'creed'};
    if(text(draft.journal_text).trim())payload.journal_text=text(draft.journal_text).trim();
    if(draft.review_id)payload.review_id=draft.review_id;
    if(draft.as_of){const stamp=`${draft.as_of}:00+08:00`;if(Number.isNaN(new Date(stamp).getTime()))throw new Error('请填写有效的北京时间。');payload.as_of=stamp;}
    return payload;
  }
  async function generate(request){
    if(activeJob())return;
    const payload=request||payloadFromDraft();await ctx.ensureConsent();
    clearTimeout(timer);state.starting=true;state.jobError='';state.job=null;state.lastRequest=payload;refresh();
    try{const job=await ctx.api('/api/advisor/jobs',{method:'POST',body:payload});if(!job?.id)throw new Error('服务未返回祖训任务编号。');state.job={...job,request:payload};persistJob();state.starting=false;await acceptJob(state.job);}
    catch(error){state.job={id:null,status:'failed',error:error.message,request:payload};persistJob();}
    finally{state.starting=false;refresh();}
  }
  async function acceptJob(job){
    state.job={...state.job,...job};persistJob();state.jobError='';
    if(job.status==='completed'){
      clearTimeout(timer);let report=job.result?.report||job.result;
      if(typeof report==='string')report=await ctx.api(`/api/advisor/reports/${encodeURIComponent(report)}`);
      else if(report?.id&&!Array.isArray(report.precepts))report=await ctx.api(`/api/advisor/reports/${encodeURIComponent(report.id)}`);
      else if(!report&&job.report_id)report=await ctx.api(`/api/advisor/reports/${encodeURIComponent(job.report_id)}`);
      if(!report)throw new Error('任务已完成，但未返回可读取的祖训清单。');
      applyReport(report);refresh();ctx.toast('每日祖训已更新，新清单的阅读进度从头记录。');return;
    }
    if(job.status==='failed'){clearTimeout(timer);refresh();return;}
    refresh();schedule();
  }
  function schedule(){clearTimeout(timer);if(state.job?.id&&['pending','running','queued'].includes(state.job.status))timer=setTimeout(()=>poll(false),POLL_MS);}
  async function poll(manual){
    if(readingJob||!state.job?.id)return;readingJob=true;clearTimeout(timer);
    try{await acceptJob(await ctx.api(`/api/advisor/jobs/${encodeURIComponent(state.job.id)}`));}
    catch(error){state.jobError=`祖训更新进度暂不可读取：${error.message}。旧清单保留；可重试读取进度。`;refresh();if(manual)ctx.toast(error.message,'error');}
    finally{readingJob=false;}
  }
  async function retry(){if(activeJob())return;const request=state.lastRequest||state.job?.request;await generate(request);}
  window.addEventListener('storage',event=>{if(state.report?.id&&event.key===READ_KEY+state.report.id){loadRead();refresh();}});
  window.StockCreed={mount,load,refresh};
})();
