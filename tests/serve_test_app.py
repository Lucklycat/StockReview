"""Isolated browser test server. Closing stdin gracefully shuts it down."""
from pathlib import Path
import sys
import threading
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from stockreview.server import make_server
from stockreview import knowledge, storage, market
from stockreview.config import DATA_DIR

fixtures=DATA_DIR/'fixtures'/'有道云笔记文章'/'股票'
fixtures.mkdir(parents=True,exist_ok=True)
(fixtures/'2026-01-05.md').write_text('# 浏览器验收合成资料\n\n明日计划：观察低吸条件，入场之前写清失效条件和退出计划。\n\n今天操作：此前没有按计划退出，复盘需要分开记录执行与结果。本段为软件验收合成样本，不是真实交易。\n',encoding='utf-8')
server=make_server(0)
server.app.put('settings','sources',{'paths':[str(fixtures)]})
knowledge.import_corpus([str(fixtures)])
def offline_quotes(symbols):
    return {'quotes':[{'symbol':s,'name':s,'price':None,'prev_close':None,'change_pct':None,'market_time':None,'received_at':storage.now(),'source':'验收隔离环境','status':'unavailable','error':'测试环境不请求外部行情'} for s in symbols], 'status':'unavailable','errors':['测试环境不请求外部行情']}
market.fetch_quotes=offline_quotes
thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
print(f'READY http://127.0.0.1:{server.server_port}',flush=True)
try: sys.stdin.read()
finally: server.shutdown();thread.join();server.server_close()
