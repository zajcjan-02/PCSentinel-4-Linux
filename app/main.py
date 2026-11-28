import csv
import fcntl
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .auth import Auth
from .config import ROOT, Preferences, Settings
from .metrics import valid_number
from .monitoring import Monitor
from .network import local_ipv4_addresses
from .storage import Store


def acquire_lock(path):
    handle = open(path, 'a+b')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError('PC Sentinel is already sampling this data directory. Use one worker, without reload.') from None
    return handle


class LoginInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: str = Field(min_length=1, max_length=256)


def create_app(settings=None, start_monitor=True):
    settings = settings or Settings()
    store = Store(settings.data_dir / 'sentinel.sqlite3')
    auth = Auth(settings, store)
    monitor = Monitor(settings, store)

    @asynccontextmanager
    async def lifespan(app):
        lock = handler = None
        logger = logging.getLogger('sentinel')
        try:
            if start_monitor:
                lock = acquire_lock(settings.data_dir / 'monitor.lock')
                handler = RotatingFileHandler(settings.data_dir / 'sentinel.log', maxBytes=2_000_000, backupCount=3, encoding='utf-8')
                handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
                logger.setLevel(logging.INFO)
                logger.addHandler(handler)
                monitor.start()
            yield
        finally:
            try:
                monitor.stop()
            finally:
                if handler:
                    logger.removeHandler(handler)
                    handler.close()
                if lock:
                    lock.close()

    app = FastAPI(title='PC Sentinel', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.store, app.state.auth, app.state.monitor = settings, store, auth, monitor
    hostname = socket.gethostname()
    hosts = {'localhost', '127.0.0.1', '[::1]', hostname, hostname.lower(), 'testserver'}
    try:
        hosts.update(local_ipv4_addresses())
    except OSError:
        pass
    if settings.host not in {'0.0.0.0', '::'}:
        hosts.add(f'[{settings.host}]' if ':' in settings.host else settings.host)
    hosts.update(h.strip() for h in os.getenv('MONITOR_ALLOWED_HOSTS', '').split(',') if h.strip())
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(hosts))

    @app.middleware('http')
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/')
    def index():
        return FileResponse(ROOT / 'app/static/index.html')

    @app.get('/health')
    def health():
        return {'application': 'PC Sentinel', 'status': 'responding'}

    @app.get('/api/session')
    def session(request: Request, response: Response):
        row = auth.session(request, required=False)
        csrf = row['csrf'] if row else auth.issue(response)
        return dict(authenticated=bool(row and row['authenticated']), csrf=csrf,
                    configured=settings.auth_file.exists())

    @app.post('/api/login')
    def login(data: LoginInput, request: Request, response: Response):
        csrf = auth.login(request, response, data.password)
        return dict(authenticated=True, csrf=csrf)

    @app.post('/api/logout')
    def logout(request: Request, response: Response):
        auth.csrf(request)
        auth.revoke(request)
        response.delete_cookie('sentinel_session', path='/')
        return dict(ok=True)

    @app.get('/api/live')
    def live(request: Request):
        auth.session(request)
        return monitor.current()

    @app.get('/api/history')
    def history(request: Request, seconds: int = Query(300, ge=60, le=30 * 86400),
                end: float | None = Query(None, ge=0, allow_inf_nan=False), points: int = Query(360, ge=10, le=720)):
        auth.session(request)
        finish = min(time.time() if end is None else end, time.time())
        try:
            return store.history(finish - seconds, finish, points)
        except Exception as error:
            monitor.problem('History', type(error).__name__)
            raise HTTPException(503, 'History storage is unavailable; live monitoring continues.') from error

    @app.get('/api/events')
    def events(request: Request, kind: str | None = Query(None, pattern='^(alert|linux|monitoring|control)$'),
               seconds: int = Query(86400, ge=60, le=30 * 86400), limit: int = Query(200, ge=1, le=1000)):
        auth.session(request)
        return dict(events=store.events(start=time.time() - seconds, kind=kind, limit=limit))

    @app.get('/api/settings')
    def get_settings(request: Request):
        auth.session(request)
        return dict(preferences=settings.preferences.model_dump(),
                    cookie_secure=settings.cookie_secure, host=settings.host, port=settings.port)

    @app.post('/api/settings')
    def update_settings(data: Preferences, request: Request):
        auth.csrf(request)
        try:
            settings.save(data)
        except OSError as error:
            raise HTTPException(503, 'Monitoring settings could not be saved.') from error
        monitor.request_refresh()
        monitor.emit('control', 'Settings', 'info', 'Administrator updated monitoring settings')
        return dict(ok=True, preferences=data.model_dump())

    @app.post('/api/sensors/refresh')
    def refresh(request: Request):
        auth.csrf(request)
        monitor.request_refresh()
        return dict(ok=True, detail='Sensor discovery and NVML reinitialization requested.')

    @app.get('/api/export')
    def export(request: Request, seconds: int = Query(3600, ge=60, le=86400)):
        auth.session(request)
        now = time.time()
        start = now - seconds
        temporary = tempfile.TemporaryDirectory(prefix='pc-sentinel-export-')
        path = Path(temporary.name) / ('pc-sentinel-diagnostics-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.zip')
        try:
            snapshot = monitor.current()
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
                archive.writestr('manifest.json', json.dumps(dict(application='PC Sentinel', exported_utc=datetime.now(timezone.utc).isoformat(),
                    start_utc=datetime.fromtimestamp(start, timezone.utc).isoformat(), end_utc=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    timestamps='UTC epoch seconds, browser displays local time', units='°C, %, W, MHz, RPM, GiB, MiB/s',
                    limitation='No response is possible while the host is frozen or powered off. Events do not establish a thermal or power-supply diagnosis.'), indent=2))
                archive.writestr('hardware-and-sensors.json', json.dumps(snapshot, indent=2))
                archive.writestr('history.json', json.dumps(store.history(start, now, 720)))
                for kind in ('alert', 'linux', 'monitoring', 'control'):
                    archive.writestr(kind + '-events.json', json.dumps(store.events(start=start, end=now, kind=kind, limit=10000), indent=2))
                # Long-format CSV preserves missing metrics as absent entries rather than false zeroes.
                with archive.open('telemetry.csv', 'w') as output:
                    wrapper = io.TextIOWrapper(output, encoding='utf-8', newline='', write_through=True)
                    writer = csv.writer(wrapper)
                    writer.writerow(['timestamp_utc', 'epoch_seconds', 'metric', 'value'])
                    with store.connect() as db:
                        for row in db.execute('SELECT ts,metrics FROM samples WHERE ts>=? AND ts<=? ORDER BY ts', (start, now)):
                            stamp = datetime.fromtimestamp(row['ts'], timezone.utc).isoformat()
                            for key, value in json.loads(row['metrics']).items():
                                if valid_number(value):
                                    writer.writerow([stamp, row['ts'], key, value])
                    wrapper.detach()
            return FileResponse(path, filename=path.name, media_type='application/zip', background=BackgroundTask(temporary.cleanup))
        except Exception:
            temporary.cleanup()
            raise HTTPException(503, 'Could not build diagnostic export. Check monitoring storage.') from None

    app.mount('/static', StaticFiles(directory=ROOT / 'app/static'), name='static')
    return app
