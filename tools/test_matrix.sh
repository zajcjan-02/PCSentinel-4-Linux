#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

if [[ $# -eq 0 ]]; then
    set -- ubuntu debian fedora arch opensuse kali
fi

failures=0
for distro; do
    case "$distro" in
        ubuntu) image=ubuntu:24.04 ;;
        debian) image=debian:13 ;;
        fedora) image=fedora:45 ;;
        arch) image=archlinux:base ;;
        opensuse) image=registry.opensuse.org/opensuse/tumbleweed:latest ;;
        kali) image=kalilinux/kali-rolling:latest ;;
        *) echo "Unknown distribution: $distro" >&2; exit 2 ;;
    esac
    case "$distro" in
        ubuntu|debian|kali)
            packages='apt-get update -qq && apt-get install -y -qq python3-venv util-linux ca-certificates nodejs' ;;
        fedora)
            packages='dnf -y install python3 python3-pip util-linux nodejs' ;;
        arch)
            packages='pacman -Syu --noconfirm --needed python python-pip util-linux nodejs' ;;
        opensuse)
            packages='zypper --non-interactive install --no-recommends python3 python3-pip util-linux nodejs' ;;
    esac
    echo "Testing $distro ($image)"
    if ! tar -cf - app tests tools .env.example pytest.ini requirements.txt setup.sh start.sh \
        | docker run --pull=missing --rm -i "$image" bash -ec "
            ($packages) </dev/null
            mkdir /source
            tar -xf - -C /source
            chown -R 65534:65534 /source
            exec setpriv --reuid=65534 --regid=65534 --clear-groups env HOME=/tmp bash /source/tools/check_linux.sh
        "; then
        echo "$distro failed." >&2
        failures=$((failures + 1))
    fi
done
test "$failures" -eq 0
