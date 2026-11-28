import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pynvml
import pytest

from app.alerts import Alerts
from app.config import Preferences
from app.disks import Disks, physical_disks, smart_readings
from app.gpu import GPU
from app.linux_events import parse_events
from app.metrics import mark_stale, metric
from app.storage import Store
from app.system import System
from test_hardware import fake_nvml


def test_cpu_scheduler_total_initial_interval_and_available_memory(monkeypatch):
    monkeypatch.setattr(psutil, 'cpu_percent', lambda percpu=False: [10, 30] if percpu else 27)
    monkeypatch.setattr(psutil, 'cpu_freq', lambda: SimpleNamespace(current=0))
    monkeypatch.setattr(psutil, 'process_iter', lambda *args: [])
    monkeypatch.setattr(psutil, 'virtual_memory', lambda: SimpleNamespace(
        total=64 * 2**30, available=44 * 2**30, used=34 * 2**30, percent=31.25))
    system = System()
    assert system.collect()['cpu']['utilization'] is None
    snapshot = system.collect()
    assert snapshot['cpu']['utilization'] == 27
    assert snapshot['cpu']['cores'] == [10, 30]
    assert snapshot['cpu']['clock'] is None
    assert snapshot['ram']['used'] == 20


def test_unreadable_frequency_does_not_hide_cpu_or_ram(monkeypatch):
    def denied():
        raise PermissionError('cpu clock denied')

    monkeypatch.setattr(psutil, 'cpu_freq', denied)
    data = System().collect()
    assert data['cpu']['clock'] is None
    assert data['ram']['total'] > 0


def test_invalid_memory_and_missing_cpu_counters_are_unavailable(monkeypatch):
    monkeypatch.setattr(psutil, 'cpu_percent', Mock(side_effect=PermissionError))
    monkeypatch.setattr(psutil, 'virtual_memory', lambda: SimpleNamespace(
        total=64 * 2**30, available=float('inf'), used=-1, percent=120))
    monkeypatch.setattr(psutil, 'swap_memory', lambda: SimpleNamespace(total=0, used=0, percent=0))
    result = System().collect()
    assert result['cpu']['utilization'] is None
    assert result['ram']['total'] == 64
    assert result['ram']['used'] is None
    assert result['ram']['percent'] is None
    assert result['ram']['swap_percent'] == 0


@pytest.mark.parametrize('value', [-1, 101, 2**32 - 1, float('nan'), float('inf'), True, '12'])
def test_invalid_gpu_utilization_is_unavailable(value):
    backend = fake_nvml()
    backend.nvmlDeviceGetUtilizationRates.return_value = SimpleNamespace(gpu=value, memory=0)
    gpu = GPU(backend)
    try:
        metrics = gpu.collect()['devices'][0]['metrics']
        assert metrics['utilization']['status'] == 'unavailable'
        assert metrics['utilization']['value'] is None
        assert metrics['memory_controller']['value'] == 0
    finally:
        gpu.close()


def test_vram_zero_total_and_invalid_used_do_not_report_occupancy():
    backend = fake_nvml()
    backend.nvmlDeviceGetMemoryInfo.side_effect = [
        SimpleNamespace(total=0, used=0), SimpleNamespace(total=8 * 2**30, used=2**64 - 1)]
    gpu = GPU(backend)
    try:
        first = gpu.collect()['devices'][0]['metrics']
        assert first['vram_percent']['status'] == 'unavailable'
        second = gpu.collect()['devices'][0]['metrics']
        assert second['vram_total']['value'] == 8
        assert second['vram_used']['value'] is None
        assert second['vram_percent']['value'] is None
    finally:
        gpu.close()


def test_no_gpu_at_startup_is_redetected(monkeypatch):
    clock = Mock(return_value=100)
    monkeypatch.setattr('app.gpu.time.monotonic', clock)
    backend = fake_nvml(0)
    gpu = GPU(backend)
    try:
        assert gpu.collect()['devices'] == []
        backend.nvmlDeviceGetCount.return_value = 1
        clock.return_value = 131
        assert gpu.collect()['devices'][0]['id'] == 'GPU-0'
    finally:
        gpu.close()


def test_gpu_enumeration_permission_problem_keeps_other_device():
    backend = fake_nvml(2)
    backend.nvmlDeviceGetHandleByIndex.side_effect = [pynvml.NVMLError_NoPermission(), 1]
    gpu = GPU(backend)
    try:
        result = gpu.collect()
        assert [device['id'] for device in result['devices']] == ['GPU-1']
        assert result['devices'][0]['metrics']['temperature']['value'] == 55
    finally:
        gpu.close()


def test_disk_rate_excludes_virtual_layers_and_handles_resets(monkeypatch, tmp_path):
    (tmp_path / 'sda/device').mkdir(parents=True)
    (tmp_path / 'sdb/device').mkdir(parents=True)
    monkeypatch.setattr('app.disks.BLOCK_DEVICES', tmp_path, raising=False)
    monkeypatch.setattr(psutil, 'disk_partitions', lambda **kwargs: [])
    clock = Mock(side_effect=[10, 12, 14, 16])
    monkeypatch.setattr('app.disks.time.monotonic', clock)

    def counters(a, b, virtual):
        return {'sda': SimpleNamespace(read_bytes=a * 2**20, write_bytes=b * 2**20),
                'dm-0': SimpleNamespace(read_bytes=virtual * 2**20, write_bytes=0)}

    samples = [counters(10, 10, 10), counters(20, 14, 20), counters(2, 18, 30),
               {**counters(4, 22, 0), 'sdb': SimpleNamespace(read_bytes=0, write_bytes=0)}]
    monkeypatch.setattr(psutil, 'disk_io_counters', Mock(side_effect=samples))
    disks = Disks()
    assert disks.collect()['read_mib_s'] is None
    rate = disks.collect()
    assert (rate['read_mib_s'], rate['write_mib_s']) == (5, 2)
    reset = disks.collect()
    assert (reset['read_mib_s'], reset['write_mib_s']) == (None, 2)
    assert disks.collect()['read_mib_s'] is None


def test_partial_lsblk_records_and_unknown_capacity(monkeypatch):
    data = {'blockdevices': [None, {'name': 'sda', 'path': '/dev/sda', 'type': 'disk'}]}
    monkeypatch.setattr('app.disks.shutil.which', lambda name: None)
    monkeypatch.setattr('app.disks.subprocess.run', lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(data)))
    result = physical_disks()
    assert result['status'] == 'ok'
    assert [disk['id'] for disk in result['disks']] == ['sda']
    assert result['disks'][0]['size_gib'] is None


def test_partial_smart_output_keeps_supported_fields(monkeypatch):
    output = {'temperature': None, 'smart_status': {'passed': False},
              'nvme_smart_health_information_log': {'temperature': 42, 'media_errors': -1}}
    monkeypatch.setattr('app.disks.subprocess.run', lambda *args, **kwargs: SimpleNamespace(
        returncode=12, stdout=json.dumps(output)))
    result = smart_readings('smartctl', {'path': '/dev/nvme0n1', 'tran': 'nvme'}, 1)
    assert result['health'] == 'Failing' and result['temperature'] == 42
    assert result['media_errors'] is None


def test_disk_command_timeout(monkeypatch):
    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs['timeout'])

    monkeypatch.setattr('app.disks.subprocess.run', timeout)
    assert physical_disks()['status'] == 'unavailable'
    assert smart_readings('smartctl', {'path': '/dev/sda', 'tran': 'sata'}, 1) == {}


def test_invalid_journal_record_does_not_poison_batch():
    row = dict(MESSAGE='Kernel warning', PRIORITY='4', __CURSOR='record', __REALTIME_TIMESTAMP='1000000')
    output = '\n'.join(json.dumps(record) for record in [dict(row, __CURSOR=[]), dict(row, PRIORITY=99), row])
    assert [event['record_id'] for event in parse_events(output)] == ['record']


def test_cpu_alert_counts_distinct_hwmon_observations():
    emit = Mock()
    alerts = Alerts(emit)
    preferences = Preferences(confirmation_samples=2)
    reading = metric(96, '°C', at=100)
    for ts in (100, 102, 104):
        alerts.evaluate({'ts': ts, 'cpu': {'temperature': reading}}, preferences)
    emit.assert_not_called()
    alerts.evaluate({'ts': 110, 'cpu': {'temperature': metric(97, '°C', at=110)}}, preferences)
    emit.assert_called_once()


def test_nonfinite_history_is_omitted_and_duplicate_times_are_idempotent(tmp_path):
    store = Store(tmp_path / 'samples.sqlite3')
    store.insert(120, {'zero': 0, 'nan': float('nan'), 'inf': float('inf'), 'bool': True})
    point, = store.history(119, 121)['points']
    assert point['values'] == {'zero': 0}
    store.insert(120, {'zero': 100})
    point, = store.history(0, 1000)['points']
    assert point['values'] == {'zero': 0}


def test_clock_regression_stales_future_reading():
    reading = metric(50, '°C', at=100)
    mark_stale(reading, 90, 10)
    assert reading['status'] == 'stale'
