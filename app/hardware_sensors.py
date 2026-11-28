import re
import time
from collections import defaultdict
from pathlib import Path

from .metrics import metric, valid_number


SENSOR_TYPES = {
    'temp': ('Temperature', '°C', 1000),
    'fan': ('Fan', 'RPM', 1),
    'in': ('Voltage', 'V', 1000),
    'power': ('Power', 'W', 1_000_000),
}
CHANNEL = re.compile(r'(temp|fan|in|power)([0-9]+)_(input|average)')


def read_text(path):
    try:
        return path.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        return ''


class HardwareSensors:
    def __init__(self, root=Path('/sys/class/hwmon')):
        self.root = root

    def collect(self, preferences):
        if not preferences.hwmon_enabled:
            return dict(status='disabled', detail='Linux hardware sensors are disabled in Settings.', sensors=[], mapped={})

        sensors = []
        aliases = defaultdict(list)
        for chip in sorted(self.root.glob('hwmon*')):
            driver = read_text(chip / 'name')
            if not driver:
                continue
            # The underlying device path excludes the arbitrary hwmon enumeration index.
            try:
                parent = chip.resolve(strict=True).parent
                channels = sorted(chip.iterdir())
            except OSError:
                continue
            device_id = str(parent.parent if parent.name == 'hwmon' else parent).removeprefix('/sys/')
            old_device_id = str(parent.parent).removeprefix('/sys/')
            for path in channels:
                channel = CHANNEL.fullmatch(path.name)
                if not channel:
                    continue
                kind, index, mode = channel.groups()
                if mode == 'average' and kind != 'power':
                    continue
                sensor_type, unit, scale = SENSOR_TYPES[kind]
                name = read_text(chip / f'{kind}{index}_label') or f'{kind}{index}'
                if mode == 'average':
                    name += ' (average)'
                try:
                    value = int(read_text(path)) / scale
                except (ValueError, OverflowError):
                    value = None
                if (kind == 'fan' and not valid_number(value, 0)
                        or kind == 'temp' and not valid_number(value, -273.15)):
                    value = None
                sensor = dict(id=f'{device_id}/{driver}/{path.name}', name=name,
                              path=f'{device_id} / {driver} / {name}', type=sensor_type,
                              driver=driver, **metric(value, unit))
                sensors.append(sensor)
                if old_device_id != device_id:
                    aliases[f'{old_device_id}/{driver}/{path.name}'].append(sensor)

        lookup = {sensor['id']: sensor for sensor in sensors}
        for identifier, candidates in aliases.items():
            if len(candidates) == 1:
                lookup.setdefault(identifier, candidates[0])
        mapped = {key: lookup.get(identifier, metric(status='unavailable', detail='Mapped sensor is unavailable'))
                  for key, identifier in preferences.sensor_mappings.items()}
        if 'cpu_package' not in mapped:
            packages = [s for s in sensors if s['status'] == 'ok' and s['unit'] == '°C' and
                        (s['driver'] == 'coretemp' and re.fullmatch(r'Package id [0-9]+', s['name']) or
                         s['driver'] == 'k10temp' and s['name'] in {'Tdie', 'Tctl'})]
            dies = {s['id'].rsplit('/', 1)[0] for s in packages if s['name'] == 'Tdie'}
            packages = [s for s in packages if s['name'] != 'Tctl' or s['id'].rsplit('/', 1)[0] not in dies]
            if len(packages) == 1:
                mapped['cpu_package'] = packages[0]

        if not sensors:
            return dict(status='unavailable', detail='No hardware sensors are exposed under /sys/class/hwmon.',
                        sensors=sensors, mapped=mapped)
        return dict(status='ok', sensors=sensors, mapped=mapped, at=time.time())
