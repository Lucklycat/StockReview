'use strict';

// One document owns polling across views; quotes and model reports keep separate clocks.
(() => {
  const MIN_POLL = 3000;
  const MAX_POLL = 60000;
  const MAX_SYMBOLS = 20;
  const soundPreference=()=>{try{return sessionStorage.getItem('stockreview.monitor.sound')!=='off';}catch{return true;}};
  const state={snapshot:null,loading:false,editing:false,error:'',selected:new Set(),derived:new Map(),reviewId:'',autoAdvice:true,sound:soundPreference(),soundError:'',pausedReason:'',localSession:null,active:false,starting:false,startRequestPending:false,stopping:false,inflight:false,initialized:false,seen:new Set(),failures:0,nextPoll:MIN_POLL,renderedReport:null,newEventCount:0,advisorStatus:null};
  let ctx;
  let timer;
  let epoch=0;
  let configVersion=0;
  let snapshotRevision=0;
  let pageClosing=false;
  let refreshOnFinish=false;
  let tickFinished=Promise.resolve();
  let audioContext;
  let requestedReview='';
  state.reviewInfo=null;
  state.ideaDraft={symbol:'',logic:'',editing:false};
  state.ideaSaving=false;state.ideaError='';state.reportSeen=new Set();state.reportDirection=null;
  const arr=value=>Array.isArray(value)?value:[];
  const text=value=>value==null?'':typeof value==='string'?value:JSON.stringify(value);
  const activePage=()=>ctx&&ctx.isActive();
  const visible=()=>document.visibilityState!=='hidden';
  const runnable=()=>state.active&&state.localSession&&!pageClosing;
  const time=value=>{if(!value)return '未提供';const d=new Date(value);return Number.isNaN(d.getTime())?String(value):d.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});};
  const number=(value,digits=2)=>value==null||value===''||!Number.isFinite(Number(value))?'—':Number(value).toLocaleString('zh-CN',{maximumFractionDigits:digits});
  const percent=value=>value==null?'—':`${Number(value)>0?'+':''}${number(value)}%`;
  const canonical=value=>{const raw=String(value||'').trim().toLowerCase();if(/^(sh|sz|bj)\d{6}$/.test(raw))return raw;if(/^\d{6}$/.test(raw))return (/^(4|8|92)/.test(raw)?'bj':/^[569]/.test(raw)?'sh':'sz')+raw;return '';};
  const configuredSymbols=config=>arr(config?.symbols).map(canonical).filter(Boolean);
  const hasConsent=()=>state.advisorStatus?.consent===true||state.advisorStatus?.consent?.enabled===true;
  const setSoundPreference=()=>{try{sessionStorage.setItem('stockreview.monitor.sound',state.sound?'on':'off');}catch{}};

  function watchRows() {
    const watch=Array.isArray(state.snapshot?.watchlist)?state.snapshot.watchlist:arr(state.snapshot?.watchlist?.items);
    const mapped=new Map(watch.map(row=>[canonical(row.symbol),{...row,origin:'watchlist'}]).filter(([symbol])=>symbol));
    state.derived.forEach((row,symbol)=>{if(!mapped.has(symbol))mapped.set(symbol,row);});
    state.selected.forEach(symbol=>{if(!mapped.has(symbol))mapped.set(symbol,{symbol,name:'',origin:'saved'});});
    return [...mapped.values()];
  }
  function adopt(snapshot,{initial=false}={}) {
    if(!snapshot||typeof snapshot!=='object')return;
    if(snapshot.config_revision!=null&&Number(snapshot.config_revision)<Number(state.snapshot?.config_revision??0))return false;
    state.snapshot={...state.snapshot,...snapshot};
    snapshotRevision++;
    if(initial&&!state.initialized){
      const config=snapshot.config||{};
      state.selected=new Set(configuredSymbols(config));
      state.reviewId=config.review_id||'';
      state.autoAdvice=config.auto_advice!==false;
      state.initialized=true;
    }
    if(initial&&!state.active)arr(snapshot.events).forEach(event=>{if(event.id)state.seen.add(event.id);});
    if(state.active&&snapshot.config)state.selected=new Set(configuredSymbols(snapshot.config));
    const next=Number(snapshot.next_poll_ms);
    state.nextPoll=Number.isFinite(next)?Math.max(MIN_POLL,Math.min(MAX_POLL,next)):MIN_POLL;
    return true;
  }
  const configurationLocked=()=>state.loading||state.editing||state.ideaSaving||state.active||state.starting||state.startRequestPending||state.stopping;
  const ideaLocked=()=>state.loading||state.editing||state.ideaSaving||state.starting||state.startRequestPending||state.stopping||(!state.active&&state.snapshot?.running);
  const ideaRows=()=>arr(state.snapshot?.config?.ideas);
  const chinaDay=value=>new Date(value).toLocaleDateString('en-CA',{timeZone:'Asia/Shanghai'});
  function ideaView() {
    const {el,field,button,note}=ctx;
    const draft=state.ideaDraft;
    const changed=(key,value)=>{draft[key]=value;draft.revision??=Number(state.snapshot?.config_revision??0);};
    const code=field('股票代码',draft.symbol,value=>changed('symbol',value),{placeholder:'六位代码，例如 000001'});
    const logic=field('买入逻辑',draft.logic,value=>changed('logic',value),{type:'textarea',rows:3,placeholder:'为什么想买？等什么条件？什么情况放弃？写一句也可以。'});
    logic.querySelector('textarea').maxLength=1000;
    const submit=button(draft.editing?'保存逻辑':'加入盯盘',saveIdea,'primary');submit.id='monitor-idea-submit';
    const form=el('div',{id:'monitor-idea-form',class:'monitor-idea-form'},code,logic,el('div',{class:'monitor-idea-actions'},submit,el('span',{},'保存后直接盯盘；已有股票可更新逻辑。')));
    form.querySelectorAll('input,textarea,button').forEach(input=>input.disabled=ideaLocked());
    const rows=ideaRows();
    const items=rows.map(item=>{
      const selected=state.selected.has(item.symbol);const old=chinaDay(item.updated_at)!==chinaDay(Date.now());
      const edit=button('修改逻辑',()=>{state.ideaDraft={symbol:item.symbol,logic:item.logic,editing:true,revision:Number(state.snapshot?.config_revision??0)};state.ideaError='';draw();document.querySelector('#monitor-idea-form textarea')?.focus();},'ghost',true);
      edit.setAttribute('aria-label',`修改买入逻辑 ${item.symbol}`);edit.disabled=ideaLocked();
      return el('article',{class:'monitor-idea','data-idea-symbol':item.symbol},el('div',{class:'monitor-idea-heading'},el('strong',{},item.name||item.symbol),el('small',{},item.symbol),edit),el('p',{},item.logic),el('small',{class:old?'monitor-idea-old':''},`${time(item.updated_at)} · ${old?'历史逻辑，修改保存后参与今日判断':selected?'已加入本次盯盘':'已保存，未选入本次盯盘'}`));
    });
    return el('div',{},form,state.ideaError?note(state.ideaError,'warning'):null,!state.autoAdvice?note('自动建议当前关闭。保存逻辑后可观察价格变化；在下方开启“关键变化后自动生成建议”才会进行模型复核。','muted'):null,rows.length?el('details',{class:'monitor-ideas',open:rows.length<=3},el('summary',{},`已保存 ${rows.length} 条买入逻辑`),el('div',{class:'monitor-idea-list'},items)):null,el('p',{class:'muted-text'},'加入后结合行情与历史经验判断；异动时复核，有当日逻辑时约每5分钟再检查。只在判断首次出现或方向变化时提醒，未确认的条件仍需观察。'));
  }
  async function saveIdea() {
    if(ideaLocked()||pageClosing)return;
    const symbol=canonical(state.ideaDraft.symbol);const logic=state.ideaDraft.logic.trim();
    if(!symbol)throw new Error('请填写六位股票代码，或带 sh / sz / bj 前缀的代码。');
    if(!logic||logic.length>1000)throw new Error('请写下1至1000字的买入逻辑。');
    if(!state.selected.has(symbol)&&state.selected.size>=MAX_SYMBOLS)throw new Error('本次已关注20只，请先减少关注数量。');
    const operation=epoch;const session=state.localSession;const wasActive=state.active;
    state.ideaSaving=true;state.ideaError='';configVersion++;
    const soundReady=state.sound?unlockAudio():Promise.resolve(false);
    draw();
    try{
      await soundReady;
      if(operation!==epoch||pageClosing)return;
      const result=await ctx.api('/api/monitor/ideas',{method:'POST',body:{symbol,logic,session_id:session,expected_revision:state.ideaDraft.revision??Number(state.snapshot?.config_revision??0),...(!wasActive?{base_symbols:[...state.selected]}:{})}});
      if(operation!==epoch||pageClosing)return;
      if(wasActive&&(result.session_id!==session||!result.running))throw new Error('盯盘会话已变化，请刷新状态后再添加。');
      if(adopt(result)===false)throw new Error('盯盘配置已更新，请刷新状态后核对这条逻辑。');
      state.selected=new Set(configuredSymbols(result.config));
      state.ideaDraft={symbol:'',logic:'',editing:false};state.reportDirection=null;
      ctx.toast('买入逻辑已保存，等待有效行情和下一次模型复核。');
      if(!wasActive&&state.inflight)await tickFinished;
      if(operation!==epoch||pageClosing)return;
      state.ideaSaving=false;
      if(wasActive)requestRefresh();else await startMonitoring({fromIdea:true});
    }catch(error){
      if(operation===epoch){
        state.ideaError=error.message||'保存失败，输入已保留，请重试。';
        if(error.status===409){try{const latest=await ctx.api('/api/monitor');if(operation===epoch&&adopt(latest)!==false){state.ideaDraft.revision=Number(latest.config_revision??0);state.ideaError+=' 已读取最新状态，输入保留；核对下方逻辑后可再次保存。';}}catch{}}
      }
    }finally{state.ideaSaving=false;configVersion++;draw();await applyRequestedReview();}
  }
  function lockConfiguration(root) {
    if(!root)return;
    const locked=configurationLocked();
    root.querySelectorAll('input,select,textarea,button').forEach(input=>input.disabled=locked||(state.snapshot?.running===true&&input.classList.contains('monitor-remove')));
  }
  async function editConfiguration(action) {
    if(configurationLocked())return;
    state.editing=true;configVersion++;
    lockConfiguration(document.querySelector('#monitor-configuration'));paintRuntime();
    try{return await action();}
    finally{state.editing=false;configVersion++;draw();await applyRequestedReview();}
  }
  async function removeWatch(symbol) {
    await editConfiguration(async()=>{
      const result=await ctx.api('/api/monitor/watch/remove',{method:'POST',body:{symbol}});
      adopt(result);state.selected.delete(symbol);state.derived.delete(symbol);
      ctx.toast('已从关注列表删除。');
    });
  }
  function updateSelectionLabel() {
    const node=document.querySelector('#monitor-selection-count');
    if(node)node.textContent=`已选 ${state.selected.size} / ${MAX_SYMBOLS}`;
    paintRuntime();
  }
  function selectionView() {
    const {el,field,button,tag,note,empty}=ctx;
    const rows=watchRows();
    let addCode='';
    const selection=el('div',{class:'monitor-selection-list'},rows.map(row=>{
      const symbol=canonical(row.symbol);
      const check=el('input',{type:'checkbox','aria-label':`关注 ${row.name||symbol}`,checked:state.selected.has(symbol),onchange:event=>{
        if(event.target.checked){if(state.selected.size>=MAX_SYMBOLS){event.target.checked=false;ctx.toast(`每批最多关注 ${MAX_SYMBOLS} 只，请先取消其他选择。`,'error');return;}state.selected.add(symbol);}else state.selected.delete(symbol);
        updateSelectionLabel();
      }});
      const remove=button('删除',()=>removeWatch(symbol),'ghost monitor-remove',true);
      remove.setAttribute('aria-label',`删除关注 ${row.name||symbol}`);
      return el('div',{class:'monitor-stock-choice','data-watch-symbol':symbol},el('label',{class:'monitor-stock-select'},check,el('span',{},el('strong',{},row.name||symbol),el('small',{},symbol,row.origin==='review'?' · 复盘记录':row.origin==='saved'?' · 已存配置':''))),remove);
    }));
    const review=field('关联复盘（可选）',state.reviewId,async value=>{state.reviewId=value;state.reviewInfo=null;if(value){try{await loadReview();}catch(error){ctx.toast(error.message,'error');}}else draw();},{type:'select',options:[{value:'',label:'不关联复盘'},...ctx.getReviews().map(item=>({value:item.id,label:ctx.reviewLabel(item)}))]});
    const extraction=state.reviewInfo?.id===state.reviewId?state.reviewInfo.monitor_extraction:null;
    const configuration=el('div',{id:'monitor-configuration'},
      el('div',{class:'monitor-config-top'},review,button('载入持仓与候选',loadReview,'',true)),
      extraction?.status==='pending'?note('复盘原文已保存，证券仍在整理。稍后可点击“载入持仓与候选”刷新。','muted'):null,
      extraction?.status==='error'?note('复盘原文已保存，证券整理未完成；可以先按代码添加关注。','warning'):null,
      arr(extraction?.unresolved).length?note(el('div',{},el('strong',{},'以下名称待确认，尚未自动加入'),el('ul',{},extraction.unresolved.map(item=>el('li',{},text(item))))),'warning'):null,
      el('div',{class:'monitor-selection-heading'},el('strong',{},'本次关注'),el('span',{id:'monitor-selection-count'},`已选 ${state.selected.size} / ${MAX_SYMBOLS}`)),
      rows.length?selection:empty('还没有关注证券','按代码核验添加，或从已有复盘载入持仓与候选。'),
      rows.some(row=>row.origin==='review')?el('p',{class:'muted-text'},'已载入复盘中的证券供勾选；提及不代表买入或当前持仓。开始后以供应商报价再次核验。'):null,
      el('div',{class:'monitor-add-row'},field('按代码添加关注','',value=>addCode=value,{placeholder:'六位证券代码，或 sh / sz / bj 前缀'}),button('核验并添加',async()=>{
        const symbol=canonical(addCode);if(!symbol)throw new Error('请填写六位代码，或带 sh / sz / bj 前缀的代码。');
        await editConfiguration(async()=>{
          const result=await ctx.api('/api/monitor/watch',{method:'POST',body:{symbol}});
          if(result.watchlist)adopt(result);else if(result.items)state.snapshot={...state.snapshot,watchlist:result.items};
          else if(result.item){const rows=watchRows().filter(row=>row.origin==='watchlist'&&canonical(row.symbol)!==symbol);state.snapshot={...state.snapshot,watchlist:[...rows,result.item]};}
          if(state.selected.size<MAX_SYMBOLS)state.selected.add(symbol);else ctx.toast('关注已添加；本批已满 20 只，请手动调整选择。');
          ctx.toast('代码与名称已核验并加入关注。');
        });
      },'',true)),
      el('label',{class:'monitor-auto-choice'},el('input',{type:'checkbox','aria-label':'关键变化后自动生成建议',checked:state.autoAdvice,onchange:event=>{state.autoAdvice=event.target.checked;draw();}}),el('span',{},el('strong',{},'关键变化后自动生成建议'),el('small',{},'由服务端合并变化并控制间隔；报价刷新不会每次调用模型。'))),
      state.autoAdvice&&state.advisorStatus&&!hasConsent()?note(el('div',{},'尚未授权模型读取精选上下文。可以只看报价与事件；自动建议需要先完成用途授权。',button('前往建议页查看授权',()=>ctx.navigate('advice'),'ghost',true)),'warning'):null);
    lockConfiguration(configuration);
    return configuration;
  }
  async function loadReview() {
    if(!state.reviewId)throw new Error('先选择一份已有复盘。');
    const id=state.reviewId;
    await editConfiguration(async()=>{
      const review=await ctx.api(`/api/reviews/${encodeURIComponent(id)}`);
      if(state.reviewId!==id||(requestedReview&&requestedReview!==id))return;
      const mapped=new Map([...arr(review.monitor_targets),...arr(review.holdings),...arr(review.candidates)].map(row=>({...row,symbol:canonical(row.symbol),origin:'review'})).filter(row=>row.symbol).map(row=>[row.symbol,row]));
      const rows=[...mapped.values()];state.reviewInfo=review;
      const selected=new Set([...state.selected,...rows.map(row=>row.symbol)]);
      rows.forEach(row=>state.derived.set(row.symbol,row));
      if(selected.size<=MAX_SYMBOLS)state.selected=selected;
      ctx.toast(selected.size>MAX_SYMBOLS?`已载入 ${rows.length} 只备选；合计超过20只，请手动勾选本次关注。`:rows.length?'已从复盘载入证券，尚未开始盯盘。':'复盘原文已保存，目前没有可自动载入的明确代码；可查看待确认项或按代码添加。');
    });
  }
  async function applyRequestedReview() {
    if(!requestedReview||!activePage()||pageClosing)return;
    if(state.active||state.starting||state.startRequestPending||state.stopping||state.snapshot?.running){
      requestedReview='';ctx.toast('新复盘已保存。当前盯盘会话正在运行或切换，停止后可选择这份复盘载入证券。');return;
    }
    if(state.loading||state.editing||state.ideaSaving)return;
    const id=requestedReview;requestedReview='';state.reviewId=id;state.reviewInfo=null;
    try{await loadReview();}catch(error){ctx.toast(error.message,'error');}
  }
  function statusDetails() {
    const status=state.snapshot?.status;
    if(state.starting)return ['正在建立本页会话','amber'];
    if(state.stopping||state.startRequestPending&&!state.starting)return ['正在停止','amber'];
    if(state.editing)return ['正在更新关注配置','amber'];
    if(!state.active)return [state.pausedReason?'已暂停 · 需手动继续':'本页未开始','insufficient'];
    if(state.error)return ['连接异常 · 退避重试','amber'];
    if(state.snapshot?.polling_delayed)return ['更新延迟 · 等待恢复','amber'];
    const labels={closed:'休市 · 降频检查',market_closed:'休市 · 降频检查',waiting_for_page:'更新延迟 · 等待恢复',stale:'报价过期',unavailable:'报价不可用',error:'数据异常',degraded:'部分行情异常',partial:'部分行情可用',live:'正在检查报价',running:'正在检查报价',ok:'正在检查报价'};
    return [labels[status]||'正在检查报价',['closed','market_closed','waiting_for_page','stale','unavailable','error','degraded','partial'].includes(status)?'amber':'teal'];
  }
  function paintGlobal() {
    const host=document.querySelector('#monitor-global-status');if(!host||!ctx)return;
    const on=state.active||state.starting||state.startRequestPending||state.ideaSaving||state.stopping;host.hidden=!on;
    if(!on){host.replaceChildren();return;}
    const {el,button}=ctx;
    const label=state.stopping?'正在停止盯盘':state.starting?'正在启动盯盘':state.startRequestPending?'正在取消启动':state.ideaSaving?'正在保存买入逻辑':state.error||state.snapshot?.polling_delayed?'盯盘更新延迟':`盯盘中 · ${state.selected.size} 只`;
    const stop=button('停止',()=>leave('你已停止盯盘；需要时可手动继续。'),'ghost',true);
    stop.setAttribute('aria-label','停止后台盯盘');stop.disabled=state.stopping||state.startRequestPending&&!state.starting;
    host.replaceChildren(el('strong',{},label),el('span',{},visible()?'切换页面继续运行':'后台可能降频；返回时刷新'),...(!activePage()?[button('查看盯盘',()=>ctx.navigate('monitor'),'ghost',true)]:[]),stop);
  }
  function runtimeView() {
    const {el,tag,button,note}=ctx;
    const [label,style]=statusDetails();
    const start=button(state.active?'盯盘中':state.pausedReason?'继续盯盘':'开始盯盘',startMonitoring,'primary');start.id='monitor-start';
    start.disabled=state.loading||state.editing||state.ideaSaving||state.starting||state.startRequestPending||state.stopping||state.active||state.inflight||state.selected.size===0||state.selected.size>MAX_SYMBOLS;
    const stop=button('停止盯盘',()=>leave('你已停止盯盘；需要时可手动继续。'),'danger');stop.id='monitor-stop';stop.disabled=!state.active&&!state.starting&&!state.ideaSaving&&!state.snapshot?.running;
    const sound=button(state.sound?'静音':'开启声音',async()=>{state.sound=!state.sound;setSoundPreference();if(state.sound)await unlockAudio();paintRuntime();},'',true);
    const trial=button('试听提示音',async()=>{await unlockAudio();playSound(true);paintRuntime();},'',true);
    return el('div',{},el('div',{class:'monitor-runtime-bar'},el('div',{class:'monitor-runtime-meta'},tag(label,style),el('span',{},state.active?`下一批间隔约 ${number(state.nextPoll/1000,0)} 秒`:'约每 3 秒尝试一批报价；供应商不一定每次更新')),el('div',{class:'button-row'},start,stop)),el('div',{class:'monitor-sound-bar'},el('span',{},state.sound?(audioContext?.state==='running'?'关键变化提示音已开启':'提示音将在开始时启用'):'提示音已静音'),sound,trial,el('span',{class:'muted-text'},'切换页面或窗口继续；后台可能降频，关闭或刷新网页会停止。')),state.pausedReason&&!state.active?note(state.pausedReason,'muted'):null,state.error?note(state.error,'warning'):null,state.soundError?note(state.soundError,'warning'):null,state.snapshot?.warning?note(text(state.snapshot.warning),'warning'):null,!state.active&&state.snapshot?.running&&!state.localSession?note('服务上存在会话，本页没有自动接续；可以结束旧会话，或点击开始建立本页会话。','muted'):null);
  }
  function quoteView() {
    const {el,tag,empty}=ctx;
    const quotes=arr(state.snapshot?.quotes);
    if(!quotes.length)return empty('等待第一批报价','选择证券并点击开始后获取。未获取的行情不会被填成零。');
    const labels={live:'供应商近期报价',closed:'休市快照',stale:'已过期',unavailable:'不可用',manual:'人工记录',error:'数据异常',historical:'历史快照'};
    return el('div',{},el('div',{class:'monitor-quote-grid'},quotes.map(quote=>{
      const cached=quote.cached??quote.cache_hit;
      const change=quote.change_pct;
      const stamp=Date.parse(quote.market_time);const age=Date.now()-stamp;const fresh=Number.isFinite(stamp)&&age>=-2000&&age<=15000;
      const current=state.active&&!state.error&&!state.snapshot?.polling_delayed&&fresh;
      const label=quote.status==='live'&&!current?'保留的报价 · 请核对时间':labels[quote.status]||quote.status||'状态未提供';
      return el('article',{class:'monitor-quote','data-symbol':quote.symbol||''},el('div',{class:'monitor-quote-heading'},el('div',{},el('strong',{},quote.name||quote.symbol||'名称未提供'),el('small',{},quote.symbol||'')),tag(label,quote.status==='live'&&current?'teal':'amber')),el('div',{class:'monitor-price-row'},el('strong',{},number(quote.price,3)),el('span',{class:Number(change)>0?'positive':Number(change)<0?'negative':''},percent(change))),el('div',{class:'monitor-quote-times'},el('span',{},'供应商时间'),el('strong',{},time(quote.market_time)),el('span',{},'收到时间'),el('strong',{},time(quote.received_at))),el('div',{class:'monitor-quote-source'},el('span',{},quote.source||'来源未提供'),tag(cached===true?'缓存命中':cached===false?'未命中缓存':'缓存未标注')),quote.error||quote.warning?el('p',{class:'monitor-quote-warning'},text(quote.error||quote.warning)):null);
    })),el('p',{class:'monitor-quote-caption'},`${state.active&&!state.error?'最新一批':'最后保留的'}报价 · 服务检查时间 ${time(state.snapshot?.last_checked_at)}。请求频率不等于供应商更新频率。`));
  }
  function eventView() {
    const {el,tag,empty}=ctx;
    const events=arr(state.snapshot?.events).slice().sort((a,b)=>String(b.observed_at||'').localeCompare(String(a.observed_at||'')));
    if(!events.length)return empty('尚无关键变化记录','价格事件只提示复核原计划，不直接等于买入或卖出信号。');
    return el('div',{class:'monitor-events'},events.slice(0,80).map(event=>
      el('article',{class:'monitor-event','data-event-id':event.id},
        el('div',{class:'monitor-event-top'},tag(event.name||event.symbol||'证券'),el('time',{},time(event.observed_at))),
        el('h3',{},event.title||'价格变化'),el('p',{},event.message||''),
        el('details',{'data-event-id':event.id},el('summary',{},'观察数据'),
          el('div',{class:'monitor-event-details'},
            el('span',{class:'muted-text'},'价格观察 · 需要复核，并非交易指令'),
            el('pre',{class:'detail-json'},JSON.stringify(event.metrics||{},null,2)))))));
  }
  function modelStatusView() {
    const {el,tag,note}=ctx;
    const job=state.snapshot?.advisor_job;
    const pending=state.snapshot?.pending_reassessment;
    const pendingCount=Array.isArray(pending)?pending.length:typeof pending==='number'?pending:pending?1:0;
    const label={pending:'自动分析排队中',running:'模型正在复核',completed:'本次分析已保存',failed:'自动分析失败'};
    const older=job?.config_revision!=null&&job.config_revision!==state.snapshot?.config_revision;
    const stage=older?(['pending','running'].includes(job.status)?'新想法已保存，等待上一份分析结束后重新判断。':'新想法已保存，等待下一次复核。'):job?.stage;
    return el('div',{class:'monitor-model-status'},el('div',{class:'tag-row'},tag(state.autoAdvice?'自动建议已选':'自动建议关闭',state.autoAdvice?'teal':''),job?tag(older?'新逻辑等待复核':label[job.status]||job.status,job.status==='failed'&&!older?'red':'amber'):null),el('p',{},stage||'启动、修改逻辑或价格异动后复核；有当日逻辑时约每5分钟再检查，模型任务依次执行。'),pendingCount?el('p',{class:'muted-text'},`有新的逻辑或行情等待复核${Number(state.snapshot?.model_available_in_seconds)>0?`，约 ${number(state.snapshot.model_available_in_seconds,0)} 秒后可开始`:''}；需等待有效行情及当前任务结束。`):null,job?.error&&!older?note(text(job.error),'warning'):null);
  }
  function reportView(report) {
    const {el,tag,button,empty}=ctx;
    if(!report)return empty('还没有本次模型建议','报价与事件可以先看。模型结果完成后会显示其依据时间，不能用它替代刚更新的行情。');
    const labels={avoid:['暂不参与','stop'],wait:['先观察','wait'],consider:['条件合适可考虑','ready'],hold:['持有逻辑复核','teal'],reduce:['考虑减仓/退出','amber'],review:['需要复核','insufficient']};
    const evidence=arr(report.evidence);
    return el('div',{class:'monitor-report'},el('div',{class:'monitor-report-time'},el('strong',{},`建议依据截至 ${time(report.as_of||report.market?.as_of)}`),el('span',{},`生成于 ${time(report.created_at)}`),el('p',{},'报价刷新不会改写这份判断。行情或原计划变化后，需等待新的复核。')),report.title?el('h3',{},report.title):null,report.summary?el('p',{class:'monitor-report-summary'},text(report.summary)):null,arr(report.cards).slice(0,5).map((card,index)=>{
      const [label,style]=labels[card.verdict]||['需要复核','insufficient'];
      const cited=arr(card.evidence_ids).map(id=>evidence.find(item=>String(item.id)===String(id))).filter(Boolean);
      return el('article',{class:'monitor-advice'},el('div',{class:'tag-row'},el('span',{class:'monitor-advice-index'},String(index+1).padStart(2,'0')),tag(label,style)),el('h4',{},card.judgment||card.title),card.reason?el('p',{},card.reason):null,el('details',{},el('summary',{},cited.length?'条件与原文依据':'条件与行情 / 计划推断'),el('div',{class:'monitor-advice-expanded'},el('strong',{},'改变判断的条件'),el('p',{},text(card.condition)||'尚未单独说明，请核验本次信息缺口。'),cited.length?cited.map(item=>el('div',{class:'advisor-evidence'},el('span',{class:'muted-text'},[item.date,item.source].filter(Boolean).join(' · ')),el('strong',{},item.title||'历史原文'),el('blockquote',{},text(item.quote)),item.article_id?button('阅读原文',()=>ctx.articleDrawer(item.article_id,item.content_hash),'ghost',true):null)):el('p',{class:'muted-text'},'本条依据本次行情或原计划推断，没有引用历史原文。'))));
    }),arr(report.limitations).length?el('details',{class:'monitor-report-limits'},el('summary',{},'本次数据与判断限制'),el('ul',{},arr(report.limitations).map(item=>el('li',{},text(item))))):null);
  }
  function draw() {
    paintGlobal();
    if(!activePage())return;
    const {el,main,pageHeading,card,button}=ctx;
    state.renderedReport=null;
    const selectedNames=watchRows().filter(row=>state.selected.has(canonical(row.symbol))).map(row=>row.name||row.symbol);
    const configuration=el('details',{class:'monitor-config-details',open:!state.active},el('summary',{},`本次关注 ${state.selected.size} 只`,el('span',{},selectedNames.join(' · ')||'选择证券与关联复盘')),selectionView());
    main.replaceChildren(pageHeading('monitor','关注报价变化，结合原计划复核买入、卖出与持有。点击开始后跨页面继续；关闭网页或手动停止才结束。',[button('刷新状态',refreshState,'',true)]),card('盘中加入想法','写下这笔交易的理由，直接加入当前盯盘。无需新建复盘。',ideaView()),card('选择本次关注','最多20只；上方可随时加入或更新逻辑，取消勾选和删除需先停止。',configuration),el('section',{id:'monitor-runtime'}),el('div',{class:'monitor-dashboard'},card('行情观察','报价带有供应商时间、接收时间和缓存状态。',el('div',{id:'monitor-quotes'})),card('关键变化','软件观察参数产生的事件，不是已验证的交易规律。',el('div',{id:'monitor-events'}))),card('最新短建议','行情更新和模型判断是两条不同的时间线。',el('div',{},el('div',{id:'monitor-model-status'}),el('div',{id:'monitor-report'}))));
    paint();
  }
  function paintRuntime() {
    paintGlobal();
    if(!activePage())return;
    const node=document.querySelector('#monitor-runtime');if(node)node.replaceChildren(runtimeView());
  }
  function paint() {
    paintGlobal();
    if(!activePage())return;
    paintRuntime();
    const quotes=document.querySelector('#monitor-quotes');if(quotes)quotes.replaceChildren(quoteView());
    const events=document.querySelector('#monitor-events');
    if(events){const expanded=new Set([...events.querySelectorAll('details[open]')].map(node=>node.dataset.eventId));events.replaceChildren(eventView());events.querySelectorAll('details').forEach(node=>node.open=expanded.has(node.dataset.eventId));}
    const job=document.querySelector('#monitor-model-status');if(job)job.replaceChildren(modelStatusView());
    const report=currentReport();
    const signature=report?(report.id||JSON.stringify([report.as_of,report.created_at,report.cards])):'empty';
    if(state.renderedReport!==signature){const node=document.querySelector('#monitor-report');if(node)node.replaceChildren(reportView(report));state.renderedReport=signature;}
  }
  async function refreshState() {
    if(state.editing)return;
    const version=configVersion;const revision=snapshotRevision;const snapshot=await ctx.api('/api/monitor');
    if(version!==configVersion||revision!==snapshotRevision||state.editing)return;
    adopt(snapshot,{initial:true});state.error='';draw();
  }
  async function unlockAudio() {
    try{
      const Constructor=window.AudioContext||window.webkitAudioContext;
      if(!Constructor)throw new Error('当前浏览器不支持音频提示。');
      if(!audioContext||audioContext.state==='closed')audioContext=new Constructor();
      await audioContext.resume();
      if(audioContext.state!=='running')throw new Error('浏览器未允许声音播放，请点击“试听提示音”重试。');
      state.soundError='';return true;
    }catch(error){state.soundError=`声音未就绪：${error.message||'请检查浏览器声音权限。'} 网页提示仍会保留。`;return false;}
  }
  function playSound(force=false) {
    if(!force&&!state.sound)return;
    try{
      if(!audioContext||audioContext.state!=='running')throw new Error('声音已被浏览器暂停，请点击试听重新开启。');
      const at=audioContext.currentTime;
      [660,880].forEach((frequency,index)=>{
        const oscillator=audioContext.createOscillator();const gain=audioContext.createGain();
        oscillator.type='sine';oscillator.frequency.value=frequency;gain.gain.setValueAtTime(0,at+index*.14);gain.gain.linearRampToValueAtTime(.09,at+index*.14+.02);gain.gain.exponentialRampToValueAtTime(.001,at+index*.14+.15);
        oscillator.connect(gain);gain.connect(audioContext.destination);oscillator.onended=()=>{oscillator.disconnect();gain.disconnect();};oscillator.start(at+index*.14);oscillator.stop(at+index*.14+.16);
      });
      state.soundError='';
    }catch(error){state.soundError=`提示音播放失败：${error.message} 网页事件仍可查看。`;}
  }
  function notifyEvents(snapshot) {
    const events=arr(snapshot.events);const newIds=arr(snapshot.new_event_ids).filter(id=>!state.seen.has(id));
    newIds.forEach(id=>state.seen.add(id));
    while(state.seen.size>5000)state.seen.delete(state.seen.values().next().value);
    const fresh=newIds.map(id=>events.find(event=>event.id===id)).filter(Boolean);
    if(!fresh.length)return;
    state.newEventCount+=fresh.length;
    ctx.toast(`${fresh.length} 条新的价格变化，请结合原计划复核。`);
    if(fresh.some(event=>!['info','debug','low'].includes(event.severity)))playSound();
  }
  function currentReport() {
    const report=state.snapshot?.latest_report;if(!report)return null;
    const revision=report.monitor_config_revision;
    if((revision!=null||ideaRows().length)&&Number(revision??-1)!==Number(state.snapshot?.config_revision??0))return null;
    return report;
  }
  function notifyReport() {
    const report=currentReport();if(!report?.id||state.reportSeen.has(report.id))return;
    state.reportSeen.add(report.id);
    while(state.reportSeen.size>200)state.reportSeen.delete(state.reportSeen.values().next().value);
    // Reports without a tracked idea keep the existing price-only alert behavior.
    if(!ideaRows().some(item=>state.selected.has(item.symbol)&&chinaDay(item.updated_at)===chinaDay(Date.now())))return;
    const cards=arr(report.cards);if(!cards.length)return;
    const directions=state.reportDirection||new Map();
    const key=card=>arr(card.symbols).slice().sort().join(',')||'general';
    const changed=cards.find(card=>directions.get(key(card))!==(card.verdict||'review'));
    cards.forEach(card=>directions.set(key(card),card.verdict||'review'));state.reportDirection=directions;
    if(!changed)return;
    ctx.toast(`盯盘建议更新：${changed.judgment||changed.title||report.summary||'请查看本次判断'}`);
    playSound();
  }
  async function startMonitoring({fromIdea=false}={}) {
    if(state.loading||state.editing||state.ideaSaving||state.active||state.starting||state.startRequestPending||state.stopping||state.inflight)return;
    if(!state.selected.size||state.selected.size>MAX_SYMBOLS)throw new Error('请选择 1 至 20 只证券。');
    if(pageClosing||(!fromIdea&&(!visible()||!activePage())))return;
    const started=++epoch;state.starting=true;state.startRequestPending=true;state.reportDirection=null;state.error='';state.pausedReason='';clearTimeout(timer);
    // AudioContext is created by this explicit click, before any network wait.
    const soundReady=state.sound?unlockAudio():Promise.resolve(false);
    draw();
    try{
      await soundReady;
      if(started!==epoch||pageClosing)return;
      const result=await ctx.api('/api/monitor/start',{method:'POST',body:{symbols:[...state.selected],review_id:state.reviewId||undefined,auto_advice:state.autoAdvice}});
      if(!result.session_id)throw new Error('服务未返回盯盘会话，请重试。');
      if(started!==epoch||pageClosing){
        await ctx.api('/api/monitor/stop',{method:'POST',body:{session_id:result.session_id},keepalive:true});return;
      }
      adopt(result);state.localSession=result.session_id;state.active=result.running!==false;state.failures=0;state.starting=false;
      if(state.ideaDraft.symbol||state.ideaDraft.logic)state.ideaDraft.revision=Number(result.config_revision??0);
      arr(result.events).forEach(event=>{if(event.id)state.seen.add(event.id);});
      draw();if(state.active)schedule(state.nextPoll);
    }catch(error){if(started===epoch){state.error=error.message||'无法开始盯盘。';state.active=false;state.localSession=null;}}
    finally{state.startRequestPending=false;if(started===epoch)state.starting=false;draw();}
  }
  function schedule(delay) {
    clearTimeout(timer);if(!runnable())return;
    state.nextPoll=Math.max(MIN_POLL,Math.min(MAX_POLL,Number(delay)||MIN_POLL));
    timer=setTimeout(tick,state.nextPoll);
  }
  function requestRefresh() {
    if(!runnable())return;
    clearTimeout(timer);
    if(state.inflight){refreshOnFinish=true;return;}
    void tick();
  }
  async function tick() {
    if(!runnable()||state.inflight)return;
    const session=state.localSession;const current=epoch;state.inflight=true;
    let finishTick;tickFinished=new Promise(resolve=>finishTick=resolve);
    try{
      const result=await ctx.api('/api/monitor/tick',{method:'POST',body:{session_id:session}});
      if(current!==epoch||session!==state.localSession||!runnable())return;
      if(result.session_id!==session){
        ++epoch;clearTimeout(timer);state.active=false;state.localSession=null;
        state.pausedReason='服务端会话已变化，本页已暂停。请核对关注范围后手动继续。';
        state.error='这批响应不属于本页会话，未采用其报价、事件或建议。';draw();return;
      }
      if(adopt(result)===false){refreshOnFinish=true;return;}state.error='';state.failures=0;
      if(result.running===false){state.active=false;state.localSession=null;state.pausedReason='服务端会话已停止，请核对状态后手动继续。';draw();}
      else{notifyEvents(result);notifyReport();}
      paint();
    }catch(error){
      if(current===epoch&&session===state.localSession){
        if(error.status===409){++epoch;clearTimeout(timer);state.active=false;state.localSession=null;state.error='';state.pausedReason='盯盘会话已被新会话替代，本页已暂停。请核对后手动继续。';draw();}
        else{state.failures++;state.error=`本批报价未完成：${error.message}。保留最后快照并降低请求频率。`;state.nextPoll=Math.min(MAX_POLL,MIN_POLL*2**Math.min(state.failures,5));paint();}
      }
    }finally{
      state.inflight=false;
      finishTick();
      if(current===epoch&&runnable()){
        if(refreshOnFinish){refreshOnFinish=false;requestRefresh();}else schedule(state.nextPoll);
      }
      paintRuntime();
    }
  }
  async function leave(reason='你已停止盯盘；需要时可手动继续。') {
    ++epoch;clearTimeout(timer);refreshOnFinish=false;
    const session=state.localSession||(state.snapshot?.running?state.snapshot.session_id:null);
    const wasRunning=state.active||state.starting||state.ideaSaving;
    state.active=false;state.starting=false;state.localSession=null;
    if(wasRunning)state.pausedReason=reason;
    if(!session){paintRuntime();return;}
    state.stopping=true;paintRuntime();
    try{const result=await ctx.api('/api/monitor/stop',{method:'POST',body:{session_id:session},keepalive:true});if(result&&typeof result==='object')adopt(result);}
    catch(error){state.error=`本页已停止轮询，但停止会话的通知未确认：${error.message}`;}
    finally{state.stopping=false;paintGlobal();if(activePage()&&visible())draw();}
  }
  async function render(helpers) {
    ctx=helpers;state.loading=true;const version=configVersion;const revision=snapshotRevision;draw();
    const results=await Promise.allSettled([ctx.api('/api/monitor'),ctx.fetchReviews(),ctx.api('/api/advisor/status')]);
    if(results[0].status==='fulfilled'){if(version===configVersion&&revision===snapshotRevision&&!state.editing){adopt(results[0].value,{initial:true});state.error='';}}else state.error=results[0].reason.message||'盯盘状态暂不可用。';
    if(results[2].status==='fulfilled')state.advisorStatus=results[2].value;
    if(results[1].status==='rejected')ctx.toast('已有复盘暂时无法读取，仍可按代码选择关注。','error');
    state.loading=false;draw();requestRefresh();
    await applyRequestedReview();
  }
  document.addEventListener('visibilitychange',()=>{
    if(visible()){draw();requestRefresh();}else paintRuntime();
  });
  window.addEventListener('pagehide',()=>{pageClosing=true;if(state.active||state.starting||state.ideaSaving)void leave('页面已关闭或刷新，盯盘已停止。');});
  window.addEventListener('pageshow',()=>{pageClosing=false;paintRuntime();});
  window.StockMonitor={render,leave,pageChanged:paintGlobal,prepareReview:id=>{requestedReview=String(id||'');}};
})();
