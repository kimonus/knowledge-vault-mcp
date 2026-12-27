import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from knowledge_vault.embeddings.cpu_threads import (
    configure_cpu_threads,
    quota_threads,
    thread_budget,
)


class CpuThreadsTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cgroup = self.root / "cgroup"
        self.membership = self.root / "membership"

    def write(self, name: str, value: str) -> None:
        path = self.cgroup / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def budget(self, membership: str) -> int | None:
        self.membership.write_text(membership)
        return quota_threads(self.cgroup, self.membership)

    def test_v2_container_root_and_fraction(self) -> None:
        for quota, expected in (
            ("200000 100000", 2),
            ("150000 100000", 1),
            ("50000 100000", 1),
            ("max 100000", None),
            ("100 0", None),
            ("broken", None),
            ("bad 100", None),
        ):
            with self.subTest(quota=quota):
                self.write("cpu.max", quota)
                self.assertEqual(self.budget("0::/"), expected)

    def test_v2_parent_quota_is_stricter_than_child(self) -> None:
        self.write("cpu.max", "max 100000")
        self.write("pod/cpu.max", "200000 100000")
        self.write("pod/container/cpu.max", "400000 100000")
        self.assertEqual(self.budget("0::/pod/container"), 2)

    def test_container_mount_root_with_host_relative_membership(self) -> None:
        self.write("cpu.max", "200000 100000")
        self.assertEqual(self.budget("0::/host/pod/container"), 2)

    def test_v1_combined_controller_and_unlimited_child(self) -> None:
        self.write("cpu,cpuacct/cpu.cfs_quota_us", "300000")
        self.write("cpu,cpuacct/cpu.cfs_period_us", "100000")
        self.write("cpu,cpuacct/pod/cpu.cfs_quota_us", "-1")
        self.write("cpu,cpuacct/pod/cpu.cfs_period_us", "100000")
        self.assertEqual(self.budget("2:cpu,cpuacct:/pod\n3:memory:/pod"), 3)

    def test_missing_and_invalid_membership(self) -> None:
        self.assertIsNone(quota_threads(self.cgroup, self.membership))
        self.write("cpu.max", "200000 100000")
        self.assertIsNone(self.budget("malformed\n0::/../other\n3:memory:/"))

    def test_affinity_bounds_quota(self) -> None:
        with (
            patch("knowledge_vault.embeddings.cpu_threads.quota_threads", return_value=4),
            patch.object(os, "sched_getaffinity", return_value={0, 1}, create=True),
        ):
            self.assertEqual(thread_budget(), 2)
        with (
            patch("knowledge_vault.embeddings.cpu_threads.quota_threads", return_value=4),
            patch.object(os, "sched_getaffinity", side_effect=OSError, create=True),
        ):
            self.assertEqual(thread_budget(), 4)

    def test_default_and_operator_override(self) -> None:
        with patch("knowledge_vault.embeddings.cpu_threads.thread_budget", return_value=2):
            with patch.dict(os.environ, {}, clear=True):
                configure_cpu_threads()
                self.assertEqual(os.environ["OMP_NUM_THREADS"], "2")
            for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
                with patch.dict(os.environ, {name: "3"}, clear=True):
                    configure_cpu_threads()
                    self.assertEqual(dict(os.environ), {name: "3"})
        with (
            patch("knowledge_vault.embeddings.cpu_threads.thread_budget", return_value=None),
            patch.dict(os.environ, {}, clear=True),
        ):
            configure_cpu_threads()
            self.assertNotIn("OMP_NUM_THREADS", os.environ)
