# PC Sentinel for Linux

PC Sentinel is a self-hosted hardware monitor for Linux. Use the dashboard on the monitored PC or on another device on your LAN. The sampler keeps recording while the browser is closed, so you can compare load, temperature, and system events before an interruption.

The dashboard has live GPU, CPU, RAM, and storage cards, interactive history charts, temperature alerts, a Linux kernel event view, sensor mapping, and diagnostic ZIP export.

## Supported Linux distributions

The following x86-64 releases have passed installation, startup, sampling, dashboard, history, and diagnostic export checks. For rolling releases, the table identifies the base image snapshot used in the test.

| Distribution | Verified release | Install prerequisites |
| --- | --- | --- |
| Debian | 12 (bookworm), 13 (trixie) | `sudo apt update && sudo apt install python3-venv util-linux ca-certificates` |
| Ubuntu | 24.04 LTS, 26.04 LTS, 26.10 | `sudo apt update && sudo apt install python3-venv util-linux ca-certificates` |
| Fedora Linux | 44, 45 | `sudo dnf install python3 python3-pip util-linux` |
| Red Hat Enterprise Linux | 10.0 userspace, verified in Red Hat UBI 10.0 with updated packages | `sudo dnf install python3 python3-pip util-linux` |
| Arch Linux | Snapshot `20261122.0.629543`, updated with `pacman -Syu` | `sudo pacman -Syu --needed python python-pip util-linux` |
| openSUSE | Leap 16.0, Tumbleweed snapshot `20261125` | `sudo zypper install python3 python3-pip util-linux` |

The distribution checks ran in containers. On Ubuntu 24.04 LTS under WSL 2, a hardware smoke test also verified temperature, utilization, and VRAM on an NVIDIA RTX 5090. On any distribution, individual readings depend on the host's drivers, exposed sensors, and device or journal permissions. [Validation report](docs/CROSS_PLATFORM_VALIDATION.md)

## Installation

Install the prerequisites for your distribution from the table above and run PC Sentinel as your normal user. Setup uses Bash and requires `python3` to be version 3.11 or later with `venv` and pip. Debian 11 and Ubuntu 22.04 LTS fall below that minimum with their default interpreters (Python 3.9 and 3.10 respectively). [Debian 11 Python package](https://packages.debian.org/bullseye/python3), [Ubuntu 22.04 release notes](https://discourse.ubuntu.com/t/jammy-jellyfish-release-notes/24668)

From this directory, run the following commands in a terminal:

```bash
bash ./setup.sh
bash ./start.sh
```

Setup creates `.venv`, installs `requirements.txt`, copies the public configuration template to `.env` if needed, and prompts for an administrator password of 12–256 characters. It stores only a salted scrypt password hash in `data/admin.json`. Setup makes the data directory private to the current user and restricts the password file and `.env` to owner access. Use a local Linux filesystem with POSIX permissions for the checkout and data.

Open `http://127.0.0.1:8765` and sign in. Press Ctrl+C in the server terminal to stop. To set a new password and revoke existing sessions, run `bash ./setup.sh --password`. One process owns the data-directory lock. Run one worker with reload disabled.

### LAN access

The default listener binds to `0.0.0.0:8765`. On another device on the same trusted network, use the LAN URL shown at startup, or find the host's IPv4 address with `ip -4 address` and open `http://<PC-LAN-IP>:8765`. If you use a local DNS alias, add it to `MONITOR_ALLOWED_HOSTS`. If your firewall blocks the connection, allow the configured TCP port from your local subnet. To limit access to the host itself, set `MONITOR_HOST=127.0.0.1` and restart.

### Hardware and system providers

| Provider | Data collected |
| --- | --- |
| `psutil` and `/proc/cpuinfo` | CPU identification and per-thread utilization, clocks where available, process CPU shares, RAM, swap, mounted filesystem capacity, and combined disk throughput |
| NVIDIA NVML | GPU utilization, core temperature, VRAM usage and capacity, power and clocks, fans, performance state, and supported video engine and process readings |
| Linux `hwmon` | Kernel-exposed temperatures, fan speeds, voltages, and power readings |
| `lsblk` and optional `smartctl` | Block disk inventory and, when supported and accessible, SMART health, temperature, error counters, and wear |
| `journalctl` | Up to 100 recent kernel warnings and errors from the previous 24 hours, subject to local journal access and retention |

NVIDIA telemetry needs a compatible installed driver and its NVML library. AMD and Intel devices can expose individual sensors through `hwmon`. GPU utilization, VRAM, and the GPU selector are backed by NVIDIA NVML. If no NVIDIA device can be read, the other collectors continue.

The `hwmon` scanner uses read-only values. It can select an unambiguous Intel `coretemp` package channel or AMD `k10temp` Tdie/Tctl channel automatically. For other layouts, open **Settings → Available sensor IDs & mapping help**, confirm the sensor's label and unit, and save its ID. Supported keys include `cpu_package`, `cpu_power`, `cpu_fan`, and `gpu.<UUID>.hotspot`, `gpu.<UUID>.memory_temperature`, and `gpu.<UUID>.fan_rpm`. The underlying device path is used in place of the dynamically assigned `hwmonN` directory. An explicit mapping can need updating after a driver or hardware change. [Kernel hwmon ABI](https://docs.kernel.org/hwmon/sysfs-interface.html)

Install `smartmontools` through your distribution's package manager if you want SMART readings. PC Sentinel uses the permissions of its own process and makes no elevation requests. The monitor asks supported SATA or SCSI disks to skip queries in standby. SMART access and standby behavior depend on the drive and controller. Missing SMART access still leaves drive inventory and filesystem capacity available. [smartctl manual](https://github.com/smartmontools/smartmontools/blob/main/src/smartctl.8.in)

Kernel event collection requires readable systemd journal files. On minimal installs, restricted accounts, WSL, and containers, the journal or physical hardware may be unavailable. The dashboard reports provider status and keeps the other collectors running. [journalctl documentation](https://www.freedesktop.org/software/systemd/man/latest/journalctl.html)

## Configuration

Startup loads `.env` from this directory. Exported environment variables take precedence. Dashboard preferences persist to `data/settings.json` and take precedence over the preference defaults in `.env`.

| Setting | Default and purpose |
| --- | --- |
| `MONITOR_HOST`, `MONITOR_PORT` | `0.0.0.0`, `8765` |
| `MONITOR_ALLOWED_HOSTS` | Optional comma-separated trusted hostnames or addresses |
| `SENTINEL_DATA_DIR` | Defaults to this project's `data/`. Use a dedicated absolute directory for a custom location. |
| `COOKIE_SECURE` | `false`. Set to `true` with HTTPS. |
| `SAMPLE_INTERVAL` | `2` seconds. Configurable within 1–60 seconds. |
| `FULL_RETENTION_DAYS`, `SUMMARY_RETENTION_DAYS` | `7` days for full samples and `30` days for minute summaries and events |
| `HWMON_ENABLED` | `true`. Enable the local kernel sensor provider. |

For optional start at sign-in on systemd distributions, place the following unit in `~/.config/systemd/user/pcsentinel.service`, substituting the actual checkout path:

```ini
[Unit]
Description=PC Sentinel hardware monitor

[Service]
ExecStart=/usr/bin/env bash %h/PCSentinel-Linux/start.sh
Restart=on-failure

[Install]
WantedBy=default.target
```

Activate it with `systemctl --user daemon-reload` and `systemctl --user enable --now pcsentinel.service`.

## Architecture

```mermaid
flowchart LR
    Fast["psutil and NVIDIA NVML"] --> Sampler["Sampler thread"]
    Slow["hwmon, journalctl, lsblk, SMART"] --> Providers["Provider thread"]
    Providers --> Sampler
    Sampler --> Snapshot["Live snapshot"]
    Sampler --> SQLite[("SQLite samples, minute summaries, events")]
    Snapshot --> API["FastAPI / Uvicorn"]
    SQLite --> API
    API <--> Dashboard["HTML, CSS, JavaScript and Canvas"]
```

One Uvicorn process serves the dashboard and API. Sample writes and minute summaries are committed together in SQLite WAL mode. History includes means and min/max values, and missing readings appear as gaps. The optional provider thread polls `hwmon` every 10 seconds, kernel events every minute, and physical disks every five minutes. The monitor rotates `data/sentinel.log` at 2 MB with three backups.

| Endpoint | Purpose |
| --- | --- |
| `GET /`, `GET /static/…`, `GET /health` | Dashboard assets and process health |
| `GET /api/session`, `POST /api/login`, `POST /api/logout` | Administrator session and CSRF handling |
| `GET /api/live` | Current readings, provider status, alerts, and heartbeat |
| `GET /api/history` | Bounded history, with `seconds`, `end`, and `points` |
| `GET /api/events` | Events with optional `kind` (`alert`, `linux`, `monitoring`, or `control`), `seconds`, and `limit` |
| `GET /api/settings`, `POST /api/settings` | Read or update monitoring preferences |
| `POST /api/sensors/refresh` | Rediscover sensors and reinitialize NVML |
| `GET /api/export` | Export telemetry, hardware snapshot, history, and events as a ZIP |

Monitoring and export endpoints require an authenticated session. POST requests require the session's `X-CSRF-Token`.

## Security and troubleshooting

- Use a trusted LAN or a loopback bind. Plain HTTP carries credentials, cookies, and telemetry without encryption. Keep the service off the public internet. For encrypted access, launch one Uvicorn worker with a certificate trusted by your browser and set `COOKIE_SECURE=true`.
- Keep `.env`, `data/`, and `reports/` private. Diagnostic exports can include host, process, mount, drive, sensor, and journal identifiers. Review exports before sharing.
- If GPU readings are missing, check `nvidia-smi` and confirm the Python process can load the driver's NVML library. Then choose **Rediscover sensors**. WSL can expose a subset of the driver's NVML readings.
- If temperatures are missing, inspect `/sys/class/hwmon` and verify the selected mapping. A sensor needs a supported kernel driver and read access. SMART also depends on block device permissions.
- If history stops recording, check data-directory permissions, free space, and `data/sentinel.log`. A powered-off or frozen system cannot collect telemetry. Kernel events need context to determine the cause of an interruption.

## Project layout and tests

```text
app/                   Sampler, Linux providers, SQLite storage, auth, and API
app/static/            Dashboard HTML, CSS, and JavaScript
tests/                 Offline collectors, storage, and API tests
tools/smoke_test.py    Live sampler, HTTP, and export checks
setup.sh, start.sh     Linux entry points
.env.example           Public configuration template
requirements*.txt      Install requirements and pinned dependency set
```

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pip check
SMOKE_PORT=18767 .venv/bin/python -m tools.smoke_test
```

The smoke test uses a temporary administrator account and data store and places local diagnostic artifacts in `reports/`. Add `--require-gpu` to require NVIDIA temperature, utilization, and VRAM during the smoke test.

The testing guide includes the cross-distribution runner and optional hardware checks. [Testing guide](docs/TESTING.md)
