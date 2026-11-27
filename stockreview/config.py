from pathlib import Path
import os

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get('STOCKREVIEW_DATA_DIR', str(ROOT / 'data'))).resolve()
DB_PATH = DATA_DIR / 'stockreview.db'
WEB_DIR = ROOT / 'web'
DEFAULT_SOURCES = [r'E:\规划\股票\复盘记录', r'E:\学习\股票\爱在冰川20201227-html\html']
DEFAULT_PROFILE = {
    'max_positions': None, 'max_exposure_pct': None, 'max_daily_loss_pct': None,
    'monitoring': 'continuous', 'preferred_horizon': '短线', 'notes': '',
    'observation_max_age_minutes': 30,
}
