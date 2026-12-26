"""Run with python tests/test_growth_workers.py; every check owns a subprocess mini-vault.

Launching a worker, stopping its process tree and refusing a busy lock differ by system. So can what comes back from Git
or another process, so the cases of test_growth.py that start one themselves run here."""
import unittest

from growth_cases.support import MiniVaultCase, starts_a_process
from growth_cases.rechecks import RecheckCases
from growth_cases.packets import PacketCases
from growth_cases.workers import WorkerCases
from growth_cases.queues import QueueCases
from growth_cases.recovery import RecoveryCases


class GrowthWorkerTests(WorkerCases, RecoveryCases, MiniVaultCase):
    pass


class GrowthProcessTests(RecheckCases, PacketCases, QueueCases, MiniVaultCase):
    pass


def load_tests(_loader, tests, _pattern):
    return unittest.TestSuite(case for group in tests for case in group
                              if isinstance(case, GrowthWorkerTests) or starts_a_process(case))


if __name__ == '__main__':
    unittest.main()
