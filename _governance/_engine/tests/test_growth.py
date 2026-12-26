"""Run with python tests/test_growth.py; every check owns a subprocess mini-vault.

What the engine decides from nodes, ledgers and queues is the same on every system, so CI runs these cases on Ubuntu
only. Every system runs test_growth_workers.py, which takes the cases that start Git or another process themselves."""
import unittest

from growth_cases.support import BOOT, ENGINE, MiniVaultCase, starts_a_process  # noqa: F401 — other suites import the fixture
from growth_cases.rechecks import RecheckCases
from growth_cases.packets import PacketCases
from growth_cases.queues import QueueCases


class GrowthTests(RecheckCases, PacketCases, QueueCases, MiniVaultCase):
    pass


def load_tests(_loader, tests, _pattern):
    return unittest.TestSuite(case for group in tests for case in group if not starts_a_process(case))


if __name__ == '__main__':
    unittest.main()
