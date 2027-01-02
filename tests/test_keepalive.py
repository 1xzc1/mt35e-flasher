"""Regression tests for the S2 idle-timeout bug.

After StartCommunication (81) the ECU keeps the diagnostic session open only
for S2 seconds.  If the user connects and waits before pressing "Identify" or
"Live", the ECU drops the session and later requests are no longer answered.
The client now sends TesterPresent (3E) while idle and re-opens the session
(81 + retry) for safe diagnostic requests.
"""

import time
import unittest

from mt35e_flasher.mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_CAL_CHECKSUM_MARKER_OFFSET,
    MT35E_PROG_SIZE,
    mt35e_fix_calibration_checksum,
    mt35e_program_flash,
    mt35e_unlock,
)
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu


def build_prog_image() -> bytes:
    data = bytearray((i * 13 + 7) & 0xFF for i in range(MT35E_PROG_SIZE))
    data[:8] = b"TESTIMG1"
    data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = MT35E_CAL_CHECKSUM_MARKER
    return mt35e_fix_calibration_checksum(bytes(data))


class ExpireOnceEcu(SimulatedMT35EEcu):
    """S2-expired once after idle, then no further S2 timeout (CI timing safe)."""

    def _start_session(self, payload: bytes) -> bytes:
        reply = super()._start_session(payload)
        self.s2_timeout_s = None
        return reply


class S2AutoRecoveryTests(unittest.TestCase):
    def test_idle_nrc22_reopens_session_and_retries(self):
        ecu = SimulatedMT35EEcu(s2_timeout_s=0.05)
        s = open_sim(ecu=ecu, keepalive_interval_s=0)  # keepalive off -> simulate old bug
        try:
            time.sleep(0.09)  # S2 expired; ECU drops the session on next request
            self.assertEqual(s.client.read_identification(0x90), ecu.vin)
            self.assertEqual(ecu.requests_seen.count(b"\x81"), 2)  # connect + auto-reopen
            self.assertTrue(ecu.comm_started)
        finally:
            s.close()

    def test_idle_silence_reopens_session_and_retries(self):
        ecu = SimulatedMT35EEcu(s2_timeout_s=0.05, s2_silent=True)
        s = open_sim(
            ecu=ecu, keepalive_interval_s=0, request_timeout_ms=40, auto_recover=True
        )
        try:
            time.sleep(0.09)
            data = s.client.read_data_by_local_id(0x01)
            self.assertEqual(data[39], 130)  # ECT 90 C
            self.assertEqual(ecu.requests_seen.count(b"\x81"), 2)
        finally:
            s.close()

    def test_recovery_can_be_disabled(self):
        ecu = SimulatedMT35EEcu(s2_timeout_s=0.05)
        s = open_sim(ecu=ecu, keepalive_interval_s=0, auto_recover=False)
        try:
            time.sleep(0.09)
            from mt35e_flasher.kwp import NegativeResponseError

            with self.assertRaises(NegativeResponseError) as cm:
                s.client.read_identification(0x90)
            self.assertEqual(cm.exception.nrc, 0x22)
            self.assertEqual(ecu.requests_seen.count(b"\x81"), 1)
        finally:
            s.close()

    def test_keepalive_prevents_s2_timeout(self):
        ecu = SimulatedMT35EEcu(s2_timeout_s=0.4)
        s = open_sim(ecu=ecu, keepalive_interval_s=0.08)
        try:
            time.sleep(0.75)
            self.assertTrue(ecu.comm_started)
            self.assertGreaterEqual(ecu.requests_seen.count(b"\x3e"), 2)
            self.assertEqual(s.client.read_identification(0x90), ecu.vin)
            self.assertEqual(ecu.requests_seen.count(b"\x81"), 1)  # no reopen needed
        finally:
            s.close()

    def test_keepalive_thread_stops_after_close(self):
        ecu = SimulatedMT35EEcu()
        s = open_sim(ecu=ecu, keepalive_interval_s=0.05)
        thread = s._keepalive_thread
        self.assertIsNotNone(thread)
        self.assertTrue(thread.is_alive())
        s.close()
        thread.join(timeout=1.0)
        self.assertFalse(thread.is_alive())
        before = len(ecu.requests_seen)
        time.sleep(0.15)
        self.assertEqual(len(ecu.requests_seen), before)

    def test_stop_communication_pauses_keepalive_and_next_read_reopens(self):
        ecu = SimulatedMT35EEcu()
        s = open_sim(ecu=ecu, keepalive_interval_s=0.05)
        try:
            self.assertEqual(s.client.stop_communication(), b"\xC2")
            self.assertFalse(s.client.comm_active)
            before = ecu.requests_seen.count(b"\x3e")
            time.sleep(0.2)
            self.assertEqual(ecu.requests_seen.count(b"\x3e"), before)
            self.assertEqual(s.client.read_identification(0x90), ecu.vin)
            self.assertGreaterEqual(ecu.requests_seen.count(b"\x81"), 2)
            self.assertTrue(s.client.comm_active)
        finally:
            s.close()

    def test_unlock_after_idle_auto_reopens(self):
        ecu = ExpireOnceEcu(s2_timeout_s=0.05)
        s = open_sim(ecu=ecu, keepalive_interval_s=0)
        try:
            time.sleep(0.09)
            key = mt35e_unlock(s.client)
            self.assertEqual(key, b"\x4B\xF8")
            self.assertEqual(ecu.requests_seen.count(b"\x81"), 2)
            self.assertFalse(s.client.comm_active)  # 11 01 closed communication
        finally:
            s.close()

    def test_keepalive_suspended_blocks_tester_present(self):
        ecu = SimulatedMT35EEcu()
        s = open_sim(ecu=ecu, keepalive_interval_s=0.04)
        try:
            with s.keepalive_suspended():
                before = ecu.requests_seen.count(b"\x3e")
                time.sleep(0.25)
                self.assertEqual(ecu.requests_seen.count(b"\x3e"), before)
            # After resume the background TesterPresent works again.
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and ecu.requests_seen.count(b"\x3e") == before:
                time.sleep(0.02)
            self.assertGreater(ecu.requests_seen.count(b"\x3e"), before)
        finally:
            s.close()

    def test_read_flash_disables_auto_recover_after_10_85(self):
        from mt35e_flasher.mt35e import mt35e_read_flash

        ecu = SimulatedMT35EEcu()
        s = open_sim(ecu=ecu)
        seen_flags: list[bool] = []

        def step(message: str) -> None:
            if message.startswith("Сессия 10 85"):
                seen_flags.append(s.client.auto_recover)

        try:
            data = mt35e_read_flash(s.client, size=500, reset=False, step=step)
            self.assertEqual(len(data), 500)
            self.assertEqual(seen_flags, [False])  # disabled right after 10 85
            self.assertTrue(s.client.auto_recover)  # restored afterwards
            # With auto_recover disabled, a per-block timeout is retried in the
            # same programming session instead of sending a new fast init.
            self.assertFalse(s.client.long_format)
        finally:
            s.close()


class ProgramRecoveryGuardTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.s = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.s.close()

    def test_program_recovers_initial_10_85_then_disables_auto_recover(self):
        seen_flags: list[bool] = []

        def step(message: str) -> None:
            if message.startswith("Сессия 10 85"):
                seen_flags.append(self.s.client.auto_recover)

        mt35e_program_flash(
            self.s.client,
            build_prog_image(),
            vin="W0L0TEST000000001",
            shopcode="T000000000",
            prog_date="2026-12-31",
            step=step,
            reset_delay_s=0.0,
            reauth_delay_s=0.0,
        )
        self.assertEqual(seen_flags, [False])  # recovery disabled right after 10 85
        self.assertTrue(self.s.client.auto_recover)  # restored afterwards
        self.assertFalse(self.s.client.comm_active)  # final 82 closed communication
        # A later diagnostic read transparently re-opens the session.
        self.assertEqual(self.s.client.read_identification(0x90), self.ecu.vin)
        # connect + 3 fast-inits inside program + 1 automatic reopen on read
        self.assertEqual(self.ecu.requests_seen.count(b"\x81"), 5)

    def test_program_after_idle_session_expiry(self):
        ecu = ExpireOnceEcu(s2_timeout_s=0.08)
        s = open_sim(ecu=ecu, keepalive_interval_s=0)
        try:
            time.sleep(0.12)
            result = mt35e_program_flash(
                s.client,
                build_prog_image(),
                vin="W0L0TEST000000001",
                shopcode="T000000000",
                prog_date="2026-12-31",
                reset_delay_s=0.0,
                reauth_delay_s=0.0,
            )
            self.assertEqual(result.bytes_written, MT35E_PROG_SIZE)
            # connect + automatic reopen before 10 85 + 3 fast-inits inside program
            self.assertEqual(ecu.requests_seen.count(b"\x81"), 5)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
