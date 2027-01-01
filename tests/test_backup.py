"""Tests for the pre-programming live backup and identifiers JSON."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.backup import make_live_backup
from mt35e_flasher.mt35e import MT35E_PROG_SIZE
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
            result = make_live_backup(
                self.session.client,
                out_dir=tmp_path / "backups",
                log_path=log_path,
                timestamp="20260101-120000",
                progress=lambda d, t: progress.append((d, t)),
                reset_delay_s=0.0,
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

    def test_second_backup_same_timestamp_gets_unique_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            first = make_live_backup(
                self.session.client,
                out_dir=tmp_path,
                timestamp="20260101-120000",
                reset_delay_s=0.0,
            )
            second = make_live_backup(
                self.session.client,
                out_dir=tmp_path,
                timestamp="20260101-120000",
                reset_delay_s=0.0,
            )
            self.assertNotEqual(first.backup_path, second.backup_path)
            self.assertEqual(second.backup_path.name, "W0L0TEST000000001_20260101-120000_2.bin")
            self.assertTrue(second.backup_path.exists())
            self.assertTrue(second.ident_json_path.exists())


if __name__ == "__main__":
    unittest.main()
