'use strict';

// The advisor reuses the app's request, text rendering, and evidence helpers.
(() => {
  const KEY = 'stockreview.advisor';
  const JOB_KEY = 'stockreview.advisor.job';
  const POLL_MS = 10000;
  const verdicts = {reduce:['考虑减仓/退出','amber'],avoid:['暂不参与','stop'],wait:['先观察','wait'],consider:['条件合适可考虑','ready'],hold:['检查持有逻辑','teal'],review:['需要复核','insufficient']};
  const stages = {queued:'任务已排队',pending:'等待开始',preparing:'正在整理本次复盘',retrieving:'正在查找历史依据',retrieving_evidence:'正在查找历史依据',market:'正在核对时点与行情',fetching_market:'正在核对时点与行情',model:'正在生成简短判断',running_codex:'本机 Codex 正在分析',generating:'正在生成简短判断',validating:'正在核对输出与引用',saving:'正在保存建议',completed:'建议已生成',failed:'本次生成未完成'};
  let ctx;
  let timer;
  let generation = 0;
  let starting = false;
  let readingJob = false;
  let reviewLoad = 0;
  const readSession = (key, fallback) => {try{return JSON.parse(sessionStorage.getItem(key)) || fallback;}catch{return fallback;}};
  const emptyDraft = () => ({mode:'review',review_id:'',journal_text:'',question:'',as_of:'',symbols:'',comparison_symbols:''});
  const state = {draft:{...emptyDraft(),...readSession(KEY,{})},status:null,statusError:'',reports:[],reportsError:'',reviewError:'',consentChecked:false,job:readSession(JOB_KEY,null),jobError:'',lastRequest:null,report:null,fromHistory:false,loadingReport:false};
  state.savedReview=null;state.captureSaving=false;
  const arr = value => Array.isArray(value)?value:[];
  const str = value => value==null?'':typeof value==='string'?value:typeof value==='number'||typeof value==='boolean'?String(value):JSON.stringify(value);
  const compactText = value => Array.isArray(value)?value.map(str).join('；'):str(value);
  const isActive = () => ctx && ctx.isActive();
  const consentEnabled = () => state.status?.consent===true || state.status?.consent?.enabled===true || state.status?.consent?.granted===true;
  const jobActive = () => starting || ['pending','running','queued'].includes(state.job?.status);
  const engineLabel = () => typeof state.status?.engine==='string'?state.status.engine:state.status?.engine?.name||'本机 Codex';
  const time = value => {if(!value)return '未标注';const d=new Date(value);return Number.isNaN(d.getTime())?str(value):d.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});};
  const persist = () => {try{sessionStorage.setItem(KEY,JSON.stringify(state.draft));sessionStorage.setItem(JOB_KEY,JSON.stringify(state.job));}catch{ /* Draft persistence must not prevent generating a report. */ }};
  const update = (key,value) => {state.draft[key]=value;persist();updateInputChange();updateReviewLink();};
  const symbols = value => [...new Set(str(value).split(/[\s,，、;；]+/).map(v=>v.trim()).filter(Boolean))];
  const localReplayValue = value => {if(!value)return '';const d=new Date(value);if(Number.isNaN(d.getTime()))return '';const parts=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(d);return parts.replace(' ','T');};

  async function loadStatus() {
    try {state.status=await ctx.api('/api/advisor/status');state.statusError='';}
    catch(error){state.statusError=error.message||'无法读取本机 Codex 状态。';}
  }
  async function loadReports() {
    try{const result=await ctx.api('/api/advisor/reports');state.reports=arr(result.items);state.reportsError='';}
    catch(error){state.reportsError=error.message||'历史建议暂时无法读取。';}
  }
  function renderStatus() {
    const {el,tag,note,button}=ctx;
    if(state.statusError)return note(el('div',{},el('p',{},state.statusError),button('重新检查连接',async()=>{await loadStatus();draw();},'',true)),'error');
    if(!state.status)return el('div',{class:'advisor-engine muted-text'},el('span',{class:'spinner'}),'正在检查建议服务…');
    const available=state.status.available===true;
    const consent=consentEnabled();
    return el('div',{},el('div',{class:'advisor-engine'},el('div',{class:'tag-row'},tag(available?'Codex 可用':'Codex 暂不可用',available?'teal':'amber'),consent?tag('本次用途已授权','teal'):tag('尚未授权','amber')),button('刷新状态',async()=>{await loadStatus();draw();},'ghost',true)),available?null:note(el('div',{},el('strong',{},'暂时无法生成模型建议'),el('p',{},compactText(state.status.detail)||'请确认本机 Codex 已登录并可运行，再刷新状态。')),'warning'),!consent?el('div',{class:'advisor-consent'},el('p',{},'生成建议会通过本机 Codex 向现有 OpenAI 服务发送本次输入、相关行情及少量历史摘录，不发送整个资料库。'),el('label',{class:'candidate-select'},el('input',{type:'checkbox','aria-label':'允许发送本次输入与精选上下文',checked:state.consentChecked,onchange:e=>{state.consentChecked=e.target.checked;updateGenerateButton();}}),'允许按上述范围生成建议')):null);
  }
  function updateGenerateButton() {
    const b=document.querySelector('#advisor-generate');if(!b)return;
    b.disabled=jobActive() || !state.status || Boolean(state.statusError) || state.status.available!==true || (!consentEnabled()&&!state.consentChecked);
    window.StockCreed?.refresh();
  }
  function draftPanel() {
    const {el,field,button,tag,note}=ctx;
    const draft=state.draft;
    const reviewOptions=[{value:'',label:'粘贴或自己写一份'},...ctx.getReviews().map(r=>({value:r.id,label:ctx.reviewLabel(r)}))];
    const modeTabs=el('div',{class:'advisor-mode-tabs',role:'tablist','aria-label':'建议模式'},...[
      ['review','复盘建议'],['buy','买入前问一下'],['trade','卖出 / 持有']
    ].map(([mode,label])=>el('button',{type:'button',role:'tab',class:mode===draft.mode?'active':'','aria-selected':String(mode===draft.mode),onclick:()=>{update('mode',mode);draw();}},label)));
    const source=field('载入已有复盘',draft.review_id,async id=>{
      const selection=++reviewLoad;
      if(!id){update('review_id','');updateReviewLink();return;}
      try{const review=await ctx.api(`/api/reviews/${encodeURIComponent(id)}`);if(selection!==reviewLoad)return;state.draft.review_id=review.id;state.draft.journal_text=review.journal_text||review.original_plan||'';persist();draw();}
      catch(error){ctx.toast(error.message,'error');}
    },{type:'select',options:reviewOptions});
    const journal=field(draft.mode!=='review'?'相关复盘或原计划（可选）':'粘贴你的复盘',draft.journal_text,v=>update('journal_text',v),{type:'textarea',rows:draft.mode!=='review'?7:12,placeholder:draft.mode!=='review'?'可以补充原计划、已有持仓或盘面的变化。未知信息不用猜。':'直接贴今天的复盘。你看到了什么、计划怎么做、哪些地方仍犹豫，都可以写在这里。'});
    const question=draft.mode!=='review'?field(draft.mode==='trade'?'现在考虑减仓、退出，还是继续持有？':'现在想买什么，犹豫在哪里？',draft.question,v=>update('question',v),{type:'textarea',rows:3,placeholder:draft.mode==='trade'?'写持仓、原退出计划、当前变化和想问的问题。上涨或下跌本身不自动决定卖出。':'写股票名称或代码、你看到的价格位置，以及此刻想问的问题。'}):null;
    const replay=field('回看时间（北京时间，可选）',draft.as_of,v=>{update('as_of',v);updateTimeMode();},{type:'datetime-local',hint:'留空按本次点击时点核对'});
    const optional=el('details',{class:'advisor-options'},el('summary',{},'补充证券代码 / 同组比较（可选）'),el('div',{class:'form-grid'},field('关注的证券代码',draft.symbols,v=>update('symbols',v),{placeholder:'多个代码用逗号分隔'}),field('用于比较的证券代码',draft.comparison_symbols,v=>update('comparison_symbols',v),{placeholder:'仅填写本次想比较的标的'})),el('p',{class:'muted-text'},'只比较本次提供或已指定的同组候选。“相对更强”和“当前买点更好”会分开判断。'));
    const generate=button(draft.mode==='buy'?'看看这笔买入':draft.mode==='trade'?'看看卖出与持有':'生成简短建议',submit,'primary');generate.id='advisor-generate';
    return el('section',{class:'card advisor-composer'},modeTabs,el('div',{class:'card-body'},source,state.reviewError?note(state.reviewError,'warning'):null,el('div',{id:'advisor-review-link',class:'advisor-linked'}),question?el('div',{class:'advisor-question'},question):null,journal,el('div',{class:'advisor-time-row'},replay,el('div',{id:'advisor-time-mode',class:'advisor-time-mode'})),optional,el('div',{class:'advisor-submit'},el('p',{class:'muted-text'},'给你几条重点判断；条件、原文和行情可展开查看。'),generate),el('div',{id:'advisor-engine-panel'},renderStatus())));
  }
  function updateReviewLink() {
    const node=document.querySelector('#advisor-review-link');if(!node)return;
    const id=state.draft.review_id;
    const saved=ctx.getReviews().find(review=>review.id===id)||(state.savedReview?.id===id?state.savedReview:null);
    if(!id){node.replaceChildren(...(state.draft.mode==='review'?[ctx.el('span',{},'生成建议时先保存复盘原文，之后可直接在自动盯盘中选择。')]:[]));return;}
    const changed=saved&&state.draft.journal_text.trim()!==String(saved.journal_text||saved.original_plan||'').trim();
    const count=new Set([...arr(saved?.holdings),...arr(saved?.candidates),...arr(saved?.monitor_targets)].map(item=>item.symbol).filter(Boolean)).size;
    const unresolved=arr(saved?.monitor_extraction?.unresolved);
    const status=saved?.monitor_extraction?.status;
    const details=changed?'当前改稿尚未保存，生成时会另存一份，原记录保留。':`${count} 只证券可在盯盘中载入${unresolved.length?`，${unresolved.length} 项名称待确认`:''}${status==='pending'?'；证券仍在整理':''}。`;
    node.replaceChildren(ctx.tag(changed?'原复盘已保存':'复盘已保存到本机'),ctx.el('span',{},details),ctx.button('去自动盯盘',()=>{window.StockMonitor?.prepareReview(id);return ctx.navigate('monitor');},'ghost',true));
  }
  function updateTimeMode() {
    const node=document.querySelector('#advisor-time-mode');if(!node)return;
    const replay=Boolean(state.draft.as_of);
    node.replaceChildren(ctx.tag(replay?'历史回放':'当前时点',replay?'amber':'teal'),ctx.el('span',{},replay?`只使用 ${time(`${state.draft.as_of}:00+08:00`)} 及之前可得的信息。`:'按本次点击时的可得信息核对，不会持续盯盘。'));
  }
  function stageText(job) {const stage=job?.stage;return typeof stage==='object'?stage.label||stage.detail||stage.name||'正在处理本次请求':stages[stage]||str(stage)||stages[job?.status]||'正在处理本次请求';}
  function jobPanel() {
    const {el,note,button,tag}=ctx;
    if(!state.job&&!starting)return null;
    const job=state.job||{status:'pending',stage:'preparing'};
    if(job.status==='completed'&&!state.jobError)return null;
    if(job.status==='failed')return el('section',{class:'card advisor-job failed'},el('div',{class:'card-body'},tag('本次生成未完成','red'),el('h3',{},stageText(job)),el('p',{},compactText(job.error)||'没有得到可验证的模型输出。未用本地规则冒充模型建议。'),button('重试本次请求',retryJob,'primary',true)));
    return el('section',{class:'card advisor-job'},el('div',{class:'card-body'},el('div',{class:'advisor-job-heading'},el('span',{class:'spinner','aria-hidden':'true'}),el('strong',{},state.captureSaving?'正在保存复盘原文':starting?'正在提交本次请求':stageText(job))),el('p',{class:'muted-text'},'正在整理行情、精选历史依据并生成判断。结果会保存，过程可能需要几分钟。'),state.jobError?note(el('div',{},state.jobError,el('p',{},'任务可能仍在运行。重试读取进度不会新建任务。')),'warning'):null,button('查看最新进度',()=>pollJob(true),'ghost',true)));
  }
  function reportTime(report) {
    const {el,tag}=ctx;
    const asOf=report.as_of||report.market?.as_of;
    const replay=report.market?.replay===true;
    return el('div',{class:`advisor-report-time ${state.fromHistory||replay?'historical':''}`},el('div',{class:'tag-row'},tag(replay?'历史回放':state.fromHistory?'已保存的时点建议':'本次时点建议',state.fromHistory||replay?'amber':'teal'),el('strong',{},`判断截至 ${time(asOf)}`)),el('p',{},`当前时间 ${time(new Date().toISOString())}（北京时间）${state.fromHistory?'。这份记录不是对当前价格的重新判断。':replay?'。回放不使用该时点之后的信息。':'。行情变化后，需要重新生成建议。'}`));
  }
  function updateInputChange() {
    const node=document.querySelector('#advisor-input-change');if(!node)return;
    const submitted=state.lastRequest;const draft=state.draft;
    const changed=!state.fromHistory&&submitted&&(submitted.mode!==draft.mode||submitted.journal_text!==draft.journal_text.trim()||submitted.question!==(draft.mode!=='review'?draft.question.trim():'')||(submitted.review_id||'')!==(draft.review_id||'')||(submitted.as_of||'')!==(draft.as_of?`${draft.as_of}:00+08:00`:'')||JSON.stringify(submitted.symbols||[])!==JSON.stringify(symbols(draft.symbols))||JSON.stringify(submitted.comparison_symbols||[])!==JSON.stringify(symbols(draft.comparison_symbols)));
    node.hidden=!changed;
  }
  function evidenceNode(evidence) {
    const {el,tag,button}=ctx;
    const labels={support:'支持依据',counter:'反例',context:'背景'};
    return el('div',{class:'advisor-evidence'},el('div',{class:'tag-row'},tag(labels[evidence.role]||'待核验依据'),el('span',{class:'muted-text'},[evidence.date,evidence.source].filter(Boolean).join(' · '))),el('strong',{},evidence.title||'历史原文'),evidence.quote?el('blockquote',{},compactText(evidence.quote)):null,evidence.article_id?button('阅读原文',()=>ctx.articleDrawer(evidence.article_id,evidence.content_hash),'ghost',true):el('p',{class:'muted-text'},'未提供可打开的原文编号。'));
  }
  function cardNode(advice,index,report) {
    const {el,tag,note}=ctx;
    const [label,style]=verdicts[advice.verdict]||['需要复核','insufficient'];
    const evidence=arr(report.evidence);
    const referenced=arr(advice.evidence_ids).map(id=>evidence.find(item=>String(item.id)===String(id))).filter(Boolean);
    const missing=arr(advice.evidence_ids).filter(id=>!evidence.some(item=>String(item.id)===String(id)));
    const alternatives=arr(advice.alternatives);
    return el('article',{class:`advisor-advice-card verdict-${style}`},el('div',{class:'advisor-card-top'},el('span',{class:'advisor-card-number'},String(index+1).padStart(2,'0')),tag(label,style),arr(advice.symbols).length?el('span',{class:'advisor-card-symbols'},arr(advice.symbols).join(' · ')):null),el('h3',{},advice.title||advice.judgment||'需要关注的一点'),advice.judgment&&advice.judgment!==advice.title?el('p',{class:'advisor-judgment'},compactText(advice.judgment)):null,advice.reason?el('p',{class:'advisor-reason'},compactText(advice.reason)):null,el('details',{class:'advisor-card-details'},el('summary',{},'条件与依据',el('span',{},referenced.length?`${referenced.length} 条原文`:'行情/计划推断')),el('div',{class:'advisor-condition'},el('strong',{},'什么情况下需要改变判断'),el('p',{},compactText(advice.condition)||'本条未单独给出条件，请结合本次信息缺口核验。')),alternatives.length?el('div',{class:'advisor-alternatives'},el('strong',{},'同组比较'),alternatives.map(item=>el('div',{},el('h4',{},[item.name,item.symbol].filter(Boolean).join(' ')||'比较标的'),el('p',{},compactText(item.assessment)),item.reason?el('p',{class:'muted-text'},compactText(item.reason)):null))):null,referenced.length?referenced.map(evidenceNode):el('p',{class:'muted-text'},'本条依据本次行情或原计划推断，没有引用历史原文。'),missing.length?note('部分引用未包含在报告中，暂不能回查。','warning'):null));
  }
  function factsView(value,depth=0) {
    const {el}=ctx;
    if(value==null)return el('span',{class:'muted-text'},'未提供');
    if(typeof value!=='object')return el('span',{},str(value));
    if(Array.isArray(value)){if(!value.length)return el('span',{class:'muted-text'},'未提供');return el('div',{class:'advisor-fact-list'},value.map(item=>el('div',{},factsView(item,depth+1))));}
    const names={symbol:'代码',name:'名称',source:'来源',price:'价格',prev_close:'昨收',change_pct:'涨跌幅（%）',market_time:'行情时间',received_at:'获取时间',status:'状态',as_of:'数据截止',date:'日期',time:'时间',volume:'成交量',amount:'成交额',quote:'报价',daily:'日线',intraday:'盘中轨迹',minute:'分钟轨迹',minutes:'分钟轨迹',bars:'行情记录',open:'开盘',close:'收盘',high:'最高',low:'最低',error:'异常',warning:'提醒',warnings:'提醒',limitations:'限制',missing:'缺失信息',replay:'回放模式',user_observation:'用户自述',observation:'观察',note:'说明',available:'可用',historical:'历史数据',items:'标的',benchmark:'基准',relative_strength:'相对表现'};
    return el('dl',{class:'advisor-facts'},Object.entries(value).map(([key,item])=>el('div',{},el('dt',{},names[key]||key),el('dd',{},typeof item==='object'&&item!==null&&depth>1?el('details',{},el('summary',{},Array.isArray(item)?`${item.length} 条记录`:'展开数据'),factsView(item,depth+1)):factsView(item,depth+1)))));
  }
  function reportView(report) {
    const {el,note,tag,button}=ctx;
    if(!report)return null;
    const cards=arr(report.cards);
    const market=report.market||{};
    const limitations=arr(report.limitations);
    const input=report.input_summary;
    const marketDetails=el('details',{class:'advisor-report-details'},
      el('summary',{},'行情快照与数据缺口'),
      el('div',{class:'advisor-detail-body'},
        el('p',{class:'muted-text'},`行情截止 ${time(market.as_of||report.as_of)} · ${market.replay?'回放数据':'本次获取的数据'}`),
        arr(market.missing).length?note(arr(market.missing).map(compactText).join('；'),'warning'):null,
        factsView(market.items||[]),
        arr(market.limitations).length?el('ul',{class:'advisor-limitations'},arr(market.limitations).map(v=>el('li',{},compactText(v)))):null));
    const limitationDetails=limitations.length?el('details',{class:'advisor-report-details'},
      el('summary',{},'本次判断的限制'),
      el('ul',{class:'advisor-limitations'},limitations.map(v=>el('li',{},compactText(v))))):null;
    return el('section',{class:'advisor-report'},
      el('div',{class:'advisor-report-heading'},el('div',{},el('div',{class:'eyebrow'},'POINT-IN-TIME VIEW'),el('h2',{},report.title||'本次重点建议')),tag(report.mode!=='review'?'交易建议':'复盘建议')),
      reportTime(report),
      el('p',{id:'advisor-input-change',class:'advisor-input-change',hidden:true},'上方输入已修改；这里仍是上次提交时的建议。重新生成才会采用新内容。'),
      report.summary?el('p',{class:'advisor-report-summary'},compactText(report.summary)):null,
      el('div',{class:'advisor-advice-grid'},cards.length?cards.slice(0,5).map((advice,index)=>cardNode(advice,index,report)):note('这份报告没有可显示的建议条目，请查看限制或重新生成。','warning')),
      cards.length>5?el('p',{class:'muted-text'},`先显示前 5 条重点；报告实际返回 ${cards.length} 条。`):null,
      marketDetails,limitationDetails,
      input?el('details',{class:'advisor-report-details'},el('summary',{},'保存的输入摘要'),el('div',{class:'advisor-detail-body'},factsView(input))):null,
      el('div',{class:'advisor-report-meta'},el('span',{},`生成于 ${time(report.created_at)} · ${typeof report.engine==='string'?report.engine:'本机 Codex'}`),button('复制简短建议',()=>copyReport(report),'ghost',true)));
  }
  async function copyReport(report) {
    const lines=[report.title||'复盘建议',`判断截至 ${time(report.as_of||report.market?.as_of)}（北京时间）`,compactText(report.summary),...arr(report.cards).map((item,index)=>`${index+1}. ${compactText(item.judgment||item.title)}\n${compactText(item.reason)}\n条件：${compactText(item.condition)||'未提供'}`)];
    try{await navigator.clipboard.writeText(lines.join('\n\n'));ctx.toast('已复制带判断时间的简短建议。');}
    catch{ctx.showDrawer('手动复制建议',ctx.field('建议文本',lines.join('\n\n'),()=>{},{type:'textarea',rows:18,readonly:true}));ctx.toast('剪贴板不可用，已打开可手动复制的文本。','error');}
  }
  function historyPanel() {
    const {el,button,tag,empty,note}=ctx;
    const items=state.reports;
    return el('section',{class:'card advisor-history'},el('div',{class:'card-head'},el('div',{},el('h2',{},'已保存的建议'),el('p',{},'回到当时的输入和判断，不把旧结论当实时。')),button('刷新',async()=>{await loadReports();draw();},'ghost',true)),el('div',{class:'card-body'},state.reportsError?note(state.reportsError,'warning'):null,items.length?el('div',{class:'advisor-history-list'},items.slice(0,8).map(report=>el('button',{type:'button','data-report-id':report.id,class:`advisor-history-item ${state.report?.id===report.id?'selected':''}`,onclick:()=>openReport(report.id)},el('span',{class:'advisor-history-title'},report.title||'已保存建议'),el('span',{class:'advisor-history-date'},time(report.as_of||report.created_at)),tag(report.mode!=='review'?'交易建议':'复盘',report.market?.replay?'amber':'')))):empty('还没有建议记录','生成完成后会自动保存，稍后可以重新打开。'),items.length>8?ctx.field('打开更早的建议','',id=>{if(id)openReport(id);},{type:'select',options:[{value:'',label:`共 ${items.length} 份，选择一份查看`},...items.slice(8).map(r=>({value:r.id,label:`${time(r.as_of||r.created_at)} · ${r.title||'已保存建议'}`}))]}):null));
  }
  function draw() {
    if(!isActive())return;
    const {el,main,pageHeading,note,empty,button}=ctx;
    const creed=window.StockCreed?.mount({...ctx,getDraft:()=>state.draft,getStatus:()=>state.status,hasConsent:consentEnabled,canGenerate:()=>Boolean(state.status?.available===true&&!state.statusError&&(consentEnabled()||state.consentChecked)),ensureConsent});
    main.replaceChildren(pageHeading('advice','贴复盘，或说说想买的票。重点判断先看，条件与历史依据再展开。'),...(creed?[creed]:[]),el('div',{class:'advisor-layout'},el('div',{class:'advisor-main'},draftPanel(),el('div',{id:'advisor-job-panel'},jobPanel()),el('div',{id:'advisor-report-panel'},state.loadingReport?el('div',{class:'loading-screen'},el('span',{class:'spinner'}),'正在读取保存的建议…'):state.report?reportView(state.report):jobActive()?null:empty('先留下你的想法','无需填满风险表。把你知道的情况说清楚，不确定的地方交给本次建议一起检查。'))),el('aside',{class:'advisor-side'},historyPanel(),el('div',{class:'advisor-side-note'},el('span',{class:'eyebrow'},'KEEP THE CONTEXT'),el('h3',{},'每次判断都有一个时点'),el('p',{},'当前价格、原计划和候选比较变了，结论也可能变化。更强的股票，也需要合适的买点。'),button('打开详细计划',()=>ctx.navigate('desk'),'ghost',true)))));
    updateTimeMode();updateReviewLink();updateGenerateButton();updateInputChange();
  }
  function drawProgress() {
    if(!isActive())return;
    const job=document.querySelector('#advisor-job-panel');if(job)job.replaceChildren(...[jobPanel()].filter(Boolean));
    updateGenerateButton();
  }
  async function openReport(id) {
    state.loadingReport=true;draw();
    try{state.report=await ctx.api(`/api/advisor/reports/${encodeURIComponent(id)}`);state.fromHistory=true;}
    catch(error){ctx.toast(error.message,'error');}
    finally{state.loadingReport=false;draw();if(isActive())document.querySelector('#advisor-report-panel')?.scrollIntoView({behavior:'smooth',block:'start'});}
  }
  function requestFromDraft() {
    const draft=state.draft;
    if(draft.mode==='review'&&!draft.journal_text.trim()&&!draft.review_id)throw new Error('先粘贴复盘，或载入一份已有复盘。');
    if(draft.mode!=='review'&&!draft.question.trim())throw new Error(draft.mode==='trade'?'先写下持仓变化与卖出或持有的问题。':'先写下想买的票和本次想问的问题。');
    const payload={mode:draft.mode,journal_text:draft.journal_text.trim(),question:draft.mode!=='review'?draft.question.trim():''};
    if(draft.review_id)payload.review_id=draft.review_id;
    if(draft.as_of){const stamp=`${draft.as_of}:00+08:00`;if(Number.isNaN(new Date(stamp).getTime()))throw new Error('请填写有效的北京时间。');payload.as_of=stamp;}
    const mainSymbols=symbols(draft.symbols);const comparison=symbols(draft.comparison_symbols);
    if(mainSymbols.length)payload.symbols=mainSymbols;if(comparison.length)payload.comparison_symbols=comparison;
    return payload;
  }
  async function ensureConsent() {
    if(!state.status||state.status.available!==true||state.statusError)throw new Error('本机 Codex 状态尚不可用，请先刷新状态。');
    if(!consentEnabled()){
      if(!state.consentChecked)throw new Error('请先勾选允许发送本次输入与精选上下文。');
      const result=await ctx.api('/api/advisor/consent',{method:'POST',body:{enabled:true}});state.status.consent=result.consent??result;await loadStatus();if(!consentEnabled())throw new Error('尚未确认授权状态，请刷新状态后重试。');
    }
    const engine=document.querySelector('#advisor-engine-panel');if(engine)engine.replaceChildren(renderStatus());
    updateGenerateButton();
  }
  async function submit() {
    if(jobActive())return;
    const payload=requestFromDraft();await startJob(payload);
  }
  async function startJob(payload) {
    payload={...payload};const previousId=payload.review_id||'';
    clearTimeout(timer);starting=true;state.captureSaving=payload.mode==='review';state.jobError='';state.job=null;state.report=null;state.fromHistory=false;state.lastRequest=payload;draw();
    try{
      if(payload.mode==='review'){
        const captured=await ctx.api('/api/reviews/capture',{method:'POST',body:{journal_text:payload.journal_text,review_id:payload.review_id,as_of:payload.as_of}});
        if(!captured.review?.id)throw new Error('服务未返回保存的复盘记录，尚未提交模型。');
        state.savedReview=captured.review;payload.review_id=captured.review.id;state.lastRequest=payload;
        if(state.draft.mode==='review'&&state.draft.journal_text.trim()===payload.journal_text&&(state.draft.review_id||'')===previousId){state.draft.review_id=payload.review_id;}
        state.captureSaving=false;persist();
        try{await ctx.fetchReviews();state.reviewError='';}catch{state.reviewError='复盘已保存，列表暂未刷新；进入盯盘页后可重新读取。';}
        draw();
      }
      await ensureConsent();
      state.job=await ctx.api('/api/advisor/jobs',{method:'POST',body:payload});if(!state.job?.id)throw new Error('服务未返回任务编号，请重试。');state.job.request=payload;persist();starting=false;await handleJob(state.job);
    }catch(error){starting=false;const stage=state.captureSaving?'复盘保存未完成':'建议生成未完成';state.captureSaving=false;state.job={id:null,status:'failed',stage,error:error.message,request:payload};persist();draw();}
  }
  async function handleJob(job) {
    state.job={...state.job,...job};persist();
    if(job.status==='completed'){
      clearTimeout(timer);let result=job.result;
      if(result?.report)result=result.report;
      if(typeof result==='string')result=await ctx.api(`/api/advisor/reports/${encodeURIComponent(result)}`);
      else if(result?.id&&!Array.isArray(result.cards))result=await ctx.api(`/api/advisor/reports/${encodeURIComponent(result.id)}`);
      else if(!result&&job.report_id)result=await ctx.api(`/api/advisor/reports/${encodeURIComponent(job.report_id)}`);
      if(!result||typeof result!=='object')throw new Error('任务已完成，但未返回可读取的建议。请刷新已保存的建议。');
      state.report=result;state.fromHistory=false;state.jobError='';await loadReports();if(state.job.request?.mode==='review'){try{await ctx.fetchReviews();}catch{}}draw();ctx.toast('简短建议已生成并保存。');return;
    }
    if(job.status==='failed'){clearTimeout(timer);if(state.job.request?.mode==='review'){try{await ctx.fetchReviews();}catch{}}draw();return;}
    drawProgress();schedulePoll();
  }
  function schedulePoll() {clearTimeout(timer);if(state.job?.id&&['pending','running','queued'].includes(state.job.status))timer=setTimeout(()=>pollJob(false),POLL_MS);}
  async function pollJob(manual=false) {
    if(readingJob||!state.job?.id)return;
    readingJob=true;clearTimeout(timer);
    try{const job=await ctx.api(`/api/advisor/jobs/${encodeURIComponent(state.job.id)}`);state.jobError='';await handleJob(job);}
    catch(error){state.jobError=error.message||'暂时无法读取任务进度。';drawProgress();if(manual)ctx.toast(state.jobError,'error');}
    finally{readingJob=false;}
  }
  async function retryJob() {
    const payload=state.lastRequest||state.job?.request;
    await loadStatus();if(state.status?.available!==true||!consentEnabled()){draw();return;}
    if(payload)await startJob(payload);else await submit();
  }
  async function render(helpers) {
    ctx=helpers;const current=++generation;draw();
    const results=await Promise.allSettled([loadStatus(),loadReports(),ctx.fetchReviews(),window.StockCreed?.load()]);
    state.reviewError=results[2].status==='rejected'?'已有复盘暂时无法读取，仍可粘贴正文。':'';
    if(current!==generation||!isActive())return;
    draw();
    if(state.job?.id&&['pending','running','queued'].includes(state.job.status))await pollJob(false);
  }
  window.StockAdvisor={render};
})();
