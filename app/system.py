import platform
import socket
import time
from pathlib import Path

import psutil

from .metrics import valid_number


def cpu_model():
    try:
        with Path('/proc/cpuinfo').open(encoding='utf-8', errors='replace') as cpuinfo:
            for line in cpuinfo:
                name, _, value = line.partition(':')
                if name.strip() in {'model name', 'Hardware'} and value.strip():
                    return value.strip()
    except OSError:
        pass
    return platform.processor() or platform.machine() or 'Unknown CPU'


class System:
    def __init__(self):
        self.identity = dict(hostname=socket.gethostname(), cpu_model=cpu_model(), os=platform.platform(),
                             physical_cores=psutil.cpu_count(logical=False), logical_cores=psutil.cpu_count(),
                             boot_time=psutil.boot_time())
        self.process_at = 0
        self.top = []
        self.process_count = 0
        self.tracked = {}
        self.cpu_ready = False

    def collect(self):
        try:
            utilization = psutil.cpu_percent()
            cores = psutil.cpu_percent(percpu=True)
            if not self.cpu_ready:
                # psutil's first interval is tracked per thread, so prime on the sampler.
                utilization, cores = None, [None] * len(cores)
                self.cpu_ready = True
        except (OSError, NotImplementedError):
            utilization, cores = None, []
            self.cpu_ready = False
        try:
            frequency = psutil.cpu_freq()
        except (OSError, NotImplementedError):
            frequency = None
        try:
            memory = psutil.virtual_memory()
        except (OSError, NotImplementedError):
            memory = None
        try:
            swap = psutil.swap_memory()
        except (OSError, NotImplementedError):
            swap = None
        if time.monotonic() >= self.process_at:
            processes = []
            current = {}
            cpu_count = psutil.cpu_count() or 1
            for process in psutil.process_iter(['pid', 'name']):
                try:
                    previous = self.tracked.get(process.pid)
                    if not process.is_running():
                        continue
                    # Keep a baseline only for the same process identity.
                    tracked = previous if previous == process else process
                    current[process.pid] = tracked
                    percent = tracked.cpu_percent() / cpu_count
                    if tracked is previous and process.pid != 0 and valid_number(percent, 0, 100):
                        processes.append(dict(pid=process.pid, name=process.info['name'], cpu_percent=round(percent, 1)))
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            self.tracked = current
            self.process_count = len(current)
            self.top = sorted(processes, key=lambda p: p['cpu_percent'], reverse=True)[:8]
            self.process_at = time.monotonic() + 10
        clock = frequency.current if frequency else None
        total = memory.total if memory and valid_number(memory.total, 1) else None
        available = memory.available if total is not None and valid_number(memory.available, 0, total) else None
        swap_total = swap.total if swap and valid_number(swap.total, 0) else None
        swap_used = swap.used if swap_total is not None and valid_number(swap.used, 0, swap_total) else None
        return dict(identity=self.identity, uptime_seconds=max(0, time.time() - self.identity['boot_time']),
                    cpu=dict(utilization=utilization if valid_number(utilization, 0, 100) else None,
                             cores=[value if valid_number(value, 0, 100) else None for value in cores],
                             clock=clock if valid_number(clock, minimum=1) else None, process_count=self.process_count,
                             top_processes=self.top),
                    ram=dict(total=total / 2**30 if total is not None else None,
                             used=(total - available) / 2**30 if available is not None else None,
                             available=available / 2**30 if available is not None else None,
                             percent=round((total - available) * 100 / total, 1) if available is not None else None,
                             swap_total=swap_total / 2**30 if swap_total is not None else None,
                             swap_used=swap_used / 2**30 if swap_used is not None else None,
                             swap_percent=(round(swap_used * 100 / swap_total, 1) if swap_total else 0)
                             if swap_used is not None else None,
                             pressure=('High' if available / total < .1 else 'Normal') if available is not None else None,
                             unit='GiB'))
