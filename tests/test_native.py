import os
from pathlib import Path

import pytest

from app.config import Preferences
from app.disks import physical_disks
from app.gpu import GPU
from app.hardware_sensors import HardwareSensors


pytestmark = [
    pytest.mark.native,
    pytest.mark.skipif(os.getenv('PCSENTINEL_TEST_HARDWARE') != '1',
                       reason='Set PCSENTINEL_TEST_HARDWARE=1 on a suitable Linux host'),
]


def test_native_nvidia_metrics():
    gpu = GPU()
    try:
        data = gpu.collect()
        if not data['devices']:
            pytest.skip('No readable NVIDIA NVML device')
        for device in data['devices']:
            metrics = device['metrics']
            if all(metrics[key]['status'] == 'ok' for key in ('temperature', 'utilization', 'vram_used', 'vram_total')):
                assert 0 <= metrics['temperature']['value'] < 150
                assert 0 <= metrics['utilization']['value'] <= 100
                assert 0 <= metrics['vram_used']['value'] <= metrics['vram_total']['value']
                return
        pytest.skip('No device exposes all four NVIDIA smoke metrics')
    finally:
        gpu.close()


def test_native_hwmon_sensors():
    readings = HardwareSensors().collect(Preferences())
    available = [sensor for sensor in readings['sensors'] if sensor['status'] == 'ok']
    if not available:
        pytest.skip('No readable hwmon channels on this host')
    assert len({sensor['id'] for sensor in available}) == len(available)
    assert {sensor['unit'] for sensor in available} <= {'°C', 'RPM', 'W', 'V'}


def test_native_disk_inventory():
    inventory = physical_disks()
    disks = [disk for disk in inventory['disks'] if (Path('/dev') / disk['id']).is_block_device()]
    if not disks:
        pytest.skip('No visible block device with a device node')
    assert all(disk['size_gib'] > 0 for disk in disks)
    assert len({disk['id'] for disk in disks}) == len(disks)
