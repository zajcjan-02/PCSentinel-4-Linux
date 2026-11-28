import time

import pynvml as nvml

from .metrics import metric, valid_number


NVML_UINT_MAX = 2**32 - 1
NVML_ULL_MAX = 2**64 - 1


def text(value):
    return value.decode(errors='replace') if isinstance(value, bytes) else str(value)


class GPU:
    def __init__(self, backend=None):
        self.n = backend or nvml
        self.initialized = False
        self.devices = []
        self.unsupported = set()
        self.retry_at = 0
        self.enumerate_at = 0
        self.error = ''
        self.discovery_error = ''
        self.process_at = 0
        self.process_cache = {}

    def initialize(self):
        try:
            if not self.initialized:
                self.n.nvmlInit()
                self.initialized = True
            devices = []
            self.discovery_error = ''
            for index in range(self.n.nvmlDeviceGetCount()):
                try:
                    handle = self.n.nvmlDeviceGetHandleByIndex(index)
                    devices.append(dict(handle=handle, id=text(self.n.nvmlDeviceGetUUID(handle)),
                                        name=text(self.n.nvmlDeviceGetName(handle))))
                except (nvml.NVMLError_NoPermission, nvml.NVMLError_NotFound, nvml.NVMLError_GpuIsLost) as error:
                    self.discovery_error = type(error).__name__
            old_ids = {d['id'] for d in self.devices}
            ids = {d['id'] for d in devices}
            if ids != old_ids:
                self.unsupported = {entry for entry in self.unsupported if entry[0] in ids}
                self.process_cache = {key: value for key, value in self.process_cache.items() if key in ids}
                self.process_at = 0
            self.devices = sorted(devices, key=lambda d: ('5090' not in d['name'], d['name'], d['id']))
            self.enumerate_at = time.monotonic() + 30
            self.error = ''
            return True
        except Exception as error:
            self.error = type(error).__name__
            self.close()
            self.retry_at = time.monotonic() + 30
            return False

    def close(self):
        if self.initialized:
            try:
                self.n.nvmlShutdown()
            except Exception:
                pass
        self.initialized = False
        self.devices = []
        self.unsupported.clear()
        self.process_cache.clear()
        self.process_at = 0

    def refresh(self):
        self.close()
        self.retry_at = 0

    def query(self, device, key, unit, function):
        cache_key = (device['id'], key)
        if cache_key in self.unsupported:
            return metric(unit=unit, status='unsupported', detail='Not supported by this driver/device')
        try:
            value = function()
            if unit in {'°C', '%', 'W', 'MHz', 'RPM'}:
                maximum = 100 if unit == '%' and key != 'fan' else NVML_UINT_MAX - 1
                if not valid_number(value, 0, maximum):
                    value = None
            if key in {'throttle_mask', 'legacy_throttle'} and (
                    not isinstance(value, int) or not valid_number(value, 0, NVML_ULL_MAX - 1)):
                value = None
            return metric(value, unit)
        except (AttributeError, self.n.NVMLError_NotSupported, self.n.NVMLError_FunctionNotFound):
            self.unsupported.add(cache_key)
            return metric(unit=unit, status='unsupported', detail='Not supported by this driver/device')
        except Exception as error:
            if isinstance(error, (self.n.NVMLError_Uninitialized, self.n.NVMLError_GpuIsLost, self.n.NVMLError_DriverNotLoaded)):
                self.error = type(error).__name__
            return metric(unit=unit, status='unavailable', detail=type(error).__name__)

    def collect(self):
        if not self.initialized or time.monotonic() >= self.enumerate_at:
            if time.monotonic() < self.retry_at or not self.initialize():
                return dict(status='backend_failure', detail=self.error, devices=[])
        devices = []
        get_processes = time.monotonic() >= self.process_at
        for device in self.devices:
            n, handle = self.n, device['handle']
            result = dict(id=device['id'], name=device['name'], metrics={})
            m = result['metrics']
            q = lambda key, unit, function: self.query(device, key, unit, function)
            m['temperature'] = q('temperature', '°C', lambda: n.nvmlDeviceGetTemperature(handle, n.NVML_TEMPERATURE_GPU))
            rates = q('utilization_rates', '', lambda: n.nvmlDeviceGetUtilizationRates(handle))
            for key, attribute in [('utilization', 'gpu'), ('memory_controller', 'memory')]:
                value = getattr(rates['value'], attribute, None)
                m[key] = metric(value if valid_number(value, 0, 100) else None, '%',
                                status=rates['status'] if rates['status'] != 'ok' else None,
                                detail=rates['detail'], at=rates['at'])
            memory = q('memory', 'GiB', lambda: n.nvmlDeviceGetMemoryInfo(handle))
            total = getattr(memory['value'], 'total', None)
            used = getattr(memory['value'], 'used', None)
            has_total = valid_number(total, 1, NVML_ULL_MAX - 1)
            has_used = has_total and valid_number(used, 0, total)
            memory_status = memory['status'] if memory['status'] != 'ok' else None
            m['vram_total'] = metric(total / 2**30 if has_total else None, 'GiB', memory_status, memory['detail'], memory['at'])
            m['vram_used'] = metric(used / 2**30 if has_used else None, 'GiB', memory_status, memory['detail'], memory['at'])
            m['vram_percent'] = metric(used / total * 100 if has_used else None, '%', memory_status, memory['detail'], memory['at'])
            for key, getter in [('power', 'nvmlDeviceGetPowerUsage'), ('power_limit', 'nvmlDeviceGetPowerManagementLimit')]:
                reading = q(key, '', lambda: getattr(n, getter)(handle))
                value = reading['value']
                m[key] = metric(value / 1000 if valid_number(value, 0, NVML_UINT_MAX - 1) else None, 'W',
                                status=reading['status'] if reading['status'] != 'ok' else None,
                                detail=reading['detail'], at=reading['at'])
            m['clock'] = q('clock', 'MHz', lambda: n.nvmlDeviceGetClockInfo(handle, n.NVML_CLOCK_GRAPHICS))
            m['memory_clock'] = q('memory_clock', 'MHz', lambda: n.nvmlDeviceGetClockInfo(handle, n.NVML_CLOCK_MEM))
            m['fan'] = q('fan', '%', lambda: n.nvmlDeviceGetFanSpeed(handle))
            m['pstate'] = q('pstate', '', lambda: n.nvmlDeviceGetPerformanceState(handle))
            state = m['pstate']['value']
            if m['pstate']['status'] == 'ok':
                m['pstate'].update(value=f'P{state}' if isinstance(state, int) and valid_number(state, 0, 15) else None)
                if m['pstate']['value'] is None:
                    m['pstate']['status'] = 'unavailable'
            m['throttle_mask'] = q('throttle_mask', '', lambda: n.nvmlDeviceGetCurrentClocksEventReasons(handle))
            if m['throttle_mask']['status'] == 'unsupported':
                m['throttle_mask'] = q('legacy_throttle', '', lambda: n.nvmlDeviceGetCurrentClocksThrottleReasons(handle))
            flags = [('gpu_idle', 'Idle'), ('applications_clocks_setting', 'Application clocks'),
                     ('sw_power_cap', 'Power cap'), ('hw_slowdown', 'Hardware slowdown'),
                     ('sync_boost', 'Sync boost'), ('sw_thermal_slowdown', 'Software thermal slowdown'),
                     ('hw_thermal_slowdown', 'Hardware thermal slowdown'), ('hw_power_brake_slowdown', 'Power brake'),
                     ('display_clock_setting', 'Display clocks')]
            mask = m['throttle_mask']['value']
            result['clock_reasons'] = [label for flag, label in flags if mask is not None and mask & getattr(n, 'nvmlClocksEventReason_' + flag, getattr(n, 'nvmlClocksThrottleReason_' + flag, 0))]
            for key, function in [('encoder', 'nvmlDeviceGetEncoderUtilization'), ('decoder', 'nvmlDeviceGetDecoderUtilization')]:
                m[key] = q(key, '%', lambda function=function: getattr(n, function)(handle)[0])
            m['fan_rpm'] = q('fan_rpm', 'RPM', lambda: n.nvmlDeviceGetFanSpeedRPM(handle))
            # Consumer NVML does not provide a documented universal hotspot sensor.
            m['hotspot'] = metric(unit='°C', status='unsupported', detail='Map an identified Linux hardware sensor if exposed')
            m['memory_temperature'] = q('memory_temperature', '°C', lambda: self.memory_temperature(handle))
            if get_processes:
                process = q('processes', '', lambda: [dict(pid=p.pid,
                    vram_gib=p.usedGpuMemory / 2**30 if isinstance(p.usedGpuMemory, int) and 0 <= p.usedGpuMemory < 2**60 else None)
                    for p in n.nvmlDeviceGetComputeRunningProcesses(handle)])
                self.process_cache[device['id']] = process
            result['processes'] = self.process_cache.get(device['id'], metric(status='unavailable'))
            devices.append(result)
        if get_processes:
            self.process_at = time.monotonic() + 10
        if self.error:
            self.close()
            self.retry_at = time.monotonic() + 30
            return dict(status='backend_failure', detail=self.error, devices=devices)
        return dict(status='ok' if devices else 'unavailable',
                    detail=self.discovery_error or ('' if devices else 'No NVIDIA GPUs detected'), devices=devices)

    def memory_temperature(self, handle):
        n = self.n
        field = getattr(n, 'NVML_FI_DEV_MEMORY_TEMP')
        reading = n.nvmlDeviceGetFieldValues(handle, [field])[0]
        if reading.nvmlReturn != n.NVML_SUCCESS:
            raise n.NVMLError(reading.nvmlReturn)
        names = {n.NVML_VALUE_TYPE_UNSIGNED_INT: 'uiVal', n.NVML_VALUE_TYPE_UNSIGNED_LONG: 'ulVal',
                 n.NVML_VALUE_TYPE_UNSIGNED_LONG_LONG: 'ullVal', n.NVML_VALUE_TYPE_SIGNED_LONG_LONG: 'sllVal',
                 n.NVML_VALUE_TYPE_DOUBLE: 'dVal'}
        return getattr(reading.value, names[reading.valueType])
