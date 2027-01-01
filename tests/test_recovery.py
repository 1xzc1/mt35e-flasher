"""Tests for explicit interrupted-flash recovery backups."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from mt35e_flasher.backup import build_identifiers_payload
from mt35e_flasher.gui_logic import MT35E_STOCK_PATH
from mt35e_flasher.mt35e import (
    MT35E_PROG_SIZE,
    identify_ecu,
    mt35e_image_checksum,
)
from mt35e_flasher.recovery import find_recent_backup, load_recovery_pair
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu

ROOT = Path(__file__).resolve().parents[1]
STOCK = ROOT / MT35E_STOCK_PATH


@unittest.skipUnless(STOCK.exists(), "стоковый дамп отсутствует в incoming/dumps")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.data = STOCK.read_bytes()
        self.ecu = SimulatedMT35EEcu()
        self.session = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.session.close()

    def _make_pair(self, directory: Path, stem: str = "W0L0TEST000000001_20270101-120000") -> tuple[Path, Path]:
        ident = identify_ecu(self.session.client, ids=(0x80,))
        bin_path = directory / f"{stem}.bin"
        bin_path.write_bytes(self.data)
        import hashlib

        payload = build_identifiers_payload(
            ident,
            backup_path=bin_path,
            sha256=hashlib.sha256(self.data).hexdigest(),
            sum16=mt35e_image_checksum(self.data),
            size=len(self.data),
            is_stock=True,
        )
        json_path = directory / f"{stem}_ident.json"
        json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return bin_path, json_path

    def test_load_and_find_recent_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            bin_path, json_path = self._make_pair(directory)
            rb = load_recovery_pair(bin_path, json_path)
            self.assertEqual(rb.vin, "W0L0TEST000000001")
            self.assertEqual(rb.shopcode, "T123456789")
            self.assertEqual(rb.programming_date, "2026-12-31")
            self.assertEqual(rb.size, MT35E_PROG_SIZE)
            self.assertIn("Z16XEP", [t.value for t in rb.compat.tokens])
            found = find_recent_backup(directory)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found.backup_path, bin_path)
            text = "\n".join(rb.lines())
            self.assertIn("W0L0TEST000000001", text)
            self.assertIn("T123456789", text)
            self.assertIn("токены 1A 80 совпадают", text)

    def test_old_backup_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            bin_path, json_path = self._make_pair(directory)
            old = time.time() - 3 * 3600
            os.utime(bin_path, (old, old))
            os.utime(json_path, (old, old))
            self.assertIsNone(find_recent_backup(directory))
            with self.assertRaises(ValueError) as cm:
                load_recovery_pair(bin_path, json_path)
            self.assertIn("слишком старый", str(cm.exception))
            # Explicit recovery revalidation can opt out of the age limit.
            rb = load_recovery_pair(bin_path, json_path, max_age_hours=None)
            self.assertEqual(rb.vin, "W0L0TEST000000001")

    def test_invalid_pairs_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            bin_path, json_path = self._make_pair(directory)
            # Wrong internal checksum / marker.
            bad = bytearray(self.data)
            bad[0x100] ^= 0xFF
            bin_path.write_bytes(bytes(bad))
            with self.assertRaises(ValueError) as cm:
                load_recovery_pair(bin_path, json_path, max_age_hours=None)
            self.assertIn("внутренняя КС", str(cm.exception))

            # Restore image, break SHA in JSON.
            bin_path.write_bytes(self.data)
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            payload["backup"]["sha256"] = "0" * 64
            json_path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                load_recovery_pair(bin_path, json_path, max_age_hours=None)
            self.assertIn("SHA-256", str(cm.exception))

            # Missing raw 1A 80.
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            payload["identifiers"].pop("0x80")
            json_path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                load_recovery_pair(bin_path, json_path, max_age_hours=None)
            self.assertIn("1A 80", str(cm.exception))

    def test_find_skips_invalid_and_returns_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            bad_bin, bad_json = self._make_pair(directory, stem="BAD_20270101-100000")
            bad_bin.write_bytes(b"\x00" * MT35E_PROG_SIZE)
            old_bin, old_json = self._make_pair(directory, stem="OLD_20270101-110000")
            old_time = time.time() - 600
            os.utime(old_bin, (old_time, old_time))
            os.utime(old_json, (old_time, old_time))
            new_bin, new_json = self._make_pair(directory, stem="NEW_20270101-120000")
            new_time = time.time() - 10
            os.utime(new_bin, (new_time, new_time))
            os.utime(new_json, (new_time, new_time))
            found = find_recent_backup(directory)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found.backup_path, new_bin)


if __name__ == "__main__":
    unittest.main()
