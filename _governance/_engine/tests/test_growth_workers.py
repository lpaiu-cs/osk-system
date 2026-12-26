"""Run with python tests/test_growth_workers.py; every check owns a subprocess mini-vault.

Launching a worker, stopping its process tree and refusing a busy lock differ by system."""
import unittest

from growth_cases.support import MiniVaultCase
from growth_cases.workers import WorkerCases
from growth_cases.recovery import RecoveryCases


class GrowthWorkerTests(WorkerCases, RecoveryCases, MiniVaultCase):
    pass


if __name__ == '__main__':
    unittest.main()
