import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from .metrics import valid_number


def valid_summary(stat):
    return (isinstance(stat, dict) and valid_number(stat.get('sum'))
            and valid_number(stat.get('min')) and valid_number(stat.get('max'))
            and valid_number(stat.get('count'), 1))


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS samples(ts REAL PRIMARY KEY, metrics TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS summaries(ts INTEGER PRIMARY KEY, metrics TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL NOT NULL,
                    kind TEXT NOT NULL, component TEXT NOT NULL, severity TEXT NOT NULL,
                    message TEXT NOT NULL, detail TEXT NOT NULL, dedupe TEXT UNIQUE);
                CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
                CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, csrf TEXT NOT NULL,
                    expires REAL NOT NULL, authenticated INTEGER NOT NULL);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA busy_timeout=5000')
            # Each write is committed before the next sample; FULL favors failure evidence durability.
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    def insert(self, ts, metrics):
        values = {k: v for k, v in metrics.items() if valid_number(v)}
        minute = int(ts // 60) * 60
        with self.lock, self.connect() as db:
            inserted = db.execute('INSERT INTO samples VALUES (?, ?) ON CONFLICT(ts) DO NOTHING', (ts, json.dumps(values)))
            if not inserted.rowcount:
                return
            row = db.execute('SELECT metrics FROM summaries WHERE ts=?', (minute,)).fetchone()
            summary = {key: stat for key, stat in json.loads(row[0]).items() if valid_summary(stat)} if row else {}
            for key, value in values.items():
                stat = summary.setdefault(key, dict(sum=0, count=0, min=value, max=value))
                stat.update(sum=stat['sum'] + value, count=stat['count'] + 1,
                            min=min(stat['min'], value), max=max(stat['max'], value))
            db.execute('INSERT OR REPLACE INTO summaries VALUES (?, ?)', (minute, json.dumps(summary)))

    def history(self, start, end, max_points=360, *, use_raw=None):
        if use_raw is None:
            use_raw = end - start <= 900
        table = 'samples' if use_raw else 'summaries'
        # Include the starting minute for summaries; timestamps describe buckets.
        lower = start if use_raw else int(start // 60) * 60
        width = max(1 if use_raw else 60, (end - start + 0.001) / max_points)
        bins = {}
        with self.connect() as db:
            rows = db.execute(f'SELECT ts, metrics FROM {table} WHERE ts>=? AND ts<=? ORDER BY ts', (lower, end))
            for row in rows:
                bucket = min(max_points - 1, int(max(0, row['ts'] - start) / width))
                point = bins.setdefault(bucket, dict(ts=row['ts'], stats={}))
                for key, value in json.loads(row['metrics']).items():
                    incoming = dict(sum=value, count=1, min=value, max=value) if use_raw else value
                    if not valid_summary(incoming):
                        continue
                    stat = point['stats'].setdefault(key, dict(sum=0, count=0, min=incoming['min'], max=incoming['max']))
                    stat.update(sum=stat['sum'] + incoming['sum'], count=stat['count'] + incoming['count'],
                                min=min(stat['min'], incoming['min']), max=max(stat['max'], incoming['max']))
        points = []
        for point in bins.values():
            stats = {key: stat for key, stat in point['stats'].items() if valid_summary(stat)}
            points.append(dict(ts=point['ts'], values={k: s['sum'] / s['count'] for k, s in stats.items()},
                               min={k: s['min'] for k, s in stats.items()},
                               max={k: s['max'] for k, s in stats.items()}))
        if use_raw and not points:
            summarized = self.history(start, end, max_points, use_raw=False)
            if summarized['points']:
                return summarized
        return dict(start=start, end=end, resolution='samples' if use_raw else 'minute summaries', points=points)

    def event(self, kind, component, severity, message, detail=None, ts=None, dedupe=None):
        with self.lock, self.connect() as db:
            db.execute('INSERT OR IGNORE INTO events(ts,kind,component,severity,message,detail,dedupe) VALUES (?,?,?,?,?,?,?)',
                       (time.time() if ts is None else ts, kind, component, severity, message, json.dumps(detail or {}), dedupe))

    def events(self, start=0, end=None, kind=None, limit=500):
        query = 'SELECT * FROM events WHERE ts>=? AND ts<=?'
        params = [start, time.time() if end is None else end]
        if kind:
            query += ' AND kind=?'
            params.append(kind)
        with self.connect() as db:
            rows = db.execute(query + ' ORDER BY ts DESC, id DESC LIMIT ?', (*params, limit)).fetchall()
        return [dict(row, detail=json.loads(row['detail'])) for row in rows]

    def retain(self, full_days, summary_days, now=None):
        now = time.time() if now is None else now
        with self.lock, self.connect() as db:
            db.execute('DELETE FROM samples WHERE ts<?', (now - full_days * 86400,))
            db.execute('DELETE FROM summaries WHERE ts<?', (now - summary_days * 86400,))
            db.execute('DELETE FROM events WHERE ts<?', (now - summary_days * 86400,))
            db.execute('DELETE FROM sessions WHERE expires<?', (now,))
        # SQLite reuses freed pages; it does not require a disruptive VACUUM during sampling.
