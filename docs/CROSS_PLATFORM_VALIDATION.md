# Cross-platform reliability validation

## Hardware monitor verification, 2026-11-28

Each of the following x86-64 containers passed `tools/check_linux.sh`, including 65 Python tests and five dashboard tests. The three opt-in hardware tests skipped. The runner verified a fresh unprivileged setup, package consistency, startup and shutdown, authenticated sampling, history, and ZIP integrity.

| Container image | Observed release | Python |
| --- | --- | --- |
| `debian:12`, `debian:13` | 12 (bookworm), 13 (trixie) | 3.11.2, 3.13.5 |
| `ubuntu:24.04`, `ubuntu:26.04`, `ubuntu:26.10` | 24.04.5 LTS, 26.04.1 LTS, 26.10 | 3.12.3, 3.14.4, 3.14.8 |
| `fedora:44`, `fedora:45` | 44, 45 | 3.14.10, 3.15.2 |
| `registry.access.redhat.com/ubi10/ubi:10.0` | RHEL 10.0 base with packages from the UBI 10 repositories | 3.12.16 |
| `archlinux:base` | Snapshot `20261122.0.629543`, upgraded with `pacman -Syu` | 3.14.10 |
| `registry.opensuse.org/opensuse/leap:16.0`, `registry.opensuse.org/opensuse/tumbleweed:latest` | Leap 16.0, Tumbleweed `20261125` | 3.13.14, 3.13.18 |

The Red Hat run exercised RHEL userspace packages through the Universal Base Image. All container runs shared Docker's Linux kernel. [Red Hat UBI overview](https://catalog.redhat.com/en/software/base-images)

On Ubuntu 24.04.3 LTS under WSL 2, 67 Python tests passed with host hardware enabled. The single skip was for unavailable `hwmon` channels. The GPU-required smoke test read temperature, utilization, and VRAM from an RTX 5090 and verified GPU history. This run used a disposable virtual environment with pip seeded separately because the host lacked the distribution's `ensurepip` package.

## Earlier cross-platform audit

The separately distributed Windows edition was verified as a read-only reference in this audit. The 3,027 files outside the versions directory matched their pre-audit SHA-256 inventory, and the Windows checkout had no working-tree changes. No GitHub workflow was published or run on hosted Actions. The versions and counts below describe that earlier checkout.

Linux container testing ran on x86-64 with Docker's Linux engine. Package installation happened inside isolated containers. Setup, start, and the smoke test ran as an unprivileged UID using fresh local virtual environments and disposable accounts. Every Linux container row includes clean installation, `pip check`, startup from a different working directory, static assets, graceful shutdown, authenticated HTTP with history and export integrity, and hardware-independent fixture tests.

| Target | Environment and runtime | Install / startup | Automated suite | Live API checks | Native or virtual hardware coverage |
| --- | --- | --- | --- | --- | --- |
| Ubuntu LTS | Ubuntu 24.04.5, Docker, Python 3.12.3, Node 18.19.1 | Passed | 69 Python + 5 dashboard passed, 3 native skipped | Passed | Userspace and synthetic providers |
| Debian Stable | Debian 13 trixie, Docker, Python 3.13.5, Node 20.19.2 | Passed | 69 + 5 passed, 3 native skipped | Passed | Userspace and synthetic providers |
| Fedora | Fedora 45 container image, Python 3.15.2, Node 22.23.1 | Passed | 69 + 5 passed, 3 native skipped | Passed | Equivalent userspace and synthetic providers |
| Arch Linux | Arch rolling snapshot 20261122.0.629543, Docker, Python 3.14.10, Node 26.13.1 | Passed | 69 + 5 passed, 3 native skipped | Passed | Userspace and synthetic providers |
| openSUSE Tumbleweed | Snapshot 20261125, Docker, Python 3.13.18, Node 26.13.1 | Passed | 69 + 5 passed, 3 native skipped | Passed | Userspace and synthetic providers |
| Kali Linux | Kali Rolling 2026.3, Docker, Python 3.14.10, Node 24.22.2 | Passed | 69 + 5 passed, 3 native skipped | Passed | Userspace and synthetic providers |
| Ubuntu LTS under WSL 2 | Ubuntu 24.04.3, kernel 6.6.87.2-microsoft-standard-WSL2, Python 3.12.3 | Passed | 71 Python passed, 1 skipped | Passed, including Chromium sign-in and history selection | RTX 5090 through WSL's NVML bridge, virtual block inventory, system journal. No readable `hwmon` channels. |
| Windows 11 | Windows 11 Home 10.0.26300, native x86-64, Python 3.12.7, Node 22.20.0 | `setup.ps1` and `start.ps1` passed for the Windows reference | All 30 Windows reference tests passed. An additional 29 portable Linux-edition fixture cases passed on the same host. | Health, login, sampling, history, events and ZIP smoke passed for the Windows reference | Physical RTX 5090 temperature, utilization and VRAM via NVML. LHM and physical reliability counters were outside this validation. |
| Windows 10 | No suitable host or VM available | Unexecuted | Unexecuted | Unexecuted | Unverified |

In the six container rows, the skipped cases are the explicitly opt-in NVIDIA, `hwmon`, and block-device tests. On WSL those tests were enabled. NVIDIA and virtual block inventory passed and `hwmon` skipped for a missing readable kernel interface. Container results establish Linux userspace operation. Physical CPU sensors, SATA/NVMe SMART counters and additional GPU vendors need their own hardware.

For exact base image references, the tested registries returned these digests:

```text
ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b
debian@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2
fedora@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c
archlinux@sha256:375a401bb3c6376b37f40b6dfa25067db37ec78d0b7af67ae6315f43a0184a9d
registry.opensuse.org/opensuse/tumbleweed@sha256:a288bdb3cf38f69dd32aba325099041c6be22ba5a00be7e3c460a66eaa7fb57c
kalilinux/kali-rolling@sha256:69a9a33d98a584a537bd0f7144d20c3b6d23f3bafa9ffcf0cadf4c5f186d02ff
```

Distribution package mirrors and Python resolutions are additional inputs. The fresh range installations resolved Python packages including FastAPI 0.165.0, Starlette 1.10.0, HTTPX 0.29.0, psutil 7.2.2, and nvidia-ml-py 13.615.71. A separate Ubuntu install from `requirements-lock.txt` passed `pip check` and 69 tests with the same three native skips. An isolated `pip-audit -r requirements-lock.txt` check reported no known vulnerabilities from its advisory source at the time of the audit. No runtime dependencies were changed. Pytest emitted the existing Starlette warning about its HTTPX test adapter.

## Counts and execution

- Baseline Linux suite on Ubuntu 24.04.5 contained 32 pytest cases and all passed.
- The audited checkout adds 40 Python cases and five JavaScript cases, for 77 distinct cases. Each complete container run passed 74 and skipped three, with zero failures. The six final Linux container runs and the native-opt-in WSL run produced 515 passes and 19 skips across 534 outcomes. The repeated pinned and Windows reference runs are recorded separately above.
- Before fixes, 17 of 20 initial regression cases, 11 worker/API cases, all five dashboard cases, and the direct thermal-zone case failed against their corresponding pre-fix snapshots. [Bug audit](BUG_AUDIT.md)

The container runs used the checked-in `tools/check_linux.sh` in each isolated distro. The `tools/test_matrix.sh ubuntu` wrapper was also exercised end to end. Reproduce with `bash tools/test_matrix.sh`, `.venv/bin/python -m pytest -q -rs`, and `node --test tests/dashboard.test.cjs`. The [testing guide](TESTING.md) includes the procedure for Windows reference and optional hardware checks.

## Bounded Linux endurance observation

The final Ubuntu WSL 2 run used the RTX 5090 with driver 610.88. It ran `tools.smoke_test --require-gpu --endurance-seconds 120` after a fresh setup. Initial, peak, and final process observations are measured samples. They do not establish a long-run resource ceiling.

| Observation | Result |
| --- | --- |
| Timed probe | 120.005 seconds |
| Authenticated live API responses | 118 successes, 60 distinct samples, zero HTTP or database failures |
| Loopback latency | 4.50 ms reported p95, 9.05 ms maximum |
| Process CPU time added | 0.84 seconds |
| RSS | 82.06 MiB initial, 82.81 MiB peak and final |
| Process threads | 6 initial, peak and final |
| Open file descriptors | 21 initial, 25 peak, 21 final |
| Optional provider errors | `hwmon` unavailable as expected in this WSL environment |
| Hardware and persistence | Live NVIDIA temperature, utilization and VRAM, virtual block inventory, 44 visible kernel events, history and intact export |

Chromium checks covered the real dashboard sign-in, updated sampling data and the one-hour history selector at a mobile viewport. The isolated Node suite tested expiry recovery, delayed filter responses, and chart edge behavior deterministically. CSS and HTML remained byte-identical.

## Boundaries of this validation

No Windows 10, physical Linux SMART or motherboard/battery sensor test bench, native hybrid or multi-socket host, or separate AMD/Intel GPU was available. Kernel and driver access was never broadened for tests. Off-host LAN across a physical firewall and real mobile browsers also remain unverified. The two-minute run did not exercise real suspend/resume, full disk, multiday retention, or a permanently blocked kernel call. The [telemetry matrix](TELEMETRY_COMPATIBILITY.md) lists which conclusions came from fixtures, userspace or the available hardware.
