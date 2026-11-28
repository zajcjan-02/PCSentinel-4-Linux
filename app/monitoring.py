import copy
import logging
import threading
import time

from .alerts import Alerts
from .disks import Disks, physical_disks
from .gpu import GPU
from .hardware_sensors import HardwareSensors
from .linux_events import collect_events
from .metrics import fresh, mark_stale, metric
from .system import System

log = logging.getLogger('sentinel')


class Monitor:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self.gpu = GPU()
        self.system = System()
        self.disks = Disks()
        self.sensors = HardwareSensors()
        self.alerts = Alerts(self.emit)
        self.stop_event = threading.Event()
        self.refresh_event = threading.Event()
        self.optional_refresh = threading.Event()
        self.lock = threading.Lock()
        self.errors_lock = threading.Lock()
        self.snapshot = None
        self.snapshot_at = None
        self.errors = {}
        self.slow = dict(hwmon=dict(status='pending', sensors=[], mapped={}),
                         linux=dict(status='pending'), physical_disks=dict(status='pending', disks=[]))
        self.due = {}
        self.database_status = 'ok'
        self.database_last_write = None
        self.gpu_missing_samples = 0
        self.gpu_missing_reported = False
        self.gpu_missing_last_alert = -1e20
        self.thread = None
        self.optional_thread = None
        self.optional_due = {}
        self.gpu_ids = set()

    def emit(self, *args, **kwargs):
        try:
            self.store.event(*args, **kwargs)
        except Exception:
            log.error('Could not record monitoring event', exc_info=True)

    def problem(self, component, message):
        with self.errors_lock:
            previous = self.errors.get(component)
            if previous == message:
                return
            if message:
                self.errors[component] = message
            elif previous:
                self.errors.pop(component, None)
        if message:
            log.warning('%s: %s', component, message)
            self.emit('monitoring', component, 'warning', message)
        elif previous:
            self.emit('monitoring', component, 'info', 'Monitoring recovered', dict(recovery=True))

    def start(self):
        optional = threading.Thread(target=self.run_optional, name='sentinel-optional-providers', daemon=True)
        optional.start()
        self.optional_thread = optional
        sampler = threading.Thread(target=self.run, name='sentinel-sampler', daemon=True)
        sampler.start()
        self.thread = sampler

    def request_refresh(self):
        self.refresh_event.set()
        self.optional_refresh.set()

    def stop(self):
        self.stop_event.set()
        if self.thread is None:
            self.gpu.close()
        deadline = time.monotonic() + 45
        for worker in (self.thread, self.optional_thread):
            if worker is not None:
                worker.join(timeout=max(0, deadline - time.monotonic()))
                if worker.is_alive():
                    log.warning('Worker %s still stopping after the shutdown timeout', worker.name)

    def run(self):
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                try:
                    self.sample()
                except Exception as error:
                    self.problem('Sampling loop', type(error).__name__)
                self.stop_event.wait(max(.05, self.settings.preferences.sample_interval - (time.monotonic() - started)))
        finally:
            self.gpu.close()

    def run_optional(self):
        while not self.stop_event.is_set():
            try:
                self.optional()
                self.problem('Optional provider loop', '')
            except Exception as error:
                self.problem('Optional provider loop', type(error).__name__)
            self.stop_event.wait(1)

    def optional(self):
        if self.optional_refresh.is_set():
            self.optional_refresh.clear()
            self.optional_due.clear()
        p, now = self.settings.preferences, time.monotonic()
        jobs = [('hwmon', 10, lambda: self.sensors.collect(p)),
                ('linux', 60, collect_events), ('physical_disks', 300, physical_disks)]
        for name, interval, function in jobs:
            if self.stop_event.is_set():
                return
            if now < self.optional_due.get(name, 0):
                continue
            try:
                value = function()
                if self.stop_event.is_set():
                    return
                value['checked_at'] = time.time()
                with self.lock:
                    self.slow[name] = value
                failed = value.get('status') in {'unavailable', 'backend_failure'}
                self.problem(name, value.get('detail', 'Provider unavailable') if failed else '')
                if name == 'linux':
                    for event in value.get('events', []):
                        self.emit('linux', event['source'], event['severity'], event['message'], event,
                                  ts=event['ts'], dedupe='linux:' + event['record_id'])
                if name == 'physical_disks':
                    disks = value.get('disks', [])
                    if value.get('status') == 'ok':
                        present = {'disk:' + str(disk['id']) for disk in disks}
                        with self.errors_lock:
                            removed = {key for key in self.errors if key.startswith('disk:')} - present
                        for key in removed:
                            self.problem(key, '')
                    for disk in disks:
                        bad = disk.get('health') == 'Failing' or any(
                            (disk.get(field) or 0) > 0 for field in ('read_errors', 'write_errors', 'media_errors'))
                        key = 'disk:' + str(disk.get('id'))
                        with self.errors_lock:
                            previous = self.errors.get(key)
                        if bad and not previous:
                            self.emit('alert', str(disk.get('name', 'Disk')), 'critical', 'Disk health warning', disk)
                        self.problem(key, 'Disk health warning' if bad else '')
            except Exception as error:
                with self.lock:
                    self.slow[name] = dict(status='backend_failure', detail=type(error).__name__, checked_at=time.time())
                self.problem(name, type(error).__name__)
            self.optional_due[name] = time.monotonic() + interval

    def sample(self):
        if self.refresh_event.is_set():
            self.refresh_event.clear()
            self.gpu.refresh()
        p = self.settings.preferences
        # Fast sensors are collected before optional providers, and retain their own timestamps.
        started_at = time.time()
        result = dict(ts=started_at)
        for name, function in [('gpu', self.gpu.collect), ('system', self.system.collect), ('storage', self.disks.collect)]:
            try:
                value = function()
                if self.stop_event.is_set():
                    return
                if name == 'system':
                    result.update(value)
                else:
                    result[name] = value
                failed = value.get('status') == 'backend_failure' or name == 'gpu' and value.get('status') == 'ok'
                self.problem(name, value.get('detail', '') if failed else '')
            except Exception as error:
                result[name] = dict(status='backend_failure', detail=type(error).__name__)
                self.problem(name, 'Collection failed: ' + type(error).__name__)
        with self.lock:
            result.update(copy.deepcopy(self.slow))
        result['ts'] = time.time()
        sampled_at = time.monotonic()
        mapped = result['hwmon'].get('mapped', {})
        package = mapped.get('cpu_package')
        if package and package.get('unit') != '°C':
            package = metric(unit='°C', status='unavailable', detail='CPU package mapping must refer to a °C sensor')
        result.setdefault('cpu', {})['temperature'] = package or metric(
            unit='°C', status='unavailable', detail='CPU package temperature is unavailable. Check Linux sensor mappings.')
        for device in result.get('gpu', {}).get('devices', []):
            for field in ('hotspot', 'memory_temperature', 'fan_rpm'):
                mapping = mapped.get('gpu.' + device['id'] + '.' + field)
                if mapping and fresh(mapping, result['ts'], 30) and mapping['unit'] == device['metrics'][field]['unit']:
                    device['metrics'][field] = mapping
        self.alerts.evaluate(result, p)
        result['active_alerts'] = self.alerts.active()
        temperatures = [d['metrics']['temperature'] for d in result.get('gpu', {}).get('devices', [])]
        gpu_missing = result.get('gpu', {}).get('status') != 'ok' or any(not fresh(r, time.time(), max(10, p.sample_interval * 3)) for r in temperatures)
        self.problem('GPU temperature', 'Fresh GPU temperature telemetry unavailable' if gpu_missing else '')
        self.gpu_missing_samples = self.gpu_missing_samples + 1 if gpu_missing else 0
        if self.gpu_missing_samples >= p.confirmation_samples:
            if not self.gpu_missing_reported and sampled_at - self.gpu_missing_last_alert >= p.cooldown_seconds:
                self.emit('alert', 'GPU telemetry', 'warning',
                          'GPU core temperature monitoring unavailable; GPU safety cannot be established.',
                          dict(recovery=False))
                self.gpu_missing_last_alert = sampled_at
            self.gpu_missing_reported = True
        elif not gpu_missing and self.gpu_missing_reported:
            self.emit('alert', 'GPU telemetry', 'info', 'Fresh GPU telemetry recovered', dict(recovery=True))
            self.gpu_missing_reported = False
        gpu = result.get('gpu', {})
        if gpu.get('status') != 'backend_failure':
            current_ids = {device['id'] for device in gpu.get('devices', [])}
            for gpu_id in self.gpu_ids - current_ids:
                self.problem(gpu_id, '')
            self.gpu_ids = current_ids
        for device in gpu.get('devices', []):
            unavailable = [key for key, r in device['metrics'].items() if r['status'] == 'unavailable']
            self.problem(device['id'], 'Temporarily unavailable GPU sensors: ' + ', '.join(unavailable) if unavailable else '')
        if self.stop_event.is_set():
            return
        self.persist(result)
        self.problem('Sampling loop', '')
        with self.errors_lock:
            result['errors'] = copy.deepcopy(self.errors)
        result['health'] = 'critical' if any(a['severity'] == 'critical' for a in result['active_alerts']) else 'warning' if result['active_alerts'] else 'degraded' if gpu_missing or result['errors'] else 'normal'
        result['database'] = dict(status=self.database_status, last_write=self.database_last_write)
        with self.lock:
            self.snapshot = result
            self.snapshot_at = sampled_at

    def persist(self, result):
        values = {}
        for component, fields in [('cpu', ('utilization', 'clock')), ('ram', ('used', 'percent', 'available', 'swap_used'))]:
            for field in fields:
                values[component + '.' + field] = result.get(component, {}).get(field)
        temp = result.get('cpu', {}).get('temperature')
        values['cpu.temperature'] = temp['value'] if fresh(temp, result['ts'], 30) else None
        for device in result.get('gpu', {}).get('devices', []):
            for name, reading in device['metrics'].items():
                values['gpu.' + device['id'] + '.' + name] = reading['value'] if fresh(reading, result['ts'], 30) else None
        for name in ('read_mib_s', 'write_mib_s'):
            values['storage.' + name] = result.get('storage', {}).get(name)
        try:
            self.store.insert(result['ts'], values)
            if time.monotonic() >= self.due.get('retention', 0):
                p = self.settings.preferences
                self.store.retain(p.full_retention_days, p.summary_retention_days)
                self.due['retention'] = time.monotonic() + 3600
            self.database_status = 'ok'
            self.database_last_write = result['ts']
            self.problem('SQLite', '')
        except Exception as error:
            self.database_status = 'error'
            self.problem('SQLite', 'Telemetry write failed: ' + type(error).__name__)

    def current(self):
        with self.lock:
            result = copy.deepcopy(self.snapshot)
            sampled_at = self.snapshot_at
        now = time.time()
        if result is None:
            return dict(status='starting', server_time=now, ts=None, errors={})
        p = self.settings.preferences
        age = max(0, time.monotonic() - sampled_at)
        stale = age > max(10, p.sample_interval * 3)
        for device in result.get('gpu', {}).get('devices', []):
            for reading in device['metrics'].values():
                max_age = 30 if 'driver' in reading else max(10, p.sample_interval * 3)
                mark_stale(reading, now, max_age)
            mark_stale(device.get('processes'), now, max(20, p.sample_interval * 3))
        mark_stale(result.get('hwmon', {}), now, 30)
        mark_stale(result.get('cpu', {}).get('temperature'), now, 30)
        result.update(server_time=now, age_seconds=age, sample_interval=p.sample_interval,
                      status='stale' if stale else 'degraded' if result['errors'] or result['database']['status'] != 'ok' else 'connected')
        return result
