"""Run with python tests/test_growth.py; every check owns a subprocess mini-vault.

What the engine decides from nodes, ledgers and queues is the same on every system, so CI runs these cases on Ubuntu
only. Cases that launch, stop or lock out a worker belong in test_growth_workers.py, which every system runs."""
import unittest

from growth_cases.support import BOOT, ENGINE, MiniVaultCase  # noqa: F401 — other suites take the fixture from here
from growth_cases.rechecks import RecheckCases
from growth_cases.packets import PacketCases
from growth_cases.queues import QueueCases


class GrowthTests(RecheckCases, PacketCases, QueueCases, MiniVaultCase):
    pass


if __name__ == '__main__':
    unittest.main()
