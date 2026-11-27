"""Auditable conditional checks, not a return prediction model or order executor."""
from datetime import datetime, timezone, timedelta
import math
import re
from . import storage

CN_TZ = timezone(timedelta(hours=8))
LABELS = {'ready':'符合条件，可考虑参与','wait':'等待条件','stop':'本次不参与','insufficient':'信息不足'}


def number(value):
    if value is None or value == '' or isinstance(value,bool): return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError): return None


def symbol(value):
    value = str(value or '').strip().lower()
    if re.fullmatch(r'(sh|sz|bj)\d{6}', value): return value
    if re.fullmatch(r'\d{6}',value):
        return ('bj' if value.startswith(('4','8','92')) else 'sh' if value.startswith(('5','6','9')) else 'sz')+value
    return value


def parse_time(value):
    try:
        text = str(value).strip()
        dt = datetime.fromisoformat(text.replace('Z','+00:00'))
        return dt.replace(tzinfo=CN_TZ) if dt.tzinfo is None else dt
    except (ValueError,TypeError): return None


def validate_review(data):
    if not isinstance(data,dict): raise ValueError('复盘内容格式错误')
    result = dict(data)
    try: datetime.strptime(str(result.get('date','')), '%Y-%m-%d')
    except ValueError: raise ValueError('请填写有效复盘日期 YYYY-MM-DD')
    result.setdefault('phase','盘前')
    if result['phase'] not in ('盘前','盘中','盘后'): raise ValueError('复盘阶段不正确')
    for field in ('journal_text','original_plan'):
        if len(str(result.get(field,''))) > 150000: raise ValueError('单次复盘文字过长')
    for key in ('holdings','candidates'):
        if not isinstance(result.get(key,[]),list): raise ValueError(key+' 必须为列表')
        if len(result.get(key,[]))>100: raise ValueError('单次最多保存100个标的')
        cleaned=[]; seen=set()
        for row in result.get(key,[]):
            if not isinstance(row,dict): raise ValueError('标的格式错误')
            row=dict(row); row['symbol']=symbol(row.get('symbol'))
            if not re.fullmatch(r'(sh|sz|bj)\d{6}', row['symbol']): raise ValueError('股票代码应为6位数字或sh/sz/bj加6位数字')
            if row['symbol'] in seen: raise ValueError('同一个列表里不能重复添加 '+row['symbol'])
            seen.add(row['symbol'])
            for flag in ('entry_met','invalidation_met'):
                value=row.get(flag)
                if value is not None and not isinstance(value,bool): raise ValueError('条件确认只能为是、否或未确认')
            for field in ('weight_pct','planned_weight_pct','entry_low','entry_high'):
                if field in row and row[field] not in ('',None):
                    val=number(row[field])
                    if val is None or val<0 or ('pct' in field and val>100): raise ValueError(field+' 数值不正确')
                    row[field]=val
            low,high=number(row.get('entry_low')),number(row.get('entry_high'))
            if low is not None and high is not None and low>high: raise ValueError('价格范围下限不能高于上限')
            cleaned.append(row)
        result[key]=cleaned
    if sum(number(x.get('weight_pct')) or 0 for x in result.get('holdings',[]))>100.00001:
        raise ValueError('现有持仓比例合计不能超过100%')
    if not isinstance(result.get('market',{}),dict): raise ValueError('市场环境格式错误')
    for field in ('day_pnl_pct',):
        if result.get(field) not in ('',None) and number(result[field]) is None: raise ValueError('今日账户涨跌幅应为数字')
    return result


def invalidate_changed_conditions(review, previous=None):
    """A new/changed trigger cannot inherit a confirmation of an earlier plan.

    Run after validation/canonicalization. This is enforced on the server even
    when an update explicitly submits old flags and timestamps in its payload.
    Unrelated notes, rationale and sizing edits retain the existing observation.
    """
    prior={symbol(c.get('symbol')):c for c in (previous or {}).get('candidates',[])}
    result=dict(review)
    result['candidates']=[]
    for candidate in review.get('candidates',[]):
        candidate=dict(candidate)
        old=prior.get(candidate['symbol'])
        changed=old is None
        if old is not None:
            changed=any(str(old.get(k) or '').strip()!=str(candidate.get(k) or '').strip()
                        for k in ('entry_trigger','invalidation'))
            changed=changed or any(number(old.get(k))!=number(candidate.get(k))
                                   for k in ('entry_low','entry_high'))
        if changed:
            candidate.update(entry_met=None,invalidation_met=None,observation_time='',observation_note='')
        else:
            # A regular plan PUT cannot refresh/replay condition confirmations.
            # Only an explicit checkpoint records a new observation.
            for field in ('entry_met','invalidation_met','observation_time'):
                candidate[field]=old.get(field,'' if field=='observation_time' else None)
        result['candidates'].append(candidate)
    return result


def match_rules(candidate, review, rules):
    haystack=' '.join(str(candidate.get(k,'')) for k in ('name','sector','thesis','setup','entry_trigger','invalidation','exit_plan'))
    haystack+=' '+str(review.get('mood',''))+' '+str(review.get('market',{}).get('regime',''))
    generic=('交易计划','退出','纪律','风险','执行','止损','反例','条件')
    results=[]
    for rule in rules:
        if rule.get('status') in ('archived','paused'): continue
        words=rule.get('keywords',[])
        if not words:
            words=[w for w in re.split(r'[\s，、,；;：:/]+',rule.get('theme','')+' '+rule.get('title','')) if 1<len(w)<15]
        matched=[w for w in words if w and str(w) in haystack]
        general=rule.get('level')=='道' or any(w in rule.get('title','') for w in generic)
        if matched or general:
            results.append((len(matched)*3+(1 if rule.get('status')=='active' else 0),rule,matched))
    results.sort(key=lambda row:row[0],reverse=True)
    return [{'id':r.get('id'),'title':r.get('title'),'version':r.get('version'),
             'status':r.get('status'),'level':r.get('level'),'theme':r.get('theme'),
             'matched_terms':terms,'actions':r.get('actions',[]),'limitations':r.get('limitations',''),
             'evidence':r.get('evidence',[])[:4],
             'match_note':'关键词/主题召回，须核验原文适用条件；并非已验证的相同行情'} for _,r,terms in results[:5]]


def analyze(review, profile, rules, quotes=None, case_search=None, now=None):
    now=now or datetime.now(timezone.utc)
    quotes=quotes or []
    quote_map={symbol(q.get('symbol')):q for q in quotes}
    holdings=review.get('holdings',[])
    candidates=review.get('candidates',[])
    market=review.get('market',{})
    global_missing=[]; checks=[]
    def check(level,title,detail): checks.append({'level':level,'title':title,'detail':detail})
    limit_positions=number(profile.get('max_positions'))
    limit_exposure=number(profile.get('max_exposure_pct'))
    limit_loss=number(profile.get('max_daily_loss_pct'))
    day_pnl=number(review.get('day_pnl_pct'))
    existing_weights=[number(h.get('weight_pct')) for h in holdings]
    exposure=sum(x or 0 for x in existing_weights)
    if any(x is None for x in existing_weights): global_missing.append('现有持仓比例未填完整')
    if limit_positions is None: global_missing.append('尚未设置最大持仓数量')
    if limit_exposure is None: global_missing.append('尚未设置最高总仓位')
    if limit_loss is None: global_missing.append('尚未设置当日亏损停止开仓边界')
    if limit_loss is not None and day_pnl is None: global_missing.append('尚未填写今日账户涨跌幅，无法检查日亏损边界')
    hard_loss=limit_loss is not None and day_pnl is not None and day_pnl<=-limit_loss
    if hard_loss: check('stop','触及你设定的日亏损边界','停止新增开仓；不能以题材或历史案例绕过既定风险边界。')
    emotion=review.get('mood','平稳')
    if emotion in ('踏空着急','急于回本','疲惫'):
        check('warning','先核对交易动机','你记录的状态是“'+emotion+'”。逐笔检查是否为缓解情绪而开仓；这不是对你心理状态的自动诊断。')
    if market.get('regime','未知')=='未知':
        global_missing.append('尚未描述当前市场环境')
    if not review.get('journal_text','').strip():
        check('warning','复盘正文为空','可以保存计划，但无法检索当日复盘中的其他背景。')
    if not any(r.get('status')=='active' for r in rules):
        check('info','经验库仍以候选为主','历史经验作为有出处的提醒。请逐条查看正反例后决定是否启用；启用不代表获得统计优势。')
    planned_weights=[number(c.get('planned_weight_pct')) for c in candidates]
    aggregate=exposure+sum(x or 0 for x in planned_weights)
    aggregate_excess=limit_exposure is not None and aggregate>limit_exposure
    if aggregate_excess:
        check('warning','候选全部成交将超过仓位上限',f'现有与全部候选合计 {aggregate:g}%，上限 {limit_exposure:g}%。请先指定取舍或减少计划仓位。')
    position_symbols={h['symbol'] for h in holdings}
    prospective=len(position_symbols|{c['symbol'] for c in candidates})
    aggregate_positions=limit_positions is not None and prospective>limit_positions
    if aggregate_positions:
        check('warning','候选全部成交将超过持仓数量上限',f'全部执行后共 {prospective} 个标的，上限 {int(limit_positions)} 个。请明确优先级，不能把每只单独通过理解成全部可买。')
    assessments=[]; seen_cases={}; max_age=number(profile.get('observation_max_age_minutes')) or 30
    local_now=now.astimezone(CN_TZ)
    minute=local_now.hour*60+local_now.minute
    session_open=local_now.weekday()<5 and (9*60+25<=minute<=11*60+30 or 13*60<=minute<=15*60)
    for c in candidates:
        missing=list(global_missing); reasons=[]; stop=[]; waiting=[]
        if review.get('date') != now.astimezone(CN_TZ).date().isoformat():
            waiting.append('该计划不属于今天的交易日；只能作为预案或历史核对，执行前需更新日期与观察')
        if not session_open:
            waiting.append('当前不在常规A股交易时段，本次结果仅用于预案；开盘后重新核验（未接入节假日日历）')
        sym=c['symbol']; q=quote_map.get(sym)
        required={'sector':'板块','thesis':'买入逻辑','setup':'交易方式','entry_trigger':'入场触发条件','invalidation':'取消/失效条件','exit_plan':'退出计划','horizon':'预期持有周期'}
        for field,label in required.items():
            if not str(c.get(field,'')).strip(): missing.append('缺少'+label)
        weight=number(c.get('planned_weight_pct'))
        if weight is None or weight<=0: missing.append('缺少有效的计划仓位比例')
        if hard_loss: stop.append('今日亏损已触及你设定的停止开仓边界')
        if limit_positions is not None and sym not in position_symbols and len(position_symbols)>=limit_positions:
            stop.append('现有持仓数量已达到上限')
        if limit_exposure is not None and weight is not None and exposure+weight>limit_exposure:
            stop.append('这笔开仓后将超过你设定的总仓位上限')
        if c.get('invalidation_met') is True: stop.append('你已确认取消/失效条件触发')
        if c.get('invalidation_met') is not True and c.get('invalidation_met') is not False:
            missing.append('尚未核验失效条件是否触发')
        if c.get('entry_met') is not True:
            waiting.append('入场条件未确认触发' if c.get('entry_met') is None else '你确认入场条件目前尚未满足')
        timestamp=parse_time(c.get('observation_time'))
        if c.get('entry_met') is not None or c.get('invalidation_met') is not None:
            if not timestamp: missing.append('条件核验缺少时间戳')
            else:
                age=(now-timestamp).total_seconds()/60
                if age< -2: missing.append('条件核验时间在未来，请校正')
                elif age>max_age: waiting.append(f'上次条件核验已超过 {max_age:g} 分钟，需重新核验')
                if timestamp.astimezone(CN_TZ).date()!=now.astimezone(CN_TZ).date():
                    waiting.append('历史日期的条件确认不能直接用于今天的开仓')
        if c.get('entry_met') is True and not str(c.get('observation_note','')).strip():
            missing.append('请记录触发条件已满足的具体观察证据')
        if aggregate_excess or aggregate_positions: waiting.append('先处理多个候选同时成交的组合约束')
        if emotion in ('踏空着急','急于回本','疲惫') and c.get('entry_met') is not True:
            waiting.append('当前情绪下，先完成条件核验再决定，避免临时找理由下单')
        text=' '.join(str(c.get(k,'')) for k in ('setup','thesis','entry_trigger'))
        if market.get('regime')=='退潮' and any(w in text for w in ('打板','追涨','追高','接力')):
            reasons.append('退潮判断与追随型买点存在张力，需补充板块持续性、个股相对强度和退出可执行性；仅凭环境标签无法判定胜负')
        if any(w in text for w in ('防守','避险','逆指数')):
            reasons.append('防守题材标签不等于个股不会下跌，应核验板块和个股的实际表现')
        if any(w in text for w in ('季节','月份','春节','春季','夏季','冬季','秋季','年报','中报')):
            reasons.append('季节/事件因素仅作待验证线索，请检查是否已提前计价及跨年反例')
        if sym in position_symbols: reasons.append('这是已有持仓的追加交易，应按追加后的总风险判断')
        same_sector=[h for h in holdings if h.get('sector') and h.get('sector')==c.get('sector')]
        if same_sector: reasons.append('已有同板块持仓，需同时考虑相关风险和资金占用')
        low,high=number(c.get('entry_low')),number(c.get('entry_high'))
        if low is not None or high is not None:
            price=number(q.get('price')) if q else None
            qt=parse_time(q.get('market_time')) if q else None
            fresh=q and q.get('status')=='live'
            if q and q.get('status')=='manual' and qt:
                fresh=0<=(now-qt).total_seconds()<=max_age*60
            if price is None or not fresh:
                missing.append('价格区间检查缺少可用的当前报价；可在设置中补充带时间的手工报价')
            elif low is not None and price<low or high is not None and price>high:
                waiting.append('当前报价已在原计划买入区间之外，需重新评估买点')
            else: reasons.append('当前报价在你填写的计划价格区间内；不等于其他条件均已满足')
        if not q: reasons.append('未附报价；本次只核对你记录的条件，不独立验证行情事实')
        elif q.get('status') not in ('live','manual'): reasons.append('附带报价为休市、过期或不可用状态，不据此确认当前买点')
        matched=match_rules(c,review,rules)
        case_items=[]
        if case_search:
            query=' '.join(filter(None,[c.get('setup'),c.get('sector'),market.get('regime')]))
            try: case_items=case_search(q=query,limit=4).get('items',[])
            except Exception: missing.append('历史案例检索暂不可用')
        for case in case_items: seen_cases[case.get('id',str(case))]=case
        status='stop' if stop else 'insufficient' if missing else 'wait' if waiting else 'ready'
        if status=='ready':
            reasons.insert(0,'根据你提供的条件和当前风险设置，未发现尚未满足的必填条件；这是执行一致性检查，不证明交易有正收益优势')
        assessments.append({'symbol':sym,'name':c.get('name',sym),'status':status,'label':LABELS[status],
                            'reasons':stop+waiting+reasons,'missing':list(dict.fromkeys(missing)),
                            'entry_trigger':c.get('entry_trigger',''),'invalidation':c.get('invalidation',''),
                            'exit_plan':c.get('exit_plan',''),'matched_rules':matched,'cases':case_items,
                            'quote':q,'observation_time':c.get('observation_time')})
    if not candidates:
        overall='insufficient' if global_missing else 'wait'
        summary='尚未添加候选股票。可以记录不交易的原因；不交易计划也纳入后续复盘。'
    else:
        statuses=[a['status'] for a in assessments]
        overall='stop' if hard_loss or all(s=='stop' for s in statuses) else 'ready' if 'ready' in statuses else 'insufficient' if 'insufficient' in statuses else 'wait'
        counts={s:statuses.count(s) for s in LABELS}
        summary=' / '.join(f'{LABELS[s]} {n} 只' for s,n in counts.items() if n)
    return {'id':storage.new_id('analysis_'),'created_at':now.isoformat(),'overall':overall,
            'status_label':LABELS[overall],'summary':summary,'checks':checks,'assessments':assessments,
            'similar_cases':list(seen_cases.values())[:8],
            'rule_versions':[{'id':r['id'],'version':r.get('version'),'status':r.get('status')} for r in rules if r.get('status') not in ('paused','archived')],
            'market_snapshot':quotes,'missing':list(dict.fromkeys(global_missing)),'mode':'规则核对',
            'limitations':['结果由明确条件核对和主题检索生成，没有调用预测模型，也没有计算开仓胜率。',
                           '历史日期的复盘按当前经验版本回看，并非无未来信息的策略回测；只能用于过程复核。',
                           '主题相似不代表市场机制相同；请同时阅读反例、日期、交易制度和原文上下文。',
                           '未设置或无法核验的条件保留为未知，不将作者观点或事后解释当作已证实规律。',
                           '行情快照与人工观察均有时间边界；次日或盘中信息变化后必须重新核验。']}


def analytics(reviews):
    counts={'reviews':len(reviews),'analyzed':0,'outcomes':0,'adherent':0,'deviated':0,'no_trade':0}
    decisions={key:0 for key in LABELS}; pnl=[]; weekly={}
    for review in reviews:
        analysis=review.get('analysis')
        if analysis:
            counts['analyzed']+=1
            for a in analysis.get('assessments',[]):
                if a.get('status') in decisions: decisions[a['status']]+=1
        outcome=review.get('outcome')
        if not outcome: continue
        counts['outcomes']+=1
        label=outcome.get('adherence')
        key={'按计划':'adherent','偏离计划':'deviated','未交易':'no_trade'}.get(label)
        if key: counts[key]+=1
        val=number(outcome.get('realized_pnl'))
        if val is not None: pnl.append(val)
        try:
            d=datetime.strptime(review['date'],'%Y-%m-%d').date()
            week=str(d-timedelta(days=d.weekday()))
            row=weekly.setdefault(week,{'week':week,'outcomes':0,'adherent':0,'deviated':0,'no_trade':0})
            row['outcomes']+=1
            if key: row[key]+=1
        except (ValueError,KeyError): pass
    return {'counts':counts,'decision_counts':decisions,'realized_pnl':{'sum':round(sum(pnl),2) if pnl else None,'samples':len(pnl)},
            'weekly':sorted(weekly.values(),key=lambda x:x['week'],reverse=True),'rule_feedback':[],
            'limitations':['盈亏仅汇总你录入的已实现净盈亏，未填项不会当作0；不计算不完整样本的胜率。',
                           '审核状态不等于真实交易结果。请同时检查合理放弃、漏判机会和执行偏差。',
                           '没有事前固定候选、持有窗口及成交约束时，不能用事后涨幅榜评价踏空。']}
