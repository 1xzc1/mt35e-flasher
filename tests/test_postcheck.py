"""Tests for the post-programming check (1A 80/90 identifiers + DTC)."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.cli import main
from mt35e_flasher.mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_CAL_CHECKSUM_MARKER_OFFSET,
    MT35E_PROG_SIZE,
    identify_ecu,
    mt35e_fix_calibration_checksum,
    mt35e_program_flash,
)
from mt35e_flasher.kwp import decode_dtc_code, parse_dtc_code
from mt35e_flasher.postcheck import evaluate_postcheck, run_post_program_check
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu


def _prog_image() -> bytes:
    data = bytearray((i * 7 + 3) & 0xFF for i in range(MT35E_PROG_SIZE))
    data[:8] = b"POSTCHK1"
    data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = MT35E_CAL_CHECKSUM_MARKER
    return mt35e_fix_calibration_checksum(bytes(data))


class PostcheckSimTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.session = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.session.close()

    def test_run_check_before_program_reports_dtcs(self):
        self.ecu.dtcs.clear()
        steps: list[str] = []
        res = run_post_program_check(
            self.session.client,
            expected_vin="W0L0TEST000000001",
            expected_shopcode="T123456789",
            expected_prog_date="2026-12-31",
            step=steps.append,
        )
        self.assertTrue(res.ok, res.report())
        self.assertTrue(res.dtc_clear)
        self.assertTrue(res.vin_ok and res.shopcode_ok and res.prog_date_ok)
        self.assertTrue(any("fast init 81" in s for s in steps), steps)
        self.assertTrue(any("1A 80 / 1A 90" in s for s in steps), steps)
        self.assertTrue(any("DTC прочитаны (0)" in s for s in steps), steps)
        self.assertIn("✓ VIN 1A 90: W0L0TEST000000001", res.report())
        self.assertIn("✓ VIN 1A 80: W0L0TEST000000001", res.report())
        self.assertIn("✓ Shopcode 1A 80: T123456789", res.report())
        self.assertIn("✓ Дата программирования 1A 80: 2026-12-31", res.report())
        self.assertIn("✓ DTC: кодов неисправностей нет", res.report())
        self.assertIn("Итог: пост-проверка пройдена", res.report())

    def test_run_check_fails_on_existing_dtcs(self):
        steps: list[str] = []
        res = run_post_program_check(
            self.session.client,
            expected_vin="W0L0TEST000000001",
            expected_shopcode="T123456789",
            expected_prog_date="2026-12-31",
            step=steps.append,
        )
        self.assertFalse(res.ok)
        self.assertTrue(res.vin_ok and res.shopcode_ok and res.prog_date_ok)
        self.assertFalse(res.dtc_clear)
        self.assertEqual(len(res.dtcs), 3)
        report = res.report()
        self.assertIn("✗ DTC: новые коды — P0171", report)
        self.assertIn("P0420", report)
        self.assertIn("Итог: пост-проверка требует внимания", report)
        self.assertTrue(any("DTC прочитаны (3)" in s for s in steps), steps)

    def test_check_after_program_sim_passes(self):
        from mt35e_flasher.mt35e import read_dtc_auto

        image = _prog_image()
        baseline, _variant = read_dtc_auto(self.session.client)
        program = mt35e_program_flash(
            self.session.client,
            image,
            vin="W0L0TEST000000001",
            shopcode="T000000000",
            prog_date="2026-12-31",
            reset_delay_s=0.0,
            reauth_delay_s=0.0,
        )
        self.assertFalse(self.session.client.comm_active)
        steps: list[str] = []
        res = run_post_program_check(
            self.session.client,
            expected_vin=program.vin,
            expected_shopcode=program.shopcode,
            expected_prog_date=program.prog_date,
            pre_existing_dtcs=baseline,
            step=steps.append,
        )
        self.assertTrue(res.ok, res.report())
        self.assertEqual(res.actual_vin_90, "W0L0TEST000000001")
        self.assertEqual(res.actual_vin_80, "W0L0TEST000000001")
        self.assertEqual(res.actual_shopcode, "T000000000")
        self.assertEqual(res.actual_prog_date, "2026-12-31")
        # Real MT35E does not clear stored DTCs on 31 08; same here.
        self.assertFalse(res.dtc_clear)
        self.assertTrue(res.dtc_ok)
        self.assertEqual(res.new_dtcs, ())
        self.assertEqual(len(res.pre_existing_dtcs), 3)
        self.assertTrue(self.session.client.comm_active)
        self.assertTrue(any("fast init 81" in s for s in steps), steps)

    def test_pre_existing_dtcs_are_not_counted_as_new(self):
        from mt35e_flasher.mt35e import read_dtc_auto

        before, _variant = read_dtc_auto(self.session.client)
        self.assertEqual(len(before), 3)
        res = run_post_program_check(
            self.session.client,
            expected_vin="W0L0TEST000000001",
            expected_shopcode="T123456789",
            expected_prog_date="2026-12-31",
            pre_existing_dtcs=before,
        )
        self.assertTrue(res.ok, res.report())
        self.assertTrue(res.dtc_ok)
        self.assertFalse(res.dtc_clear)
        self.assertEqual(res.new_dtcs, ())
        self.assertEqual(len(res.pre_existing_dtcs), 3)
        report = res.report()
        self.assertIn("✓ DTC: новых кодов нет; остались прежние", report)
        self.assertIn("P0171", report)
        self.assertIn("новых DTC нет", report)

    def test_new_dtc_relative_to_baseline_fails(self):
        res = run_post_program_check(
            self.session.client,
            expected_vin="W0L0TEST000000001",
            expected_shopcode="T123456789",
            expected_prog_date="2026-12-31",
            pre_existing_dtcs=[],
        )
        self.assertFalse(res.ok)
        self.assertFalse(res.dtc_ok)
        self.assertEqual(len(res.new_dtcs), 3)
        self.assertIn("✗ DTC: новые коды", res.report())

    def test_wrong_expected_values_are_reported(self):
        self.ecu.dtcs.clear()
        ident = identify_ecu(self.session.client, ids=(0x80, 0x90))
        res = evaluate_postcheck(
            ident,
            [],
            expected_vin="W0L0OTHER00000002",
            expected_shopcode="T000000000",
            expected_prog_date="2026-01-01",
        )
        self.assertFalse(res.ok)
        self.assertFalse(res.vin_ok)
        self.assertFalse(res.vin_90_ok)
        self.assertFalse(res.vin_80_ok)
        self.assertFalse(res.shopcode_ok)
        self.assertFalse(res.prog_date_ok)
        text = res.report()
        self.assertIn("✗ VIN 1A 90", text)
        self.assertIn("✗ VIN 1A 80", text)
        self.assertIn("✗ Shopcode 1A 80", text)
        self.assertIn("✗ Дата программирования 1A 80", text)

    def test_dtc_error_fails_check(self):
        self.ecu.dtcs.clear()
        ident = identify_ecu(self.session.client, ids=(0x80, 0x90))
        res = evaluate_postcheck(
            ident,
            [],
            expected_vin="W0L0TEST000000001",
            expected_shopcode="T123456789",
            expected_prog_date="2026-12-31",
            dtc_error="нет ответа на 18",
        )
        self.assertFalse(res.ok)
        self.assertFalse(res.dtc_clear)
        self.assertIn("✗ DTC: не удалось прочитать — нет ответа на 18", res.report())

    def test_cli_program_post_check_sim(self):
        image = _prog_image()
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "x0900001.bin"
            fw.write_bytes(image)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = main(
                    [
                        "program", "--sim", str(fw),
                        "--vin", "W0L0TEST000000001",
                        "--shopcode", "T000000000",
                        "--prog-date", "2026-12-31",
                        "--post-check",
                    ]
                )
        stdout = out.getvalue()
        self.assertEqual(rc, 0, err.getvalue() + stdout)
        self.assertIn("Пост-проверка после прошивки", stdout)
        self.assertIn("✓ VIN 1A 90: W0L0TEST000000001", stdout)
        self.assertIn("✓ VIN 1A 80: W0L0TEST000000001", stdout)
        self.assertIn("✓ Shopcode 1A 80: T000000000", stdout)
        self.assertIn("✓ Дата программирования 1A 80: 2026-12-31", stdout)
        self.assertIn("✓ DTC: новых кодов нет; остались прежние", stdout)
        self.assertIn("P0171", stdout)
        self.assertIn("[OK] Пост-проверка после прошивки пройдена — выполнено", stdout)

    def test_connection_failure_is_reported_not_raised(self):
        # Force start_communication to fail: the sim ECU answers only target 0x11.
        session = self.session
        session.client.target = 0x12
        res = run_post_program_check(
            session.client,
            expected_vin="W0L0TEST000000001",
            expected_shopcode="T123456789",
            expected_prog_date="2026-12-31",
            init_timeout_ms=50,
        )
        self.assertFalse(res.ok)
        self.assertIsNotNone(res.error)
        self.assertIn("Пост-проверка не выполнена", res.report())
        self.assertIn("нет связи", res.report())


    def test_parse_dtc_code_roundtrip(self):
        for text in ("P0170", "P0171", "P0300", "P0420", "C1234", "B0001", "U0100"):
            self.assertEqual(decode_dtc_code(parse_dtc_code(text)), text)
        self.assertEqual(parse_dtc_code("P0170"), 0x0170)
        self.assertEqual(parse_dtc_code("0x0170"), 0x0170)
        for bad in ("", "X0170", "P4170", "P017", "PZZZZ"):
            with self.assertRaises(ValueError):
                parse_dtc_code(bad)

    def test_cli_postcheck_sim_with_baseline_passes(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(
                [
                    "postcheck", "--sim",
                    "--vin", "W0L0TEST000000001",
                    "--shopcode", "T123456789",
                    "--prog-date", "2026-12-31",
                    "--baseline-dtc", "P0171,P0300,P0420",
                ]
            )
        stdout = out.getvalue()
        self.assertEqual(rc, 0, err.getvalue() + stdout)
        self.assertIn("✓ VIN 1A 90: W0L0TEST000000001", stdout)
        self.assertIn("✓ VIN 1A 80: W0L0TEST000000001", stdout)
        self.assertIn("✓ Shopcode 1A 80: T123456789", stdout)
        self.assertIn("✓ Дата программирования 1A 80: 2026-12-31", stdout)
        self.assertIn("✓ DTC: новых кодов нет; остались прежние", stdout)
        self.assertIn("P0171", stdout)
        self.assertIn("[OK] Пост-проверка пройдена — выполнено", stdout)

    def test_cli_postcheck_sim_without_baseline_flags_dtcs(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(
                [
                    "postcheck", "--sim",
                    "--vin", "W0L0TEST000000001",
                    "--shopcode", "T123456789",
                    "--prog-date", "2026-12-31",
                ]
            )
        stdout = out.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("✗ DTC: новые коды", stdout)
        self.assertIn("[!] Пост-проверка требует внимания", err.getvalue())

    def test_cli_postcheck_sim_rejects_bad_dtc_code(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["postcheck", "--sim", "--baseline-dtc", "BAD"])
        self.assertEqual(rc, 2)
        self.assertIn("некорректный код DTC", err.getvalue())


if __name__ == "__main__":
    unittest.main()
