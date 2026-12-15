#!/usr/bin/env python3
"""Publish a loopback-only Colima pilot on the Mac's staff network."""

import argparse
import ipaddress
from pathlib import Path
import re
import signal
import subprocess
import time

from manage import lan_settings, read_settings


def interface_address(interface):
    result = subprocess.run(["/sbin/ifconfig", interface], text=True, capture_output=True, check=False)
    address = re.search(r"^\s*inet (\d+\.\d+\.\d+\.\d+) netmask (0x[0-9a-f]+)", result.stdout, re.M)
    if address:
        mask = ipaddress.IPv4Address(int(address[2], 16))
        return ipaddress.IPv4Interface(f"{address[1]}/{mask}")
    return None


def publish(args):
    while True:
        settings = read_settings(args.file)
        if not settings["PILOT_PORT"] or settings.get("LAN_BIND_IP"):
            raise ValueError("Yalnızca Mac'teki döngü adresine bağlı pilotlar yayımlanabilir.")
        address = interface_address(args.interface)
        if address is None:
            time.sleep(5)
            continue
        host, port, loopback = settings["LAN_HOST"], int(settings["LAN_PORT"]), int(settings["PILOT_PORT"])
        try:
            lan_settings(host, port, str(address.ip), loopback)
        except ValueError:
            time.sleep(5)
            continue
        jobs = []
        try:
            jobs.append(subprocess.Popen(["socat", f"TCP4-LISTEN:{port},bind={address.ip},"
                                          f"range={address.network},reuseaddr,fork", f"TCP4:127.0.0.1:{loopback}"]))
            jobs.append(subprocess.Popen(["/usr/bin/dns-sd", "-P", host.removesuffix(".local"),
                                          "_https._tcp", "local", str(port), host, str(address.ip)]))
            while all(job.poll() is None for job in jobs) and interface_address(args.interface) == address:
                time.sleep(5)
        finally:
            for job in jobs:
                job.terminate()
                job.wait()
        time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--interface", required=True)
    args = parser.parse_args()

    def stop(_number, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    publish(args)


if __name__ == "__main__":
    main()
