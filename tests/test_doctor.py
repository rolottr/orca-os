import subprocess
import unittest
from unittest import mock

from orcaos import doctor


class KernelStalls(unittest.TestCase):
    def test_both_kernel_messages_are_counted_without_task_names(self):
        warnings = ("INFO: task build:42 blocked for more than 90 seconds.\n"
                    "INFO: task private name:43 blocked in I/O wait for more than 120 seconds.\n")
        with mock.patch.object(doctor.sp, "run", return_value=subprocess.CompletedProcess([], 0, warnings, "")):
            self.assertEqual(doctor.kernel_stalls(), dict(warnings=2, longest_threshold_seconds=120))

    def test_an_empty_search_is_distinct_from_a_failed_search(self):
        with mock.patch.object(doctor.sp, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "", "")
            self.assertEqual(doctor.kernel_stalls()["warnings"], 0)
            run.return_value = subprocess.CompletedProcess([], 1, "", "journal unavailable")
            self.assertEqual(doctor.kernel_stalls(), "unavailable")
            run.side_effect = subprocess.TimeoutExpired("journalctl", 20)
            self.assertEqual(doctor.kernel_stalls(), "unavailable")
