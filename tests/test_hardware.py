import time
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pynvml
import pytest

from app.config import Preferences
from app.disks import Disks
from app.gpu import GPU
from app.metrics import fresh, mark_stale, metric
from app.system import System


def fake_nvml(count=1):
    backend = Mock(wraps=pynvml)
    for name in ('NVMLError_NotSupported','NVMLError_FunctionNotFound','NVMLError_Uninitialized','NVMLError_GpuIsLost','NVMLError_DriverNotLoaded'):
        setattr(backend,name,getattr(pynvml,name))
    for name in ('NVML_TEMPERATURE_GPU','NVML_CLOCK_GRAPHICS','NVML_CLOCK_MEM'):
        setattr(backend,name,getattr(pynvml,name))
    for name in dir(pynvml):
        if name.startswith('nvmlClocksEventReason_') or name.startswith('nvmlClocksThrottleReason_'):
            setattr(backend,name,getattr(pynvml,name))
    backend.nvmlInit = Mock()
    backend.nvmlShutdown = Mock()
    backend.nvmlDeviceGetCount.return_value = count
    backend.nvmlDeviceGetHandleByIndex.side_effect = lambda index:index
    backend.nvmlDeviceGetUUID.side_effect = lambda handle:'GPU-'+str(handle)
    backend.nvmlDeviceGetName.side_effect = lambda handle:'RTX 5090' if handle==1 else 'Other GPU'
    backend.nvmlDeviceGetTemperature.return_value = 55
    backend.nvmlDeviceGetUtilizationRates.return_value = SimpleNamespace(gpu=85,memory=42)
    backend.nvmlDeviceGetMemoryInfo.return_value = SimpleNamespace(used=8*2**30,total=32*2**30)
    backend.nvmlDeviceGetPowerUsage.return_value = 250000
    backend.nvmlDeviceGetPowerManagementLimit.return_value = 600000
    backend.nvmlDeviceGetClockInfo.return_value = 2100
    backend.nvmlDeviceGetFanSpeed.return_value = 35
    backend.nvmlDeviceGetFanSpeedRPM.return_value = 1000
    backend.nvmlDeviceGetPerformanceState.return_value = 0
    backend.nvmlDeviceGetCurrentClocksEventReasons.return_value = 0
    backend.nvmlDeviceGetEncoderUtilization.return_value = (0,1000)
    backend.nvmlDeviceGetDecoderUtilization.return_value = (0,1000)
    backend.nvmlDeviceGetComputeRunningProcesses.return_value = [SimpleNamespace(pid=123,usedGpuMemory=None)]
    backend.nvmlDeviceGetFieldValues.side_effect = pynvml.NVMLError_NotSupported()
    return backend


def test_nvml_lifecycle_multiple_gpu_and_units():
    n=fake_nvml(2); gpu=GPU(n)
    data=gpu.collect()
    assert len(data['devices'])==2
    assert data['devices'][0]['name']=='RTX 5090'
    m=data['devices'][0]['metrics']
    assert m['temperature']['value']==55
    assert m['power']['value']==250
    assert m['vram_used']['value']==8
    assert m['vram_percent']['value']==25
    assert m['memory_controller']['value']==42
    assert m['pstate']['value']=='P0'
    assert data['devices'][0]['processes']['value'][0]['vram_gib'] is None
    gpu.collect(); n.nvmlInit.assert_called_once()
    gpu.close(); gpu.close(); n.nvmlShutdown.assert_called_once()


def test_unsupported_is_cached_until_explicit_refresh():
    n=fake_nvml();n.nvmlDeviceGetFanSpeed.side_effect=pynvml.NVMLError_NotSupported()
    gpu=GPU(n)
    assert gpu.collect()['devices'][0]['metrics']['fan']['status']=='unsupported'
    gpu.collect();assert n.nvmlDeviceGetFanSpeed.call_count==1
    gpu.refresh();gpu.collect();assert n.nvmlDeviceGetFanSpeed.call_count==2
    gpu.close()


def test_transient_sensor_failure_does_not_remove_other_metrics():
    n=fake_nvml();n.nvmlDeviceGetTemperature.side_effect=[RuntimeError('temporary'),60]
    gpu=GPU(n)
    data=gpu.collect();assert data['devices'][0]['metrics']['temperature']['status']=='unavailable'
    assert data['devices'][0]['metrics']['power']['value']==250
    assert gpu.collect()['devices'][0]['metrics']['temperature']['value']==60
    gpu.close()


def test_backend_failure_backoff_and_recovery():
    n=fake_nvml();n.nvmlInit.side_effect=[pynvml.NVMLError_DriverNotLoaded(),None]
    gpu=GPU(n)
    assert gpu.collect()['status']=='backend_failure'
    gpu.collect();assert n.nvmlInit.call_count==1
    gpu.retry_at=0
    assert gpu.collect()['status']=='ok';gpu.close()


def test_gpu_lost_closes_backend_and_recovers():
    n=fake_nvml();n.nvmlDeviceGetTemperature.side_effect=[pynvml.NVMLError_GpuIsLost(),55]
    gpu=GPU(n);assert gpu.collect()['status']=='backend_failure'
    assert not gpu.initialized
    gpu.retry_at=0;assert gpu.collect()['status']=='ok';gpu.close()


def test_cpu_ram_and_capacity(monkeypatch):
    monkeypatch.setattr(psutil,'cpu_percent',lambda percpu=False:[10,30] if percpu else 20)
    monkeypatch.setattr(psutil,'cpu_freq',lambda:SimpleNamespace(current=4300))
    monkeypatch.setattr(psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,used=20*2**30,available=44*2**30,percent=31.25))
    monkeypatch.setattr(psutil,'swap_memory',lambda:SimpleNamespace(total=4*2**30,used=2*2**30,percent=50))
    monkeypatch.setattr(psutil,'process_iter',lambda *args:[])
    system=System();system.collect()
    data=system.collect();assert data['cpu']['utilization']==20
    assert data['ram']['total']==64;assert data['ram']['available']==44
    monkeypatch.setattr(psutil,'disk_partitions',lambda **kwargs:[SimpleNamespace(opts='',fstype='ext4',device='/dev/sda1',mountpoint='/')])
    monkeypatch.setattr(psutil,'disk_usage',lambda path:SimpleNamespace(total=100*2**30,used=40*2**30,free=60*2**30,percent=40))
    monkeypatch.setattr(psutil,'disk_io_counters',lambda **kwargs:None)
    data=Disks().collect();assert data['drives'][0]['free']==60


def test_stale_readings():
    r=metric(45,'°C',at=100)
    assert fresh(r,105);assert not fresh(r,120)
    mark_stale(r,120,10);assert r['status']=='stale';assert r['value']==45
