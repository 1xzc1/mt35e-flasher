"""Tests for the Windows sleep-prevention helper."""

from __future__ import annotations

import unittest
from unittest import mock

from mt35e_flasher import power


class PowerTests(unittest.TestCase):
    def test_non_windows_is_noop(self):
        with mock.patch.object(power.sys, "platform", "darwin"):
            self.assertFalse(power._set_execution_state(power.ES_SYSTEM_REQUIRED))
            with power.keep_awake() as active:
                self.assertFalse(active)

    def test_keep_awake_sets_and_restores_state(self):
        with mock.patch.object(power, "_set_execution_state", side_effect=[True, True]) as mocked:
            with power.keep_awake() as active:
                self.assertTrue(active)
            self.assertEqual(
                [call.args[0] for call in mocked.call_args_list],
                [power.ES_CONTINUOUS | power.ES_SYSTEM_REQUIRED, power.ES_CONTINUOUS],
            )

    def test_keep_awake_failure_does_not_restore(self):
        with mock.patch.object(power, "_set_execution_state", return_value=False) as mocked:
            with power.keep_awake() as active:
                self.assertFalse(active)
            self.assertEqual(mocked.call_count, 1)


if __name__ == "__main__":
    unittest.main()
