# StockReview implementation contract

Local-only Python 3.12 standard-library HTTP server and SQLite, vanilla JS/CSS frontend. BeautifulSoup for importing existing HTML/Markdown. Bind 127.0.0.1 only; no order placement. Data and raw articles stay local and are ignored by Git. Chinese UI. First use should work without any LLM API key. Explain deterministic checks honestly, never imply generated predictive probabilities.

## Modules and ownership
- Root: stockreview/storage.py, config.py, decisions.py, server.py, run.py, launcher, integration, docs.
- Knowledge agent: stockreview/knowledge.py, seed_rules.py, tests/test_knowledge.py. Imports/indexes corpus; candidates and evidence retrieval.
- UI agent: web/index.html, web/app.js, web/styles.css. No other files.
- Data agent: stockreview/market.py, research.py, tests/test_market.py, tests/test_research.py.

## Shared storage
`stockreview.storage.connect(db_path=None)` returns sqlite3 connection with Row factory. `storage.initialize(db_path=None)` initializes app and calls knowledge initialization from root. Optional db_path used in tests. `storage.get_record(kind,id,db_path=None)`, `list_records(kind,db_path=None)`, `put_record(kind,id,data,db_path=None,expected_version=None)` store JSON plus version/time; return object with id/version/updated_at. `storage.add_event(kind,entity_id,data,db_path=None)`, `events(kind=None,entity_id=None,db_path=None)` append audit records. Database default data/stockreview.db. Do not call recursive initialize from connect.

## API envelope
Successful responses are direct JSON, errors `{error,detail}`. Mutations JSON. Same-origin local session token fetched from bootstrap and sent `X-StockReview-Token`; server validates Host, Origin and token for writes. UI uses fetch wrapper. All user content escaped/textContent. No arbitrary HTML injection.

GET /api/bootstrap => {app:{name,version,mode},token,stats,profile,watchlist,reviews,rules,import_job,sources,readiness}
GET /api/library?q=&source=&year=&page=1&limit=20 => {items,total,page,facets}; article items {id,title,source,published_at,event_date,excerpt,image_count,path}
GET /api/articles/:id => article with body and images [{url,caption}], metadata. Local image URLs served through bounded article image endpoint.
GET /api/rules => {items}; POST /api/rules creates; PUT /api/rules/:id updates with expected_version. GET /api/rules/:id/history => {items}. Rule fields {id,title,level:'道'|'法'|'术',theme,status:'candidate'|'active'|'paused'|'archived',description,conditions:[str],invalidations:[str],actions:[str],limitations,evidence:[{article_id,quote,role:'support'|'counter'|'context'}],version,review_note}. Seed rules are candidates, not statistically proven.
GET /api/cases?q=&theme=&limit=20 => {items}; cases {id,article_id,title,date,source,theme,excerpt,kind,limitations}.
POST /api/import/start {paths?:[str]} => job {id,status,processed,total,errors}; GET /api/jobs/:id => job. Defaults are user-provided two source directories. POST /api/settings/sources {paths:[str]} saves local roots, importer only reads configured existing directories.
GET/PUT /api/settings/profile => {max_positions:null,max_exposure_pct:null,max_daily_loss_pct:null,monitoring:'continuous',preferred_horizon:'短线',notes:''}; limits are user-defined, never invented. GET/PUT /api/watchlist => {items:[{symbol,name,sector}]}

GET /api/market?symbols=sh000001,sz399006 => {quotes:[{symbol,name,price,prev_close,change_pct,volume,amount,market_time,received_at,source,status,error}],errors:[],status}; unavailable values null, historical data explicitly dated, never synthesize prices. POST /api/market/manual {symbol,name,price,prev_close,market_time,note} => quote. GET /api/market/history?symbol=&limit=120 => {symbol,bars:[{date,open,close,high,low,volume}],source,status,error}.

GET /api/reviews => {items}; POST /api/reviews => review; GET /api/reviews/:id => full; PUT /api/reviews/:id => edited revision.
Review {id,date,phase:'盘前'|'盘中'|'盘后',journal_text,original_plan,mood:'平稳'|'踏空着急'|'急于回本'|'疲惫'|'其他',market:{regime:'未知'|'趋势上行'|'震荡'|'分歧'|'退潮'|'修复',breadth:'未知'|'改善'|'恶化'|'分化',notes},holdings:[{symbol,name,sector,weight_pct}],candidates:[{symbol,name,sector,thesis,setup,entry_trigger,invalidation,exit_plan,horizon,planned_weight_pct,entry_met:null|bool,invalidation_met:null|bool,observation_time,observation_note}],analysis:null,checkpoints:[],outcome:null,version}.
POST /api/reviews/:id/analyze {use_quotes:false} => analysis {id,created_at,overall,status_label,summary,checks:[{level,title,detail}],assessments:[{symbol,name,status:'ready'|'wait'|'stop'|'insufficient',label,reasons:[str],missing:[str],entry_trigger,invalidation,exit_plan,matched_rules:[{id,title,version}],cases:[case]}],similar_cases:[],rule_versions:[],market_snapshot:[],missing:[],mode:'规则核对',limitations:[]}. Saves immutable input+output event and analysis on review. Original plan never silently changed. No ready if trigger unknown or evidence stale or required profile/risk missing.
POST /api/reviews/:id/checkpoint {expected_version,phase,observations:[{symbol,entry_met,invalidation_met,observation_time,observation_note}],new_information,mood?} => updated review; requires the displayed plan version, rejects missing/stale versions with 409, keeps timestamped log, updates current candidate observations, invalidation takes precedence. Changes to symbol, trigger, invalidation or price bounds clear prior confirmations; ordinary plan edits cannot refresh observations. GET /api/reviews/:id/history => {items}.
POST /api/reviews/:id/outcome {adherence:'按计划'|'偏离计划'|'未交易',notes,reason,realized_pnl:null|number,missed_opportunity_note,actions:[{symbol,action,price,quantity,fees,time}]} => review; result separate from process.
GET /api/analytics => {counts:{reviews,analyzed,outcomes,adherent,deviated,no_trade},decision_counts,realized_pnl:{sum,samples},weekly:[],rule_feedback:[],limitations:[]}. No fabricated win rates.
GET /api/research/studies => {items}; POST /api/research/studies => study; PUT /api/research/studies/:id => study. Study {id,title,sector,window,hypothesis,benchmark,holding_days,status:'draft'|'frozen'|'observing'|'archived',observations:[{year,period,sector_return_pct,benchmark_return_pct,cost_pct,tradable,notes}],notes}. POST /api/research/studies/:id/analyze => summary with count,independent_years,positive_excess,mean_excess_pct,median_excess_pct,limitations and per-row excess. Do not claim predictive edge. Freezing captures immutable study definition; material changes produce a new version.
GET /api/export?kind=reviews|rules|research => JSON attachment with local data.

## UI expectations
Chinese, calm professional trading desk, light neutral/offwhite background with dark ink, teal accent and amber caution. Sidebar and responsive mobile navigation. Useful empty states and first-run readiness checklist. Pages 工作台 (save journal + candidate editor + analysis + live quotes), 盘中核验 (select review, confirm/cancel conditions, log new info), 经验与原文 (search + filters + rule editing + citation drawers), 复盘与统计 (outcomes + process stats), 研究与设置 (seasonal studies + manual market data + profile + import progress + export). Candidate/holding editors support multiple rows; never hide missing data. Buttons have busy/error/success states. Save state on navigation via session storage; no misleading demo financial data.

## Acceptance
Import all provided source articles with incremental updates and coverage/error report, searchable evidence and candidate extraction; initial curated framework with explicit unverified status; daily review and intraday checks with persisted audit; outcomes and rule versions; seasonality evidence calculator and manual data; Tencent quote/history adapter failing to explicit null; meaningful unit + HTTP integration tests and real browser smoke; Windows launch + README; push code to user repository main, excluding personal corpus and database.
