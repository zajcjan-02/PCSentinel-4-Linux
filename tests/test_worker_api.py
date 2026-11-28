import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app.config import Preferences
from app.main import acquire_lock, create_app
from app.monitoring import Monitor
from app.storage import Store
from test_history_alerts import mock_collectors
from test_web import app, signed_in


def test_bad_optional_provider_snapshot_and_recovery(settings, monkeypatch):
    monitor = Monitor(settings, Store(settings.data_dir / 'test.sqlite3'))
    monkeypatch.setattr('app.monitoring.collect_events', lambda: {'status': 'ok', 'events': []})
    monkeypatch.setattr('app.monitoring.physical_disks', lambda: {'status': 'ok', 'disks': []})
    monitor.sensors.collect = Mock(side_effect=[
        {'status': 'ok', 'mapped': {}, 'sensors': []}, RuntimeError('provider disappeared'),
        {'status': 'ok', 'mapped': {}, 'sensors': []},
    ])
    try:
        for status in ('ok', 'backend_failure', 'ok'):
            monitor.request_refresh()
            monitor.optional()
            assert monitor.slow['hwmon']['status'] == status
        assert 'hwmon' not in monitor.errors
    finally:
        monitor.stop()


def test_blocked_optional_provider_does_not_block_sample(settings, monkeypatch):
    monitor = Monitor(settings, Store(settings.data_dir / 'test.sqlite3'))
    mock_collectors(monitor)
    entered, release = threading.Event(), threading.Event()

    def blocked(_):
        entered.set()
        assert release.wait(5)
        return {'status': 'ok', 'mapped': {}, 'sensors': []}

    monkeypatch.setattr(monitor.sensors, 'collect', blocked)
    sampler_ran = threading.Event()
    collect = monitor.sample

    def sample():
        collect()
        sampler_ran.set()

    monitor.sample = sample
    monitor.start()
    try:
        assert entered.wait(5)
        assert sampler_ran.wait(5)
        assert monitor.current()['cpu']['utilization'] == 15
        assert monitor.current()['hwmon']['status'] == 'pending'
    finally:
        release.set()
        monitor.stop()
    assert not monitor.thread.is_alive() and not monitor.optional_thread.is_alive()


def test_stop_does_not_close_resources_owned_by_overrunning_workers(settings):
    monitor = Monitor(settings, Store(settings.data_dir / 'test.sqlite3'))
    monitor.thread = Mock()
    monitor.optional_thread = Mock()
    monitor.gpu = Mock()
    monitor.stop()
    monitor.gpu.close.assert_not_called()


def test_wall_clock_change_does_not_keep_old_snapshot_fresh(settings, monkeypatch):
    wall = Mock(return_value=1000)
    elapsed = Mock(return_value=10)
    monkeypatch.setattr('app.monitoring.time', SimpleNamespace(time=wall, monotonic=elapsed))
    monitor = Monitor(settings, Store(settings.data_dir / 'test.sqlite3'))
    mock_collectors(monitor)
    try:
        monitor.sample()
        wall.return_value = 900
        elapsed.return_value = 40
        assert monitor.current()['status'] == 'stale'
        assert monitor.current()['age_seconds'] == 30
    finally:
        monitor.stop()


def test_partial_startup_releases_logging_handler_and_data_lock(settings, monkeypatch):
    logger = logging.getLogger('sentinel')
    handlers = list(logger.handlers)
    app = create_app(settings)
    monkeypatch.setattr(app.state.monitor, 'start', Mock(side_effect=RuntimeError('injected start failure')))
    with pytest.raises(RuntimeError, match='injected start failure'), TestClient(app):
        pytest.fail('startup should fail')
    assert logger.handlers == handlers
    with acquire_lock(settings.data_dir / 'monitor.lock'):
        pass


def test_concurrent_settings_persistence_and_readers(app, signed_in):
    client, headers = signed_in
    preferences = client.get('/api/settings').json()['preferences']
    workers = 8
    ready = threading.Barrier(workers, timeout=10)

    def submit(interval):
        ready.wait()
        saved = client.post('/api/settings', json=dict(preferences, sample_interval=interval), headers=headers)
        live = client.get('/api/live')
        return saved.status_code, live.status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        assert list(pool.map(submit, range(1, workers + 1))) == [(200, 200)] * workers
    settings = app.state.settings
    saved = Preferences.model_validate_json(settings.preferences_file.read_text())
    assert saved == settings.preferences
    assert 1 <= saved.sample_interval <= workers


def test_failed_settings_write_preserves_configuration(app, signed_in, monkeypatch):
    client, headers = signed_in
    preferences = client.get('/api/settings').json()['preferences']
    monkeypatch.setattr(app.state.settings, 'save', Mock(side_effect=OSError('unwritable')))
    response = client.post('/api/settings', json=dict(preferences, sample_interval=9), headers=headers)
    assert response.status_code == 503
    assert client.get('/api/settings').json()['preferences'] == preferences
    assert not app.state.monitor.refresh_event.is_set()


def test_malformed_request_metadata_returns_controlled_rejection(signed_in):
    client, headers = signed_in
    assert client.post('/api/sensors/refresh', headers={**headers, 'Origin': 'http://['}).status_code == 403
    assert client.post('/api/sensors/refresh', headers=[('X-CSRF-Token', b'\xe9')]).status_code == 403
    assert client.get('/api/history?end=inf').status_code == 422


def test_retained_minute_history_and_existing_invalid_sample(tmp_path):
    store = Store(tmp_path / 'history.sqlite3')
    store.insert(100, {'cpu': 20})
    with store.connect() as connection:
        connection.execute('INSERT INTO samples VALUES (200, ?)', ('{"cpu": 30, "invalid":Infinity}',))
    assert store.history(190, 250)['points'][0]['values'] == {'cpu': 30}
    with store.connect() as connection:
        connection.execute('DELETE FROM samples WHERE ts=100')
    summary = store.history(80, 110)
    assert summary['resolution'] == 'minute summaries'
    assert summary['points'][0]['values'] == {'cpu': 20}
