import io
import json
import time
import zipfile

from fastapi.testclient import TestClient
import pytest

from app.auth import set_password
from app.config import Settings
from app.main import acquire_lock, create_app


@pytest.fixture
def app(settings):
    set_password(settings.auth_file,'sentinel-test-password')
    return create_app(settings,start_monitor=False)


@pytest.fixture
def signed_in(app):
    with TestClient(app) as client:
        anonymous=client.get('/api/session').json()
        response=client.post('/api/login',json={'password':'sentinel-test-password'},headers={'X-CSRF-Token':anonymous['csrf']})
        assert response.status_code==200
        yield client,{'X-CSRF-Token':response.json()['csrf']}


def test_authentication_api_protection_and_cookie(app):
    with TestClient(app) as client:
        assert client.get('/').status_code==200
        for path in ('/api/live','/api/history','/api/events','/api/settings','/api/export'):
            assert client.get(path).status_code==401
        session=client.get('/api/session');cookie=session.headers['set-cookie']
        assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie
        assert 'sentinel-test-password' not in app.state.settings.auth_file.read_text()


def test_failed_login_and_rate_limit(app):
    with TestClient(app) as client:
        csrf=client.get('/api/session').json()['csrf']
        for _ in range(5):
            assert client.post('/api/login',json={'password':'wrong'},headers={'X-CSRF-Token':csrf}).status_code==401
        assert client.post('/api/login',json={'password':'sentinel-test-password'},headers={'X-CSRF-Token':csrf}).status_code==429


def test_csrf_session_rotation_origin_and_logout(app,signed_in):
    client,headers=signed_in
    assert client.post('/api/sensors/refresh').status_code==403
    assert client.post('/api/sensors/refresh',headers={**headers,'Origin':'http://evil.test'}).status_code==403
    assert client.post('/api/sensors/refresh',headers=headers).status_code==200
    assert client.post('/api/logout',headers=headers).status_code==200
    assert client.get('/api/live').status_code==401


def test_login_csrf_required_and_security_headers(app):
    with TestClient(app) as client:
        assert client.post('/api/login',json={'password':'sentinel-test-password'}).status_code==403
        response=client.get('/')
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert response.headers['x-content-type-options']=='nosniff'
        assert client.get('/api/live',headers={'Host':'attacker.example'}).status_code==400


def test_standalone_static_assets(app, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with TestClient(app) as client:
        page = client.get('/')
        assert page.status_code == 200
        for path, media_type in (('/static/app.js', 'javascript'), ('/static/styles.css', 'text/css')):
            assert path in page.text
            response = client.get(path)
            assert response.status_code == 200 and media_type in response.headers['content-type']


def test_live_history_invalid_requests_and_export(app,signed_in):
    client,headers=signed_in;now=time.time()
    app.state.store.insert(now-2,{'cpu.utilization':17,'gpu.UUID.temperature':54})
    app.state.store.event('alert','GPU','warning','Test warning')
    assert client.get('/api/live').json()['status']=='starting'
    history=client.get('/api/history?seconds=300').json()
    assert history['points'][0]['values']['cpu.utilization']==17
    assert client.get('/api/history?seconds=-1').status_code==422
    assert client.get('/api/history?points=100000').status_code==422
    assert client.get('/api/events?kind=invalid').status_code==422
    response=client.get('/api/export?seconds=300');assert response.status_code==200
    assert 'pc-sentinel-diagnostics-' in response.headers['content-disposition']
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        assert {'manifest.json','telemetry.csv','history.json','hardware-and-sensors.json','linux-events.json'}.issubset(archive.namelist())
        data=b''.join(archive.read(name) for name in archive.namelist())
        assert b'sentinel-test-password' not in data
        assert b'csrf' not in data


def test_settings_validation(app,signed_in):
    client,headers=signed_in
    settings=client.get('/api/settings').json()
    values=settings['preferences'];values['gpu_warning']=99
    assert client.post('/api/settings',json=values,headers=headers).status_code==422
    values['gpu_warning']=80;values['sample_interval']=3
    assert client.post('/api/settings',json={**values, 'unknown_setting': True},headers=headers).status_code==422
    assert client.post('/api/settings',json=values,headers=headers).status_code==200
    assert json.loads(app.state.settings.preferences_file.read_text())['sample_interval']==3
    events = client.get('/api/events?kind=control').json()['events']
    assert events[0]['component'] == 'Settings'


def test_saved_preferences_survive_provider_removal(settings):
    saved = dict(settings.preferences.model_dump(), hwmon_enabled=False, retired_provider_url='unused')
    settings.preferences_file.write_text(json.dumps(saved), encoding='utf-8')
    reloaded = Settings(settings.data_dir)
    assert reloaded.preferences.model_dump() == {k: v for k, v in saved.items() if k != 'retired_provider_url'}


def test_expired_and_forged_sessions_rejected(app,signed_in):
    client,headers=signed_in
    with app.state.store.connect() as db:db.execute('UPDATE sessions SET expires=0')
    assert client.get('/api/live').status_code==401
    client.cookies.set('sentinel_session','forged-session-token-that-is-not-valid')
    assert client.get('/api/live').status_code==401


def test_single_instance_lock(tmp_path):
    handle=acquire_lock(tmp_path/'monitor.lock')
    try:
        with pytest.raises((RuntimeError,OSError)):acquire_lock(tmp_path/'monitor.lock')
    finally:handle.close()
