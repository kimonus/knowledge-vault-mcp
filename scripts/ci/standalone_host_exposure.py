"""Verify the published TLS port in the real host network namespace."""

import ipaddress
import json
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable


class ExposureRefused(RuntimeError):
    """The host-side local-only exposure contract could not be established."""


def command(argv: list[str]) -> str:
    binary = shutil.which(argv[0])
    if binary is None:
        raise ExposureRefused("Host networking inspection tool is unavailable")
    return subprocess.check_output(  # noqa: S603
        [binary, *argv[1:]], text=True, stderr=subprocess.PIPE, timeout=15
    )


def verify_host_exposure(
    port: int,
    *,
    run: Callable[[list[str]], str] = command,
    dial=socket.create_connection,
) -> dict:
    if not 1024 <= port <= 65535:
        raise ExposureRefused("Expected an unprivileged published TLS port")
    addresses = set()
    interfaces = json.loads(run(["ip", "-j", "-4", "address", "show", "scope", "global"]))
    for interface in interfaces:
        for item in interface.get("addr_info", []):
            address = ipaddress.ip_address(item["local"])
            if isinstance(address, ipaddress.IPv4Address) and not (
                address.is_loopback or address.is_unspecified or address.is_multicast
            ):
                addresses.add(str(address))
    if not addresses:
        raise ExposureRefused("No actual host non-loopback address was verified")
    listeners = []
    for line in run(["ss", "-H", "-ltn"]).splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[0] != "LISTEN":
            raise ExposureRefused("Unrecognized kernel listener inventory")
        local, separator, number = fields[3].rpartition(":")
        if separator and number == str(port):
            listeners.append(local.strip("[]").split("%", 1)[0])
    if not listeners or set(listeners) != {"127.0.0.1"}:
        raise ExposureRefused("Published TLS listener is not exclusively IPv4 loopback")
    # The authenticated TLS positive remains in the shared lifecycle contract.
    # These connections independently prove host namespace reachability/refusal.
    with dial(("127.0.0.1", port), timeout=3):
        pass
    for address in sorted(addresses):
        try:
            connection = dial((address, port), timeout=3)
        except OSError:
            continue
        with connection:
            pass
        raise ExposureRefused("Published TLS port is reachable on a non-loopback host address")
    return {
        "port": port,
        "kernel_listener": "127.0.0.1",
        "loopback_tcp_positive": True,
        "host_non_loopback_addresses_refused": len(addresses),
    }


if __name__ == "__main__":
    try:
        result = verify_host_exposure(int(sys.argv[1]))
    except Exception as exc:
        print(f"Host exposure verification failed ({type(exc).__name__})")
        raise SystemExit(1) from None
    print("PODMAN_HOST_EXPOSURE " + json.dumps(result, sort_keys=True))
