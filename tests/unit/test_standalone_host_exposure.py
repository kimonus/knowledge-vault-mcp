"""Host proof must catch wildcard listeners and real non-loopback reachability."""

import contextlib
import json
import runpy
from pathlib import Path

import pytest

MODULE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/ci/standalone_host_exposure.py")
)
verify = MODULE["verify_host_exposure"]
ExposureRefused = MODULE["ExposureRefused"]


def inventory(listener="127.0.0.1", addresses=("10.0.0.4", "172.17.0.1")):
    def run(argv):
        if argv[0] == "ip":
            return json.dumps([{"addr_info": [{"local": address} for address in addresses]}])
        assert argv == ["ss", "-H", "-ltn"]
        return f"LISTEN 0 4096 {listener}:18443 0.0.0.0:*\n"

    return run


def test_actual_host_addresses_are_refused_with_loopback_positive():
    calls = []

    def dial(address, *, timeout):
        assert timeout == 3
        calls.append(address)
        if address[0] == "127.0.0.1":
            return contextlib.nullcontext()
        raise ConnectionRefusedError

    result = verify(18443, run=inventory(), dial=dial)
    assert result["host_non_loopback_addresses_refused"] == 2
    assert calls == [("127.0.0.1", 18443), ("10.0.0.4", 18443), ("172.17.0.1", 18443)]


@pytest.mark.parametrize(
    "listener",
    ["0.0.0.0", "[::]", "*", "10.0.0.4", "[::1]"],  # noqa: S104
)
def test_kernel_wildcard_or_non_loopback_binding_is_refused_before_dial(listener):
    def forbidden(*args, **kwargs):
        pytest.fail("unsafe listener must be refused before reachability probes")

    with pytest.raises(ExposureRefused, match="exclusively IPv4 loopback"):
        verify(18443, run=inventory(listener), dial=forbidden)


def test_non_loopback_success_refuses_even_if_listener_metadata_looks_private():
    with pytest.raises(ExposureRefused, match="reachable on a non-loopback"):
        verify(18443, run=inventory(), dial=lambda *args, **kwargs: contextlib.nullcontext())


def test_missing_actual_non_loopback_host_address_is_not_a_pass():
    with pytest.raises(ExposureRefused, match="No actual host"):
        verify(18443, run=inventory(addresses=()))


def test_missing_positive_loopback_connection_is_not_a_pass():
    def refused(*args, **kwargs):
        raise ConnectionRefusedError

    with pytest.raises(ConnectionRefusedError):
        verify(18443, run=inventory(), dial=refused)
