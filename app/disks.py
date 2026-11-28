import json
import shutil
import subprocess
import time
from pathlib import Path

import psutil

from .metrics import valid_number


BLOCK_DEVICES = Path('/sys/block')


def object_fields(value):
    return value if isinstance(value, dict) else {}


def smart_readings(tool, device, timeout):
    command = [tool, '--json', '--all']
    if device.get('tran') != 'nvme':
        command += ['--nocheck=standby,3']
    try:
        result = subprocess.run([*command, device['path']], capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=timeout)
        # Some SMART commands can fail while the response still carries valid fields.
        if result.returncode < 0 or result.returncode & 0b011:
            return {}
        data = object_fields(json.loads(result.stdout))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}
    status = object_fields(data.get('smart_status')).get('passed')
    nvme = object_fields(data.get('nvme_smart_health_information_log'))
    scsi = object_fields(data.get('scsi_error_counter_log'))
    temperature = object_fields(data.get('temperature')).get('current', nvme.get('temperature'))
    readings = dict(read_errors=object_fields(scsi.get('read')).get('total_uncorrected_errors'),
                    write_errors=object_fields(scsi.get('write')).get('total_uncorrected_errors'),
                    media_errors=nvme.get('media_errors'), wear=nvme.get('percentage_used'))
    return dict(health='Healthy' if status is True else 'Failing' if status is False else 'Unknown',
                temperature=temperature if valid_number(temperature, -273.15) else None,
                **{key: value if valid_number(value, 0) else None for key, value in readings.items()})


def physical_disks():
    command = ['lsblk', '--json', '--bytes', '--nodeps', '--output', 'NAME,PATH,TYPE,MODEL,SIZE,ROTA,TRAN,STATE']
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                timeout=5, check=True)
        devices = object_fields(json.loads(result.stdout)).get('blockdevices')
        if not isinstance(devices, list):
            raise ValueError('Expected a block device list')
    except FileNotFoundError:
        return dict(status='unsupported', detail='lsblk is unavailable. Install util-linux.', disks=[])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return dict(status='unavailable', detail='Linux block device inventory could not be read.', disks=[])

    disks = []
    smartctl = shutil.which('smartctl')
    deadline = time.monotonic() + 15
    for device in devices:
        device = object_fields(device)
        name, path = device.get('name'), device.get('path')
        if (device.get('type') != 'disk' or not isinstance(name, str) or name.startswith(('ram', 'zram'))
                or not isinstance(path, str) or not path.startswith('/dev/')):
            continue
        size, rotational = device.get('size'), device.get('rota')
        disk = dict(name=device.get('model') or name, id=name, bus=device.get('tran') or 'Unknown',
                    size_gib=size / 2**30 if valid_number(size, 0) else None, operational=device.get('state'),
                    media_type='HDD' if rotational is True else 'SSD' if rotational is False else 'Unknown',
                    health='Unknown', temperature=None, read_errors=None, write_errors=None, media_errors=None, wear=None)
        remaining = deadline - time.monotonic()
        if smartctl and remaining > 0:
            disk.update(smart_readings(smartctl, device, min(3, remaining)))
        disks.append(disk)
    return dict(status='ok', disks=disks)


class Disks:
    def __init__(self):
        self.capacity_at = 0
        self.drives = []
        self.previous = None

    def collect(self):
        now = time.monotonic()
        try:
            observed = psutil.disk_io_counters(perdisk=True, nowrap=False) or {}
        except (OSError, NotImplementedError):
            observed = {}
        # A device symlink excludes partitions and stacked devices such as dm, md, and loop.
        counters = {name: reading for name, reading in observed.items()
                    if (BLOCK_DEVICES / name.replace('/', '!') / 'device').exists()}
        read = write = None
        if counters and self.previous:
            at, old = self.previous
            if now > at and counters.keys() == old.keys():
                read = disk_rate(counters, old, 'read_bytes', now - at)
                write = disk_rate(counters, old, 'write_bytes', now - at)
        self.previous = (now, counters) if counters else None
        if now >= self.capacity_at:
            drives = []
            partitions = psutil.disk_partitions(all=False)
            if not any(partition.mountpoint == '/' for partition in partitions):
                partitions.extend(partition for partition in psutil.disk_partitions(all=True) if partition.mountpoint == '/')
            for partition in partitions:
                if partition.fstype in {'', 'iso9660', 'squashfs', 'udf'}:
                    continue
                try:
                    usage = psutil.disk_usage(partition.mountpoint)
                    drives.append(dict(drive=partition.device, mountpoint=partition.mountpoint,
                                       name=partition.mountpoint, filesystem=partition.fstype,
                                       total=usage.total / 2**30, used=usage.used / 2**30,
                                       free=usage.free / 2**30, percent=usage.percent, unit='GiB'))
                except (OSError, PermissionError):
                    continue
            self.drives = drives
            self.capacity_at = now + 60
        return dict(drives=self.drives, read_mib_s=read, write_mib_s=write, throughput_scope='All physical disks combined')


def disk_rate(current, previous, field, elapsed):
    deltas = []
    for name, counters in current.items():
        value, old = getattr(counters, field), getattr(previous[name], field)
        if not valid_number(old, 0) or not valid_number(value, old):
            return None
        deltas.append(value - old)
    return sum(deltas) / elapsed / 2**20
