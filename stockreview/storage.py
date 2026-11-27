"""Small transactional JSON store with optimistic locking and immutable audit history."""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from .config import DB_PATH


class ConflictError(ValueError):
    pass


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def new_id(prefix=''):
    return prefix + uuid.uuid4().hex[:16]


def connect(db_path=None):
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=30, factory=ClosingConnection)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute('PRAGMA busy_timeout=30000')
    connection.execute('PRAGMA foreign_keys=ON')
    return connection


def initialize(db_path=None):
    with connect(db_path) as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS records (
          kind TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
          version INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          PRIMARY KEY(kind,id));
        CREATE TABLE IF NOT EXISTS revisions (
          kind TEXT NOT NULL, entity_id TEXT NOT NULL, version INTEGER NOT NULL,
          data TEXT NOT NULL, recorded_at TEXT NOT NULL,
          PRIMARY KEY(kind,entity_id,version));
        CREATE TABLE IF NOT EXISTS events (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, entity_id TEXT NOT NULL,
          data TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS events_entity ON events(kind,entity_id,created_at);
        ''')


def get_record(kind, id, db_path=None):
    with connect(db_path) as db:
        row = db.execute('SELECT data FROM records WHERE kind=? AND id=?', (kind, id)).fetchone()
    return json.loads(row['data']) if row else None


def list_records(kind, db_path=None):
    with connect(db_path) as db:
        rows = db.execute('SELECT data FROM records WHERE kind=? ORDER BY updated_at DESC,id', (kind,)).fetchall()
    return [json.loads(row['data']) for row in rows]


def put_record(kind, id, data, db_path=None, expected_version=None):
    if not isinstance(data, dict):
        raise ValueError('记录必须是对象')
    with connect(db_path) as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT version,created_at FROM records WHERE kind=? AND id=?', (kind,id)).fetchone()
        old_version = old['version'] if old else 0
        if expected_version is not None and int(expected_version) != old_version:
            raise ConflictError('这条记录已被更新，请刷新后重试；你的输入尚未覆盖新版本。')
        timestamp = now()
        record = dict(data, id=id, version=old_version+1,
                      created_at=old['created_at'] if old else timestamp, updated_at=timestamp)
        record.pop('expected_version', None)
        encoded = json.dumps(record, ensure_ascii=False, allow_nan=False)
        db.execute('INSERT INTO records VALUES(?,?,?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET data=excluded.data,version=excluded.version,updated_at=excluded.updated_at',
                   (kind,id,encoded,record['version'],record['created_at'],timestamp))
        db.execute('INSERT INTO revisions VALUES(?,?,?,?,?)', (kind,id,record['version'],encoded,timestamp))
    return record


def revisions(kind, entity_id, db_path=None):
    with connect(db_path) as db:
        rows = db.execute('SELECT data FROM revisions WHERE kind=? AND entity_id=? ORDER BY version DESC', (kind,entity_id)).fetchall()
    return [json.loads(r['data']) for r in rows]


def add_event(kind, entity_id, data, db_path=None):
    event = {'id':new_id('evt_'), 'kind':kind, 'entity_id':entity_id, 'data':data, 'created_at':now()}
    with connect(db_path) as db:
        db.execute('INSERT INTO events VALUES(?,?,?,?,?)', (event['id'],kind,entity_id,json.dumps(data,ensure_ascii=False,allow_nan=False),event['created_at']))
    return event


def events(kind=None, entity_id=None, db_path=None):
    clauses, params = [], []
    if kind is not None: clauses.append('kind=?'); params.append(kind)
    if entity_id is not None: clauses.append('entity_id=?'); params.append(entity_id)
    sql = 'SELECT * FROM events' + (' WHERE '+' AND '.join(clauses) if clauses else '') + ' ORDER BY created_at DESC,rowid DESC'
    with connect(db_path) as db:
        rows = db.execute(sql,params).fetchall()
    return [dict(r, data=json.loads(r['data'])) for r in rows]
