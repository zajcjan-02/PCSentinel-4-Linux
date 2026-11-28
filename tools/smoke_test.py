"""Explicit, read-only hardware smoke test.

Run with .venv/bin/python -m tools.smoke_test from the project root.
Uses an isolated temporary account and database.
"""
import argparse
import io
import json
import os
import secrets
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone

import httpx
import psutil
import uvicorn

from app.auth import set_password
from app.config import ROOT, Settings
from app.main import create_app
from app.network import local_ipv4_addresses


def main():
    parser = argparse.ArgumentParser(description='Exercise a running sampler with an isolated test account.')
    parser.add_argument('--require-gpu', action='store_true', help='Require live NVIDIA temperature, utilization and VRAM.')
    parser.add_argument('--endurance-seconds', type=int, default=0, help='Additional time to poll the live API once per second.')
    args = parser.parse_args()
    if args.endurance_seconds < 0:
        parser.error('--endurance-seconds must be nonnegative')
    reports = ROOT / 'reports'
    reports.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='pc-sentinel-smoke-') as temporary:
        settings = Settings(temporary)
        settings.host = '0.0.0.0'
        settings.port = int(os.getenv('SMOKE_PORT', '8765'))
        settings.cookie_secure = False
        password = secrets.token_urlsafe(32)
        set_password(settings.auth_file, password)
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port,
                                              access_log=False, log_level='warning', proxy_headers=False))
        worker = threading.Thread(target=server.run, daemon=True)
        worker.start()
        base = f'http://127.0.0.1:{settings.port}'
        try:
            with httpx.Client(base_url=base, trust_env=False, timeout=30) as client:
                for _ in range(100):
                    if server.started and app.state.monitor.snapshot:
                        break
                    if not worker.is_alive():
                        raise RuntimeError('Smoke server could not start')
                    time.sleep(.1)
                assert client.get('/api/live').status_code == 401
                session = client.get('/api/session').json()
                result = client.post('/api/login', json={'password': password}, headers={'X-CSRF-Token': session['csrf']})
                result.raise_for_status()
                csrf = result.json()['csrf']
                assert client.post('/api/sensors/refresh').status_code == 403
                for path in ('/', '/static/app.js', '/static/styles.css', '/health', '/api/settings'):
                    assert client.get(path).status_code == 200
                for _ in range(100):
                    live = client.get('/api/live').json()
                    if live.get('linux', {}).get('status') != 'pending':
                        break
                    time.sleep(.1)
                first = live['ts']
                cpu_start = psutil.Process().cpu_times()
                measure_start = time.monotonic()
                # No requests during this interval: sampling must continue independently.
                time.sleep(6)
                live = client.get('/api/live').json()
                assert live['ts'] > first
                history = client.get('/api/history?seconds=300').json()
                assert len(history['points']) >= 2
                assert any('cpu.utilization' in point['values'] for point in history['points'])
                response = client.get('/api/export?seconds=300')
                response.raise_for_status()
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    assert archive.testzip() is None
                    assert b'epoch_seconds' in archive.read('telemetry.csv')
                    assert password.encode() not in b''.join(archive.read(n) for n in archive.namelist())
                (reports / 'actual-hardware-diagnostics.zip').write_bytes(response.content)
                devices = live['gpu'].get('devices', [])
                gpu = devices[0] if devices else {}
                m = gpu.get('metrics', {})
                if args.require_gpu:
                    assert gpu, live['gpu']
                    assert m['temperature']['status'] == 'ok'
                    assert 0 <= m['temperature']['value'] < 120
                    assert 0 <= m['utilization']['value'] <= 100
                    assert 0 <= m['vram_used']['value'] <= m['vram_total']['value']
                    assert any(any(k.startswith('gpu.') for k in point['values']) for point in history['points'])
                assert live['ram']['total'] > 0
                endurance = exercise_live(client, args.endurance_seconds) if args.endurance_seconds else None
                lan_checks = {}
                for address in local_ipv4_addresses():
                    try:
                        lan_checks[address] = client.get(f'http://{address}:{settings.port}/health').status_code == 200
                    except httpx.HTTPError:
                        lan_checks[address] = False
                cpu_end = psutil.Process().cpu_times()
                report = dict(verified_utc=datetime.now(timezone.utc).isoformat(),
                    identity=live['identity'], gpu_name=gpu.get('name'), gpu_metrics=m, ram=live['ram'],
                    storage=live['storage'], physical_disks=live.get('physical_disks'),
                    linux_event_count=len(live.get('linux', {}).get('events', [])),
                    optional_provider_status={key:live.get(key, {}).get('status')
                                              for key in ('hwmon', 'linux', 'physical_disks')},
                    authentication=True, csrf=True, export_zip_crc=True, history_points=len(history['points']),
                    independent_sampling=True, database_status=live['database'], lan_binding=lan_checks, endurance=endurance,
                    cpu_seconds_during_idle_sampling=(cpu_end.user+cpu_end.system)-(cpu_start.user+cpu_start.system),
                    measurement_seconds=time.monotonic()-measure_start, working_set_mib=psutil.Process().memory_info().rss/2**20,
                    limitations=['Temporary isolated smoke account/database. No production password was set.',
                                 'No GPU stress, fan/driver controls, firewall changes or router changes.'])
                (reports / 'smoke-results.json').write_text(json.dumps(report, indent=2), 'utf-8')
                print(f"Smoke test passed with {len(history['points'])} history points. Report: reports/smoke-results.json")
        finally:
            server.should_exit = True
            worker.join(timeout=50)


def exercise_live(client, duration):
    process = psutil.Process()

    def resources():
        times = process.cpu_times()
        return dict(rss_mib=process.memory_info().rss / 2**20, cpu_seconds=times.user + times.system,
                    threads=process.num_threads(), fds=process.num_fds())

    initial = resources()
    peak = initial.copy()
    start = time.monotonic()
    latencies = []
    timestamps = set()
    provider_errors = set()
    while time.monotonic() - start < duration:
        request_started = time.monotonic()
        response = client.get('/api/live')
        response.raise_for_status()
        snapshot = response.json()
        latencies.append((time.monotonic() - request_started) * 1000)
        assert snapshot['status'] in {'connected', 'degraded'}
        assert snapshot['database']['status'] == 'ok'
        timestamps.add(snapshot['ts'])
        provider_errors.update(snapshot['errors'])
        for key, value in resources().items():
            peak[key] = max(peak[key], value)
        time.sleep(max(0, min(1 - (time.monotonic() - request_started), duration - (time.monotonic() - start))))
    final = resources()
    latencies.sort()
    return dict(seconds=time.monotonic() - start, requests=len(latencies), unique_snapshots=len(timestamps),
                latency_p95_ms=latencies[int(.95 * (len(latencies) - 1))],
                latency_max_ms=latencies[-1], initial=initial, peak=peak, final=final,
                provider_error_components=sorted(provider_errors))


if __name__ == '__main__':
    main()
