"""Run with python tests/test_growth_workers.py; every check owns a subprocess mini-vault.

Launching a worker, stopping its process tree and refusing a busy lock differ by system. So can what comes back from Git,
from another process or from a worker that failed, so the cases of test_growth.py that look at one run here. They are marked
`on_every_system`."""
import unittest

from growth_cases.support import MiniVaultCase, runs_on_every_system
from growth_cases.rechecks import RecheckCases
from growth_cases.packets import PacketCases
from growth_cases.workers import WorkerCases
from growth_cases.queues import QueueCases
from growth_cases.recovery import RecoveryCases


class GrowthWorkerTests(WorkerCases, RecoveryCases, MiniVaultCase):
    pass


class GrowthMarkedTests(RecheckCases, PacketCases, QueueCases, MiniVaultCase):
    pass


def load_tests(_loader, tests, _pattern):
    return unittest.TestSuite(case for group in tests for case in group
                              if isinstance(case, GrowthWorkerTests) or runs_on_every_system(case))


if __name__ == '__main__':
    unittest.main()
