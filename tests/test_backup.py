"""Tests for the pre-programming live backup and identifiers JSON."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.backup import check_backup_target, make_live_backup, validate_existing_backup
from mt35e_flasher.mt35e import MT35E_PROG_SIZE, FlashError
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu


class LiveBackupTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.session = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.session.close()

    def test_backup_image_and_identifiers_json(self):
        progress: list[tuple[int, int]] = []
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_path = tmp_path / "logs" / "program.log"
            steps: list[str] = []
            result = make_live_backup(
                self.session.client,
                out_dir=tmp_path / "backups",
                log_path=log_path,
                timestamp="20260101-120000",
                progress=lambda d, t: progress.append((d, t)),
                step=steps.append,
                reset_delay_s=0.0,
                settle_delay_s=0.0,
                adapter_label="SIM",
                voltage_mv=13800,
            )
            self.assertEqual(result.size, MT35E_PROG_SIZE)
            self.assertEqual(result.backup_path.name, "W0L0TEST000000001_20260101-120000.bin")
            expected = bytes(self.ecu.prog_region)
            self.assertEqual(result.backup_path.read_bytes(), expected)
            self.assertEqual(result.vin, "W0L0TEST000000001")
            self.assertEqual(result.shopcode, "T123456789")
            self.assertEqual(result.programming_date, "2026-12-31")
            self.assertFalse(result.is_stock)
            self.assertEqual(result.sum16, sum(expected) & 0xFFFF)
            self.assertEqual(progress[-1], (MT35E_PROG_SIZE, MT35E_PROG_SIZE))

            self.assertTrue(result.ident_json_path.exists())
            self.assertEqual(result.ident_json_path.name, "W0L0TEST000000001_20260101-120000_ident.json")
            payload = json.loads(result.ident_json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["vin"], "W0L0TEST000000001")
            self.assertEqual(payload["shopcode"], "T123456789")
            self.assertEqual(payload["programming_date"], "2026-12-31")
            self.assertIn("0x80", payload["identifiers"])
            self.assertIn("57 30 4C 30", payload["identifiers"]["0x80"]["raw_hex"])
            self.assertEqual(payload["backup"]["file"], result.backup_path.name)
            self.assertEqual(payload["backup"]["size"], MT35E_PROG_SIZE)
            self.assertEqual(payload["backup"]["sum16"], f"{result.sum16:04X}")
            self.assertFalse(payload["backup"]["matches_stock"])
            self.assertEqual(payload["backup"]["adapter"], "SIM")
            self.assertEqual(len(payload["dtcs_before"]), 3)
            self.assertEqual(payload["dtcs_before"][0]["code"], "P0171")
            self.assertEqual(result.dtcs_before is not None and len(result.dtcs_before), 3)
            # A copy is placed next to the program log as well.
            self.assertIsNotNone(result.log_ident_json_path)
            assert result.log_ident_json_path is not None
            self.assertEqual(result.log_ident_json_path, tmp_path / "logs" / "program_ident.json")
            self.assertEqual(
                result.log_ident_json_path.read_text(encoding="utf-8"),
                result.ident_json_path.read_text(encoding="utf-8"),
            )
            # The session is left open again (11 01 + fast init) for programming.
            self.assertTrue(self.session.client.comm_active)
            self.assertTrue(any("папка бэкапа" in s for s in steps), steps)
            self.assertTrue(
                any("Переинициализация после бэкапа" in s and "fast init" in s for s in steps),
                steps,
            )

    def test_backup_target_checks_space_permissions_and_bad_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "new_backups"
            check = check_backup_target(target, min_free_bytes=1)
            self.assertEqual(check.path, target)
            self.assertTrue(target.is_dir())
            self.assertGreaterEqual(check.free_bytes, 1)
            self.assertIn("запись доступна", check.line())
            self.assertIn("свободно", check.line())
            # No leftover probe files.
            self.assertEqual(list(target.iterdir()), [])

            with self.assertRaises(FlashError) as cm:
                check_backup_target(target, min_free_bytes=10**18)
            self.assertIn("недостаточно свободного места", str(cm.exception))

            not_a_dir = tmp_path / "file.txt"
            not_a_dir.write_text("x", encoding="utf-8")
            with self.assertRaises(FlashError) as cm:
                check_backup_target(not_a_dir)
            self.assertIn("недоступна", str(cm.exception))

    def test_backup_fails_before_reading_if_target_is_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "occupied"
            bad.write_text("not a directory", encoding="utf-8")
            with self.assertRaises(FlashError) as cm:
                make_live_backup(
                    self.session.client,
                    out_dir=bad,
                    reset_delay_s=0.0,
                    settle_delay_s=0.0,
                )
            self.assertIn("живого бэкапа", str(cm.exception))
            # Nothing was read from the ECU: session communication state unchanged.
            self.assertTrue(self.session.client.comm_active)

    def test_validate_existing_backup(self):
        from mt35e_flasher.gui_logic import MT35E_STOCK_PATH

        stock = Path(__file__).resolve().parents[1] / MT35E_STOCK_PATH
        if not stock.exists():
            self.skipTest("стоковый дамп отсутствует")
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "existing.bin"
            good.write_bytes(stock.read_bytes())
            check = validate_existing_backup(good)
            self.assertEqual(check.size, 491520)
            self.assertTrue(check.is_stock)
            self.assertEqual(check.sum16, 0x133E)
            self.assertIn("КС OK", check.line())

            bad = Path(tmp) / "bad.bin"
            data = bytearray(stock.read_bytes())
            data[0x100] ^= 0xFF
            bad.write_bytes(bytes(data))
            with self.assertRaises(FlashError) as cm:
                validate_existing_backup(bad)
            self.assertIn("внутренняя КС", str(cm.exception))

            short = Path(tmp) / "short.bin"
            short.write_bytes(b"\x00" * 1024)
            with self.assertRaises(FlashError) as cm:
                validate_existing_backup(short)
            self.assertIn("491520", str(cm.exception))

            with self.assertRaises(FlashError):
                validate_existing_backup(Path(tmp) / "missing.bin")

    def test_second_backup_same_timestamp_gets_unique_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            first = make_live_backup(
                self.session.client,
                out_dir=tmp_path,
                timestamp="20260101-120000",
                reset_delay_s=0.0,
                settle_delay_s=0.0,
            )
            second = make_live_backup(
                self.session.client,
                out_dir=tmp_path,
                timestamp="20260101-120000",
                reset_delay_s=0.0,
                settle_delay_s=0.0,
            )
            self.assertNotEqual(first.backup_path, second.backup_path)
            self.assertEqual(second.backup_path.name, "W0L0TEST000000001_20260101-120000_2.bin")
            self.assertTrue(second.backup_path.exists())
            self.assertTrue(second.ident_json_path.exists())


if __name__ == "__main__":
    unittest.main()
