import json
import subprocess
from types import SimpleNamespace

import pytest

from app.config import Preferences
from app.disks import physical_disks
from app.hardware_sensors import HardwareSensors
from app.linux_events import collect_events, parse_events


def hwmon_chip(root, device, driver, readings):
    chip = root / 'devices' / device / 'hwmon/hwmon0'
    chip.mkdir(parents=True)
    (chip / 'name').write_text(driver)
    for name, value in readings.items():
        (chip / name).write_text(value)
    return chip


def test_package_matching_and_sensor_units(tmp_path):
    hwmon_chip(tmp_path, 'cpu', 'k10temp', {
        'temp1_label': 'Tctl', 'temp1_input': '73500',
        'temp2_label': 'Tdie', 'temp2_input': '62250',
        'temp3_label': 'Tccd1', 'temp3_input': '90000',
        'fan1_input': '1300', 'in0_input': '1100', 'power1_average': '75500000',
        'temp9_input': 'unreadable', 'pwm1': '120',
    })
    provider = HardwareSensors(tmp_path / 'devices/cpu/hwmon')
    result = provider.collect(Preferences())

    package = result['mapped']['cpu_package']
    assert package['name'] == 'Tdie' and package['value'] == 62.25
    assert package['id'].endswith('/devices/cpu/k10temp/temp2_input')
    assert {(s['value'], s['unit']) for s in result['sensors']} >= {
        (None, '°C'), (1300, 'RPM'), (1.1, 'V'), (75.5, 'W'),
    }
    assert len(result['sensors']) == 7

    preferences = Preferences(sensor_mappings={'cpu_package': 'missing'})
    assert provider.collect(preferences)['mapped']['cpu_package']['status'] == 'unavailable'


def test_package_matching_does_not_guess_a_core_or_die(tmp_path):
    chip = hwmon_chip(tmp_path, 'cpu', 'coretemp', {
        'temp1_label': 'Core 0', 'temp1_input': '70000',
    })
    provider = HardwareSensors(chip.parent)
    assert 'cpu_package' not in provider.collect(Preferences())['mapped']
    (chip / 'temp1_label').write_text('Package id 0')
    assert provider.collect(Preferences())['mapped']['cpu_package']['value'] == 70


def test_missing_or_disabled_hwmon(tmp_path):
    provider = HardwareSensors(tmp_path / 'missing')
    assert provider.collect(Preferences())['status'] == 'unavailable'
    assert provider.collect(Preferences(hwmon_enabled=False))['status'] == 'disabled'


@pytest.mark.parametrize('driver', ['amdgpu', 'i915'])
def test_integrated_gpu_supplemental_sensor_identity_survives_renumbering(tmp_path, driver):
    chip = hwmon_chip(tmp_path, 'pci-0000:00:02.0', driver, {
        'temp1_label': 'edge', 'temp1_input': '45000',
        'fan1_input': '-1',
    })
    root = tmp_path / 'class/hwmon'
    root.mkdir(parents=True)
    link = root / 'hwmon1'
    link.symlink_to(chip, target_is_directory=True)
    provider = HardwareSensors(root)
    first = provider.collect(Preferences())
    link.rename(root / 'hwmon9')
    second = provider.collect(Preferences())
    assert [sensor['id'] for sensor in first['sensors']] == [sensor['id'] for sensor in second['sensors']]
    assert 'cpu_package' not in second['mapped']
    assert {sensor['type']: sensor['value'] for sensor in second['sensors']} == {'Fan': None, 'Temperature': 45}


def test_direct_thermal_zone_layout_keeps_devices_distinct(tmp_path):
    root = tmp_path / 'class/hwmon'
    root.mkdir(parents=True)
    legacy = str(tmp_path / 'devices/virtual/thermal') + '/acpitz/temp1_input'
    preferences = Preferences(sensor_mappings={'cpu_package': legacy})
    for index, value in enumerate(('45000', '55000')):
        chip = tmp_path / f'devices/virtual/thermal/thermal_zone{index}/hwmon{index}'
        chip.mkdir(parents=True)
        (chip / 'name').write_text('acpitz')
        (chip / 'temp1_input').write_text(value)
        (root / f'hwmon{index}').symlink_to(chip, target_is_directory=True)
    provider = HardwareSensors(root)
    result = provider.collect(preferences)
    assert len({sensor['id'] for sensor in result['sensors']}) == 2
    assert result['mapped']['cpu_package']['status'] == 'unavailable'
    (root / 'hwmon1').unlink()
    assert provider.collect(preferences)['mapped']['cpu_package']['value'] == 45


def test_kernel_events_parse_and_skip_unusable_lines():
    entry = dict(MESSAGE='Device timeout', PRIORITY='2', __CURSOR='unique cursor',
                 __REALTIME_TIMESTAMP='1700000000123456', SYSLOG_IDENTIFIER='kernel')
    events = parse_events('\n'.join((json.dumps(entry), 'invalid JSON', json.dumps({'MESSAGE': [1, 2]}))))
    assert len(events) == 1
    assert events[0]['ts'] == 1700000000.123456
    assert events[0]['severity'] == 'critical'
    assert events[0]['record_id'] == 'unique cursor'


def test_journal_permissions_are_optional(monkeypatch):
    def denied(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr('app.linux_events.subprocess.run', denied)
    assert collect_events()['status'] == 'unavailable'


def test_disk_inventory_and_smart_failure_bit(monkeypatch):
    nvme = dict(type='disk', path='/dev/nvme0n1', name='nvme0n1', model='NVMe drive',
                size=256 * 2**30, rota=False, tran='nvme', state='live')
    sata = dict(nvme, path='/dev/sda', name='sda', model='SATA drive', rota=True, tran='sata')
    partition = dict(nvme, type='part', path='/dev/nvme0n1p1')
    zram = dict(nvme, path='/dev/zram0', name='zram0')

    def run(command, **kwargs):
        if command[0] == 'lsblk':
            assert kwargs['check']
            return SimpleNamespace(stdout=json.dumps({'blockdevices': [nvme, sata, partition, zram]}))
        if command[-1] == '/dev/sda':
            assert '--nocheck=standby,3' in command
            return SimpleNamespace(returncode=3, stdout='')
        assert command == ['/usr/sbin/smartctl', '--json', '--all', '/dev/nvme0n1']
        return SimpleNamespace(returncode=8, stdout=json.dumps({
            'smart_status': {'passed': False},
            'nvme_smart_health_information_log': {'temperature': 53, 'percentage_used': 12, 'media_errors': 4},
        }))

    monkeypatch.setattr('app.disks.shutil.which', lambda command: '/usr/sbin/smartctl')
    monkeypatch.setattr('app.disks.subprocess.run', run)
    result = physical_disks()
    assert result['status'] == 'ok'
    ssd, hdd = result['disks']
    assert (ssd['health'], ssd['temperature'], ssd['wear'], ssd['media_errors']) == ('Failing', 53, 12, 4)
    assert (hdd['health'], hdd['media_type'], hdd['size_gib']) == ('Unknown', 'HDD', 256)
