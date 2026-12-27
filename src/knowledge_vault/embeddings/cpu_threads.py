"""Set a conservative OpenMP default before importing the embedding runtime."""

import os
from contextlib import suppress
from pathlib import Path


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return ""


def _threads(quota: str, period: str) -> int | None:
    try:
        numerator, denominator = int(quota), int(period)
    except ValueError:
        return None
    if numerator <= 0 or denominator <= 0:
        return None
    return max(1, numerator // denominator)


def quota_threads(cgroup: Path, membership: Path) -> int | None:
    """Read finite quotas at the conventional Linux cgroup mounts and their ancestors.

    A container may see its own cgroup mounted as the root, or see a nested path
    in a shared hierarchy. Nonstandard/unreadable mounts leave the runtime default
    unchanged. Fractional limits round down (minimum one thread).
    """
    limits: list[int] = []
    for line in _read(membership).splitlines():
        fields = line.split(":", 2)
        if len(fields) != 3:
            continue
        _, controllers, relative = fields
        parts = Path(relative).parts
        if not relative.startswith("/") or ".." in parts:
            continue
        if not controllers:
            roots = (cgroup,)
        elif "cpu" in controllers.split(","):
            roots = tuple(cgroup / name for name in ("cpu", "cpu,cpuacct", "cpuacct,cpu"))
        else:
            continue
        for root in roots:
            # Include the mount root as well as visible ancestors of our cgroup.
            for depth in range(len(parts)):
                directory = root.joinpath(*parts[1 : depth + 1])
                if not controllers:
                    values = _read(directory / "cpu.max").split()
                    budget = _threads(values[0], values[1]) if len(values) == 2 else None
                else:
                    budget = _threads(
                        _read(directory / "cpu.cfs_quota_us"),
                        _read(directory / "cpu.cfs_period_us"),
                    )
                if budget is not None:
                    limits.append(budget)
    return min(limits, default=None)


def thread_budget() -> int | None:
    budget = quota_threads(Path("/sys/fs/cgroup"), Path("/proc/self/cgroup"))
    if budget is None:
        return None
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        with suppress(OSError):
            budget = min(budget, max(1, len(affinity(0))))
    return budget


def configure_cpu_threads() -> None:
    """Respect explicit OpenMP/MKL settings; otherwise cap threads before import."""
    if "OMP_NUM_THREADS" in os.environ or "MKL_NUM_THREADS" in os.environ:
        return
    budget = thread_budget()
    if budget is not None:
        os.environ.setdefault("OMP_NUM_THREADS", str(budget))
