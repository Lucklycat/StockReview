"""Save pasted review text independently of advice generation and identity lookup."""
from __future__ import annotations

import copy
from datetime import datetime,timedelta,timezone
import hashlib
import json
import re

from . import decisions,storage

CN=timezone(timedelta(hours=8))
CAPTURE_SOURCE='advisor_review'
CONFIRMED_IDENTITY_SOURCES=('local_watchlist','local_confirmed_identity',
    'review.holdings:人工确认身份','review.candidates:人工确认身份',
    'monitor.ideas:服务端核验身份','public_symbol_search:exact_unique',
    'public_symbol_search:仅短名称精确唯一匹配')


def normalize_text(value):
    if not isinstance(value,str) or len(value)>30000:
        raise ValueError('复盘正文须为不超过30000字的文字')
    text=value.replace('\r\n','\n').replace('\r','\n').strip()
    if not text:raise ValueError('请先粘贴复盘正文')
    return text


def content_hash(text,day):
    return hashlib.sha256((str(day)+'\n'+normalize_text(text)).encode('utf-8')).hexdigest()


def _source_text(review):
    return review.get('journal_text') or review.get('original_plan') or ''


def is_capture(review):
    return isinstance(review,dict) and isinstance(review.get('capture'),dict) and review['capture'].get('source')==CAPTURE_SOURCE


def _matching(review,text,day,digest):
    try:
        return (is_capture(review) and review['capture'].get('hash')==digest and review.get('date')==day
                and normalize_text(_source_text(review))==text)
    except ValueError:
        return False


def _local_identities(db_path=None):
    """Reuse confirmed local identities, never model suggestions or article text."""
    rows=[];seen=set()
    def add(row,require_source=False):
        if not isinstance(row,dict):return
        if require_source and not str(row.get('source','')).startswith(CONFIRMED_IDENTITY_SOURCES):return
        symbol=decisions.symbol(row.get('symbol'));name=row.get('name')
        if (not re.fullmatch(r'(sh|sz|bj)\d{6}',symbol) or not isinstance(name,str)
                or not name.strip() or name.strip()==symbol):return
        aliases=row.get('aliases',[])
        aliases=sorted(set(value.strip() for value in aliases if isinstance(value,str) and value.strip())) if isinstance(aliases,list) else []
        key=(symbol,name.strip(),tuple(aliases))
        if key in seen:return
        seen.add(key);rows.append({'symbol':symbol,'name':name.strip(),'aliases':aliases})
    for row in (storage.get_record('settings','watchlist',db_path) or {}).get('items',[]):add(row)
    with storage.connect(db_path) as db:
        # Read structured identity fields only, not private journals or model cards.
        reviews=db.execute("SELECT json_extract(data,'$.holdings') holdings,json_extract(data,'$.candidates') candidates,json_extract(data,'$.monitor_targets') targets FROM records WHERE kind='reviews'").fetchall()
        inputs=db.execute("SELECT json_extract(data,'$.entities') entities FROM records WHERE kind='advisor_inputs'").fetchall()
    for review in reviews:
        for key in ('holdings','candidates','targets'):
            values=json.loads(review[key]) if review[key] else []
            for row in values if isinstance(values,list) else []:add(row,require_source=key=='targets')
    for item in inputs:
        values=json.loads(item['entities']) if item['entities'] else []
        for row in values if isinstance(values,list) else []:add(row,require_source=True)
    return rows


def _extract(text,watchlist,resolve_names,extractor=None):
    if extractor is None:
        from .review_targets import extract_review_targets
        extractor=extract_review_targets
    # Capture and enrichment share a strictly local-only identity boundary.
    result=extractor(text,watchlist,resolve_names=False)
    if not isinstance(result,dict) or not isinstance(result.get('items'),list) or not isinstance(result.get('unresolved'),list):
        raise ValueError('证券提取结果格式错误')
    items=[];seen=set()
    for row in result['items']:
        if not isinstance(row,dict):raise ValueError('证券身份格式错误')
        symbol=decisions.symbol(row.get('symbol'))
        if not re.fullmatch(r'(sh|sz|bj)\d{6}',symbol):raise ValueError('证券代码格式错误')
        if symbol in seen:continue
        seen.add(symbol)
        item={key:row[key] for key in ('name','source','role','source_quote') if key in row}
        item['symbol']=symbol
        items.append(item)
    unresolved=list(dict.fromkeys(str(value) for value in result['unresolved']))
    status='error' if result.get('status')=='error' else 'partial' if unresolved else 'complete'
    return items,{'status':status,'unresolved':unresolved,'count':len(items),
                  'method':'local_identity_match','checked_at':storage.now()}


def capture_review(data,db_path=None,now=None,extractor=None):
    """Persist a local draft; repeated text/date captures reuse an unedited copy."""
    if not isinstance(data,dict):raise ValueError('复盘保存请求格式错误')
    text=normalize_text(data.get('journal_text'))
    parent=data.get('review_id') or ''
    if not isinstance(parent,str) or len(parent)>100:raise ValueError('原复盘编号格式错误')
    now=now or datetime.now(CN)
    if now.tzinfo is None:now=now.replace(tzinfo=CN)
    value=data.get('as_of')
    if value not in (None,''):
        if not isinstance(value,str):raise ValueError('复盘时点格式错误')
        try:point=datetime.fromisoformat(value.replace('Z','+00:00'))
        except ValueError as exc:raise ValueError('请填写有效的复盘时点') from exc
        if point.tzinfo is None:point=point.replace(tzinfo=CN)
        if point>now+timedelta(seconds=60):raise ValueError('不能使用未来复盘时点')
        day=point.astimezone(CN).date().isoformat();date_source='as_of'
    else:
        day=now.astimezone(CN).date().isoformat();date_source='submitted'
    if parent:
        previous=storage.get_record('reviews',parent,db_path)
        if previous is None:raise ValueError('选择的原复盘不存在')
        try:unchanged=normalize_text(_source_text(previous))==text
        except ValueError:unchanged=False
        if unchanged:return {'review':previous,'reused':True}
    digest=content_hash(text,day)
    # Editing a capture keeps its record ID, so the current hash may no longer
    # match the ID's original suffix. Still reuse only an exact current body.
    with storage.connect(db_path) as db:
        matches=db.execute("SELECT data FROM records WHERE kind='reviews' AND json_extract(data,'$.capture.hash')=? ORDER BY updated_at DESC,rowid DESC",(digest,)).fetchall()
    for row in matches:
        existing=json.loads(row['data'])
        if _matching(existing,text,day,digest):return {'review':existing,'reused':True}
    base='review_capture_'+digest[:24]
    # A deterministic identity and expected_version=0 make concurrent retries
    # converge. A manually edited prior capture is retained under its old ID.
    prepared=None
    for suffix in range(1000):
        identifier=base+(f'_{suffix}' if suffix else '')
        existing=storage.get_record('reviews',identifier,db_path)
        if existing:
            if _matching(existing,text,day,digest):return {'review':existing,'reused':True}
            continue
        if prepared is None:
            watchlist=_local_identities(db_path)
            try:targets,extraction=_extract(text,watchlist,False,extractor)
            except Exception as exc:
                targets=[];extraction={'status':'error','unresolved':[],'count':0,
                    'checked_at':storage.now(),'error':str(exc)[:240]}
            prepared={'date':day,'phase':'盘前','journal_text':text,'original_plan':'','mood':'',
                'day_pnl_pct':None,'market':{'regime':'未知','breadth':'未知','notes':''},
                'holdings':[],'candidates':[],'analysis':None,'checkpoints':[],'outcome':None,
                'status':'draft','monitor_targets':targets,'monitor_extraction':extraction,
                'capture':{'source':CAPTURE_SOURCE,'hash':digest,'captured_at':storage.now(),
                           'parent_review_id':parent or None,'date_source':date_source}}
            prepared=decisions.validate_review(prepared)
        try:
            stored=storage.put_record('reviews',identifier,prepared,db_path,expected_version=0)
            return {'review':stored,'reused':False}
        except storage.ConflictError:
            existing=storage.get_record('reviews',identifier,db_path)
            if _matching(existing,text,day,digest):return {'review':existing,'reused':True}
    raise storage.ConflictError('相同复盘已有多次编辑，请重新读取保存记录')


def refresh_capture_after_edit(previous,updated,db_path=None,extractor=None):
    """Refresh local identity facts when an existing capture's source changes."""
    if not is_capture(previous):return updated
    if (previous.get('journal_text')==updated.get('journal_text') and previous.get('date')==updated.get('date')):
        return updated
    result=copy.deepcopy(updated)
    body=updated.get('journal_text','')
    text=body.replace('\r\n','\n').replace('\r','\n').strip() if isinstance(body,str) else str(body)
    digest=hashlib.sha256((str(updated.get('date'))+'\n'+text).encode('utf-8')).hexdigest()
    metadata=copy.deepcopy(previous['capture'])
    metadata.update(hash=digest,edited_at=storage.now())
    result['capture']=metadata
    watchlist=_local_identities(db_path)
    try:
        targets,extraction=_extract(normalize_text(body),watchlist,False,extractor)
    except Exception as exc:
        targets=[];extraction={'status':'error','unresolved':[],'count':0,
            'checked_at':storage.now(),'error':str(exc)[:240]}
    result['monitor_targets']=targets;result['monitor_extraction']=extraction
    return result


def enrich_capture(review,db_path=None,extractor=None):
    """Resolve identities for this immutable job snapshot; CAS protects edits."""
    if not is_capture(review):return review
    text=normalize_text(_source_text(review));digest=content_hash(text,review.get('date'))
    if review['capture'].get('hash')!=digest:return review
    expected=review.get('version')
    if isinstance(expected,bool) or not isinstance(expected,int):return review
    updated=copy.deepcopy(review)
    watchlist=_local_identities(db_path)
    try:
        targets,extraction=_extract(text,watchlist,False,extractor)
    except Exception as exc:
        targets=copy.deepcopy(review.get('monitor_targets',[]))
        extraction={'status':'error','unresolved':list(review.get('monitor_extraction',{}).get('unresolved',[])),
            'count':len(targets),'checked_at':storage.now(),'error':str(exc)[:240]}
    updated['monitor_targets']=targets;updated['monitor_extraction']=extraction
    current=storage.get_record('reviews',review['id'],db_path)
    if (not current or current.get('version')!=expected or not _matching(current,text,review.get('date'),digest)):
        return updated
    try:return storage.put_record('reviews',review['id'],updated,db_path,expected_version=expected)
    except storage.ConflictError:return updated
