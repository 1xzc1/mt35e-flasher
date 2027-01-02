"""Tests for supply-voltage guards and session helpers."""

from __future__ import annotations

import unittest

from mt35e_flasher.mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_CAL_CHECKSUM_MARKER_OFFSET,
    MT35E_PROG_SIZE,
    FlashError,
    mt35e_fix_calibration_checksum,
    mt35e_program_flash,
)
from mt35e_flasher.session import ensure_flash_voltage, open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu


class _FakeBatteryDevice:
    def __init__(self, mv: int, error: Exception | None = None) -> None:
        self.mv = mv
        self.error = error

    def battery_mv(self) -> int:
        if self.error is not None:
            raise self.error
        return self.mv


def _prog_image() -> bytes:
    data = bytearray((i * 5 + 1) & 0xFF for i in range(MT35E_PROG_SIZE))
    data[:8] = b"VOLTAGE1"
    data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = MT35E_CAL_CHECKSUM_MARKER
    return mt35e_fix_calibration_checksum(bytes(data))


class EnsureFlashVoltageTests(unittest.TestCase):
    def test_good_voltage(self):
        mv, warn = ensure_flash_voltage(_FakeBatteryDevice(13_900))
        self.assertEqual(mv, 13_900)
        self.assertIsNone(warn)

    def test_unknown_voltage_blocks_even_with_allow_low(self):
        for device in (
            _FakeBatteryDevice(0),
            _FakeBatteryDevice(0, RuntimeError("READ_VBATT failed")),
        ):
            for allow_low in (False, True):
                with self.assertRaises(FlashError) as cm:
                    ensure_flash_voltage(device, allow_low=allow_low)
                self.assertIn("не удалось измерить напряжение", str(cm.exception))

    def test_low_voltage_blocks_unless_allowed(self):
        with self.assertRaises(FlashError) as cm:
            ensure_flash_voltage(_FakeBatteryDevice(9_800))
        self.assertIn("ниже 10.5", str(cm.exception))
        mv, _warn = ensure_flash_voltage(_FakeBatteryDevice(9_800), allow_low=True)
        self.assertEqual(mv, 9_800)

    def test_below_10_5_blocks_above_10_5_passes(self):
        with self.assertRaises(FlashError):
            ensure_flash_voltage(_FakeBatteryDevice(10_499))
        mv, _ = ensure_flash_voltage(_FakeBatteryDevice(10_500))
        self.assertEqual(mv, 10_500)


class ProgramVoltageGuardTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.session = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.session.close()

    def test_voltage_check_called_immediately_before_erase(self):
        calls: list[str] = []

        def check() -> None:
            calls.append("voltage")
            self.assertNotIn(b"\x31\x01", self.ecu.requests_seen)

        mt35e_program_flash(
            self.session.client,
            _prog_image(),
            vin="W0L0TEST000000001",
            shopcode="T000000000",
            prog_date="2026-12-31",
            reset_delay_s=0.0,
            reauth_delay_s=0.0,
            voltage_check=check,
        )
        self.assertEqual(calls, ["voltage"])

    def test_low_voltage_before_erase_aborts_without_erasing(self):
        with self.assertRaises(FlashError) as cm:
            mt35e_program_flash(
                self.session.client,
                _prog_image(),
                vin="W0L0TEST000000001",
                shopcode="T000000000",
                prog_date="2026-12-31",
                reset_delay_s=0.0,
                reauth_delay_s=0.0,
                voltage_check=lambda: (_ for _ in ()).throw(FlashError("напряжение 9.00 В ниже 10.5 В")),
            )
        self.assertIn("ниже 10.5", str(cm.exception))
        self.assertNotIn(b"\x31\x01", self.ecu.requests_seen)
        self.assertNotIn(b"\x34", self.ecu.requests_seen)
        self.assertTrue(self.session.client.auto_recover)
        self.assertFalse(self.session.client.long_format)


if __name__ == "__main__":
    unittest.main()
