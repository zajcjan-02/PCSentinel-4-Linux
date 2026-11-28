# Testing PC Sentinel

## Test layers

| Layer | Entry point | Coverage |
| --- | --- | --- |
| Unit and deterministic telemetry | `tests/test_hardware.py`, `tests/test_linux_collectors.py`, `tests/test_reliability.py` | psutil and NVML inputs, cache/availability, interval arithmetic, hostile and partial provider data, disk resets, sensor identities, and alerts |
| Persistence and API integration | `tests/test_history_alerts.py`, `tests/test_web.py`, `tests/test_worker_api.py` | SQLite retention and export, authenticated API routes, simultaneous clients, startup and resource ownership failures, slow providers, and controlled failure responses |
| Dashboard logic | `tests/dashboard.test.cjs` | Actual JavaScript bundle with controlled DOM, Canvas and response timing fixtures |
| Optional host checks | `tests/test_native.py` | Readable NVIDIA NVML, `hwmon`, and block inventory, with explicit skips for absent capabilities |
| Live and endurance verification | `tools/smoke_test.py` | Loopback HTTP, independent sampling, login/CSRF, history, static assets and export integrity. Optional polling records CPU, RSS, threads, file descriptors, provider errors and API response times. |

Offline Python tests disallow outbound socket connections. Fixture examples include Intel and AMD CPU package channels, NVIDIA devices and driver failures, AMD/Intel graphics sensor channels, missing sensors, inaccessible devices, malformed command records, and delayed providers. AMD/Intel graphics fixtures test supplemental sensors. Containers and WSL exercise headless and virtualized environments.

## On Linux

Use Python 3.11 or later and Node.js 18 or later for dashboard tests. Node is only needed for validation. Run from the project root after following the install steps in the README.

```bash
.venv/bin/python -m pip check
.venv/bin/python -m pytest -q -rs
node --check app/static/app.js
node --test tests/dashboard.test.cjs
```

To exercise a fresh install and real launcher in a temporary checkout, run `bash tools/check_linux.sh`. It needs Bash, Python with `venv`, `setsid` from util-linux, Node.js, and access to the package index. It uses ports 18773 and 18774 on its current network namespace. The setup prompts use a generated disposable password and may emit Python's normal warning about a piped terminal. This does not use an existing account or database.

## Across Linux distributions

Use Docker with a Linux engine. The runner streams project source to a disposable container. Package installation happens inside that container and the application runs as an unprivileged user. It requires no device access, host filesystem mount, or published ports.

```bash
bash tools/test_matrix.sh
bash tools/test_matrix.sh debian fedora kali
```

This repeats the clean installation, pytest, Node, launch and shutdown, authenticated loopback sampling, and ZIP integrity checks. Image tags for rolling releases advance. Exact observed runtime and distribution versions are listed in the [validation report](CROSS_PLATFORM_VALIDATION.md).

## Optional physical hardware

Use a Linux test checkout as a normal user, with working drivers appropriate to the device. The following commands retain local verification artifacts in the ignored `reports/` directory.

```bash
PCSENTINEL_TEST_HARDWARE=1 .venv/bin/python -m pytest -m native -q -rs
SMOKE_PORT=18776 .venv/bin/python -m tools.smoke_test --require-gpu --endurance-seconds 120
```

Use the smoke test without `--require-gpu` for CPU-only or unsupported GPU systems. This check uses a temporary account and database even if the primary instance is running. The smoke test checks detected-interface binding from its own machine. Validate off-host LAN access with a second device when needed.

For the remaining physical checks:

1. Compare live NVIDIA readings to the driver's own monitor such as `nvidia-smi`, allowing for different sample times. Use a known workload that is already safe on that system. Verify a true idle zero and an unavailable sensor separately. Repeat on a second GPU if available.
2. Compare Linux package/board temperature, fan and voltage labels to `/sys/class/hwmon` or an existing sensor viewer. Test a laptop and a multi-socket or hybrid system where available. Reopen Settings after a reboot and confirm saved IDs still identify the intended channels.
3. Compare volume capacity with `df` and the physical inventory with `lsblk`. On a suitably authorized test host, compare SMART readings with your existing read-only diagnostic tools. Verify that removable-disk transitions produce an unavailable rate interval and that recovery restores valid rates. Leave drive permissions and settings unchanged.
4. For Windows 10, use the separate Windows edition in an isolated test checkout. Run `setup.ps1`, `start.ps1`, its pytest suite, and its hardware smoke test on an available supported system. Confirm Windows Event Log, LHM where installed, storage counters, and authentication. The Linux edition's static tests are not an operating-system startup substitute.
5. To check suspend and reboot behavior, use a disposable physical or virtual test machine. Compare the live heartbeat, retained history boundaries, and resource usage before and after the interruption. A multi-hour or multi-day idle run is appropriate for checking long-term file and memory growth.

## GitHub Actions

The workflow in [checks.yml](../.github/workflows/checks.yml) defines portable fixture and dashboard checks on Ubuntu and Windows runners with Python 3.11 and 3.12. Windows runner jobs exercise shared Python logic. The Linux application entry points require Linux. The distribution jobs use the same Docker runner documented above. Optional physical tests stay skipped on hosted runners.

The workflow has read-only contents permission and disables retained checkout credentials. Hosted Actions execution requires publishing the workflow and was outside this audit. [GitHub Actions Python testing documentation](https://docs.github.com/en/actions/tutorials/build-and-test-code/python)
