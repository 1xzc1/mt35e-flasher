"""Tests for the mini firmware editor (systems + fan thresholds)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.editor import (
    EGR_MASK_WORDS,
    FAN_PRESET_RAW,
    FAN_STOCK_RAW,
    FirmwareEditor,
    UnconfirmedRevisionError,
    default_edited_path,
    default_fan_profiles_path,
    delete_fan_profile,
    ect_from_raw,
    load_fan_profiles,
    load_image_bytes,
    raw_for_ect,
    save_fan_profile,
    validate_fan_stages,
)
from mt35e_flasher.firmware import FirmwareError
from mt35e_flasher.mt35e import mt35e_fix_calibration_checksum, mt35e_verify_calibration_checksum

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "x0900001"
STOCK = WORK / "x0900001_safe_baseline_480k.bin"
CAND_EGR = WORK / "x0900001_egr_off_480k.bin"
CAND_COMBO = WORK / "x0900001_e2_egr_off_fan108_105_480k.bin"


class EditorTests(unittest.TestCase):
    def setUp(self):
        if not STOCK.exists():
            self.skipTest("стоковый образ отсутствует в work/x0900001")
        self.stock = STOCK.read_bytes()
        self.combo = CAND_COMBO.read_bytes() if CAND_COMBO.exists() else None

    def test_stock_detection(self):
        ed = FirmwareEditor(self.stock)
        egr = ed.egr_state()
        e2 = ed.e2_state()
        self.assertIs(egr.enabled, True)
        self.assertIs(e2.enabled, False)
        self.assertTrue(ed.fan_is_stock())
        self.assertEqual(ed.fan_raw(), FAN_STOCK_RAW)
        self.assertEqual(ed.fan_profile(), "Стоковый профиль")
        self.assertTrue(ed.is_stock)
        self.assertFalse(ed.has_unsaved_changes)
        self.assertEqual(ed.sum16, 0x133E)
        stages = [(s.on_c, s.off_c) for s in ed.fan_stages()]
        self.assertEqual(stages, [(111, 108), (113, 110), (116, 113), (116, 113)])

    def test_editor_rejects_other_software_revision(self):
        # Patch offsets are confirmed only for x0900001 (FHWC/D06001/...).
        other = bytearray(self.stock)
        idx = other.find(b"FHWC")
        self.assertGreater(idx, 0)
        other[idx : idx + 4] = b"ZZZZ"
        other = mt35e_fix_calibration_checksum(bytes(other))
        with self.assertRaises(UnconfirmedRevisionError):
            FirmwareEditor(other)

    def test_editor_allows_other_revision_with_explicit_override(self):
        other = bytearray(self.stock)
        idx = other.find(b"FHWC")
        other[idx : idx + 4] = b"ZZZZ"
        other = mt35e_fix_calibration_checksum(bytes(other))
        ed = FirmwareEditor(other, allow_unknown_revision=True)
        self.assertFalse(ed.confirmed_revision)
        self.assertTrue(ed.unverified_revision)
        ed.set_egr(False)
        self.assertIs(ed.egr_state().enabled, False)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "other_rev_edited.bin"
            ed.save_as(out)
            report = out.with_name("other_rev_edited_changes.txt").read_text(encoding="utf-8")
            saved = out.read_bytes()
        self.assertIn("не опознан как подтверждённая ревизия x0900001", report)
        self.assertTrue(mt35e_verify_calibration_checksum(saved))

    def test_patched_detection(self):
        if self.combo is None:
            self.skipTest("комбо-кандидат отсутствует")
        ed = FirmwareEditor(self.combo)
        self.assertIs(ed.egr_state().enabled, False)
        self.assertIs(ed.e2_state().enabled, True)
        self.assertTrue(ed.fan_is_preset())
        self.assertEqual(ed.fan_raw(), FAN_PRESET_RAW)
        self.assertIn("108/105", ed.fan_profile())
        self.assertEqual(
            [(s.on_c, s.off_c) for s in ed.fan_stages()],
            [(108, 105), (112, 109), (114, 111), (114, 111)],
        )
        self.assertEqual(ed.sum16, 0xF401)

    def test_build_combo_from_stock_matches_candidate(self):
        if self.combo is None:
            self.skipTest("комбо-кандидат отсутствует")
        ed = FirmwareEditor(self.stock)
        ed.set_egr(False)
        ed.set_e2(True)
        ed.set_fan_preset()
        self.assertIs(ed.egr_state().enabled, False)
        self.assertIs(ed.e2_state().enabled, True)
        self.assertTrue(ed.fan_is_preset())
        self.assertEqual(bytes(ed.data), self.combo)
        self.assertEqual(ed.sum16, 0xF401)
        self.assertTrue(mt35e_verify_calibration_checksum(bytes(ed.data)))

    def test_restore_stock_from_combo(self):
        if self.combo is None:
            self.skipTest("комбо-кандидат отсутствует")
        ed = FirmwareEditor(self.combo)
        ed.set_egr(True)
        ed.set_e2(False)
        ed.set_fan_stock()
        self.assertIs(ed.egr_state().enabled, True)
        self.assertIs(ed.e2_state().enabled, False)
        self.assertTrue(ed.fan_is_stock())
        self.assertEqual(bytes(ed.data), self.stock)
        self.assertEqual(ed.sum16, 0x133E)
        self.assertTrue(ed.has_unsaved_changes)  # differs from the opened combo image

    def test_toggle_roundtrip_on_custom_egr_maps_preserved(self):
        # Non-stock EGR map value should survive OFF -> ON when it was active on open.
        custom = bytearray(self.stock)
        custom[0x72500] = 0x77
        custom = mt35e_fix_calibration_checksum(bytes(custom))
        ed = FirmwareEditor(custom)
        self.assertIs(ed.egr_state().enabled, True)
        ed.set_egr(False)
        self.assertIs(ed.egr_state().enabled, False)
        ed.set_egr(True)
        self.assertEqual(ed.data[0x72500], 0x77)
        self.assertIs(ed.egr_state().enabled, True)

    def test_mixed_states_detected(self):
        data = bytearray(self.stock)
        data[0x72C6A:0x72C6C] = b"\x00\x00"  # one of five E2 masks
        data[0x724D0:0x726CE] = b"\x00" * (0x726CE - 0x724D0)  # maps zero, masks stock
        fixed = mt35e_fix_calibration_checksum(bytes(data))
        ed = FirmwareEditor(fixed)
        self.assertIsNone(ed.egr_state().enabled)
        self.assertIn("смешанное", ed.egr_state().detail)
        self.assertIsNone(ed.e2_state().enabled)
        self.assertIn("1 из 5", ed.e2_state().detail)

    def test_custom_fan_values_and_validation(self):
        ed = FirmwareEditor(self.stock)
        ed.set_fan_custom([(100, 97), (105, 102), (108, 105), (109, 106)])
        stages = [(s.on_c, s.off_c) for s in ed.fan_stages()]
        self.assertEqual(stages, [(100, 97), (105, 102), (108, 105), (109, 106)])
        self.assertEqual(ed.fan_profile(), "Пользовательский профиль")
        self.assertTrue(mt35e_verify_calibration_checksum(bytes(ed.data)))
        with self.assertRaises(ValueError):
            ed.set_fan_custom([(105, 105), (105, 102), (108, 105), (109, 106)])
        with self.assertRaises(ValueError):
            ed.set_fan_custom([(10, 5), (105, 102), (108, 105), (109, 106)])
        with self.assertRaises(ValueError):
            ed.set_fan_custom([(105, 102), (108, 105)])
        self.assertEqual(ect_from_raw(raw_for_ect(105)), 105)
        self.assertEqual(raw_for_ect(108), 199)

    def test_save_as_and_unmodified_other_bytes(self):
        ed = FirmwareEditor(self.stock)
        before = bytes(ed.data)
        ed.set_egr(False)
        changed = bytes(ed.data)
        # Only EGR maps/masks and checksum may differ.
        diff = [i for i in range(len(before)) if before[i] != changed[i]]
        allowed = set(range(0x724D0, 0x726CE)) | {0x70000, 0x70001}
        for off in EGR_MASK_WORDS:
            allowed.update((off, off + 1))
        self.assertTrue(all(i in allowed for i in diff), diff[:10])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.bin"
            saved = ed.save_as(out)
            self.assertEqual(saved, out)
            self.assertTrue(mt35e_verify_calibration_checksum(out.read_bytes()))
            self.assertFalse(ed.has_unsaved_changes)
            self.assertTrue(ed.egr_state().enabled is False)
            self.assertEqual(ed.path, str(out))
            # Reset restores the last saved baseline.
            ed.set_e2(True)
            self.assertTrue(ed.has_unsaved_changes)
            ed.reset_changes()
            self.assertFalse(ed.has_unsaved_changes)
            self.assertEqual(out.read_bytes(), bytes(ed.data))

    def test_save_as_writes_changes_report(self):
        ed = FirmwareEditor(self.stock)
        ed.set_egr(False)
        ed.set_e2(True)
        ed.set_fan_preset()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "tuned.bin"
            ed.save_as(out)
            report_path = out.with_name("tuned_changes.txt")
            self.assertTrue(report_path.exists())
            self.assertEqual(ed.changes_report_path, report_path)
            report = report_path.read_text(encoding="utf-8")
        self.assertIn("Отчёт об изменениях MT35E Flasher", report)
        self.assertIn("EGR: ВКЛ -> ВЫКЛ", report)
        self.assertIn("E2: ВЫКЛ -> ВКЛ", report)
        self.assertIn("Вентилятор: Стоковый профиль -> Наш профиль 108/105", report)
        self.assertIn("Ступень 1: 111/108 -> 108/105 °C", report)
        self.assertIn("Внутренняя КС: 8AC6 -> 36F3", report)
        self.assertIn("31 02 (sum16): 133E -> F401", report)
        self.assertIn("обнулены карты открытия 0x724D0..0x726CD", report)
        self.assertIn("таблица H 0x73398..0x7339F:", report)
        self.assertIn("0x73398..0x7339F — 8 байт", report)
        self.assertIn("Изменено байт:", report)

    def test_changes_report_without_edits(self):
        ed = FirmwareEditor(self.stock)
        report = ed.changes_report(saved_path="copy.bin")
        self.assertIn("EGR: без изменений (ВКЛ)", report)
        self.assertIn("E2: без изменений (ВЫКЛ)", report)
        self.assertIn("Вентилятор: без изменений (Стоковый профиль", report)
        self.assertIn("Внутренняя КС: 8AC6 -> 8AC6", report)
        self.assertIn("Изменения байт: нет", report)

    def test_fan_profile_store_roundtrip(self):
        stages_92 = [(95, 92), (100, 97), (105, 102), (108, 105)]
        stages_88 = [(91, 88), (96, 93), (101, 98), (104, 101)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            self.assertEqual(load_fan_profiles(path), [])
            saved = save_fan_profile("Термостат 92 °C", stages_92, path)
            self.assertEqual(saved.name, "Термостат 92 °C")
            self.assertEqual(saved.stages, tuple(tuple(x) for x in stages_92))
            self.assertEqual(saved.stages_text(), "95/92 → 100/97 → 105/102 → 108/105")
            save_fan_profile("Термостат 88 °C", stages_88, path)
            loaded = load_fan_profiles(path)
            self.assertEqual([p.name for p in loaded], ["Термостат 92 °C", "Термостат 88 °C"])
            self.assertEqual(loaded[0].stages, tuple(tuple(x) for x in stages_92))
            self.assertEqual(loaded[1].stages, tuple(tuple(x) for x in stages_88))

            # Same name (case-insensitive) replaces the preset in place.
            save_fan_profile("термостат 92 °C", [(96, 93), (100, 97), (105, 102), (108, 105)], path)
            loaded = load_fan_profiles(path)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0].name, "термостат 92 °C")
            self.assertEqual(loaded[0].stages[0], (96, 93))

            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["version"], 1)
            self.assertEqual(raw["profiles"][0]["name"], "термостат 92 °C")
            self.assertEqual(raw["profiles"][0]["stages"][0], [96, 93])

            self.assertTrue(delete_fan_profile("ТЕРМОСТАТ 88 °C", path))
            self.assertEqual([p.name for p in load_fan_profiles(path)], ["термостат 92 °C"])
            self.assertFalse(delete_fan_profile("Нет такого", path))

    def test_fan_profile_validation_and_errors(self):
        stages = [(95, 92), (100, 97), (105, 102), (108, 105)]
        self.assertEqual(validate_fan_stages(stages), tuple(tuple(x) for x in stages))
        with self.assertRaises(ValueError):
            validate_fan_stages(stages[:3])
        with self.assertRaises(ValueError):
            validate_fan_stages([(92, 95), (100, 97), (105, 102), (108, 105)])
        with self.assertRaises(ValueError):
            validate_fan_stages([(141, 138), (100, 97), (105, 102), (108, 105)])
        with self.assertRaises(ValueError):
            validate_fan_stages([(95, 92), (100, 97), (105, 102), ("x", 105)])  # type: ignore[list-item]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            with self.assertRaises(ValueError):
                save_fan_profile("   ", stages, path)
            with self.assertRaises(ValueError):
                save_fan_profile("x" * 81, stages, path)
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                load_fan_profiles(path)
            self.assertIn("не удалось прочитать профили", str(cm.exception))
            path.write_text(json.dumps({"profiles": [{"name": "bad", "stages": [[92, 95]]}]}), encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                load_fan_profiles(path)
            self.assertIn("bad", str(cm.exception))
            path.write_text(json.dumps([{"name": "ok", "stages": stages}]), encoding="utf-8")
            self.assertEqual([p.name for p in load_fan_profiles(path)], ["ok"])

    def test_fan_profiles_default_path_env_override(self):
        import os

        old = os.environ.get("MT35E_FAN_PROFILES")
        try:
            os.environ.pop("MT35E_FAN_PROFILES", None)
            self.assertEqual(default_fan_profiles_path(), Path("fan_profiles.json"))
            os.environ["MT35E_FAN_PROFILES"] = "/tmp/custom_profiles.json"
            self.assertEqual(default_fan_profiles_path(), Path("/tmp/custom_profiles.json"))
        finally:
            if old is None:
                os.environ.pop("MT35E_FAN_PROFILES", None)
            else:
                os.environ["MT35E_FAN_PROFILES"] = old

    def test_load_bad_images_rejected(self):
        with self.assertRaises(FirmwareError):
            FirmwareEditor(b"\x00" * 1024)
        bad_marker = bytearray(self.stock)
        bad_marker[0x70002] = 0xAA
        with self.assertRaises(FirmwareError):
            FirmwareEditor(bytes(bad_marker))

    def test_load_gzip_and_bad_checksum_fixed_on_load(self):
        import gzip

        with tempfile.TemporaryDirectory() as tmp:
            data = bytearray(self.stock)
            data[0x100] ^= 0xFF
            gz = Path(tmp) / "x0900001.bin1"
            gz.write_bytes(gzip.compress(bytes(data)))
            raw = load_image_bytes(gz)
            self.assertEqual(len(raw), len(self.stock))
            ed = FirmwareEditor(raw)
            self.assertTrue(ed.checksum_fixed_on_load)
            self.assertTrue(mt35e_verify_calibration_checksum(bytes(ed.data)))
            self.assertEqual(ed.fan_raw(), FAN_STOCK_RAW)
            # The unknown edit at 0x100 is preserved.
            self.assertEqual(ed.data[0x100], self.stock[0x100] ^ 0xFF)

    def test_default_edited_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "dump.bin"
            self.assertEqual(default_edited_path(src), Path(tmp) / "dump_edited.bin")
            (Path(tmp) / "dump_edited.bin").write_bytes(b"x")
            self.assertEqual(default_edited_path(src), Path(tmp) / "dump_edited_2.bin")
            self.assertEqual(
                default_edited_path(Path(tmp) / "dump_edited.bin"),
                Path(tmp) / "dump_edited_2.bin",
            )


if __name__ == "__main__":
    unittest.main()
