import ipaddress
import socket

import psutil


def local_ipv4_addresses():
    addresses = {entry.address for interface in psutil.net_if_addrs().values()
                 for entry in interface if entry.family == socket.AF_INET
                 and not ipaddress.IPv4Address(entry.address).is_loopback}
    return sorted(addresses)
