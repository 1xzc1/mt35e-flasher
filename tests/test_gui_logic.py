"""Tests for GUI-independent logic: local image check, pre-flight, terminal guard."""

from __future__ import annotations

import gzip
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.firmware import FirmwareError
from mt35e_flasher.gui_logic import (
    MT35E_STOCK_CRC32,
    MT35E_STOCK_FILENAME,
    MT35E_STOCK_MD5,
    MT35E_STOCK_PATH,
    MT35E_STOCK_SHA256,
    MT35E_STOCK_SUM16,
    PROGRAM_CHECKLIST_ITEMS,
    ImageReport,
    build_preflight_report,
    default_fixed_path,
    detect_local_shopcode,
    evaluate_program_readiness,
    fix_image_checksum_file,
    format_program_progress,
    inspect_image_file,
    parse_flash_plan_shopcode,
    parse_shopcode_file,
    parse_vit_shopcode,
    terminal_guard,
    validate_program_fields,
)
from mt35e_flasher.mt35e import MT35E_PROG_BLOCKS, MT35E_PROG_SIZE, mt35e_fix_calibration_checksum

ROOT = Path(__file__).resolve().parents[1]
STOCK = ROOT / MT35E_STOCK_PATH


@unittest.skipUnless(STOCK.exists(), "стоковый дамп отсутствует в incoming/dumps")
class InspectImageTests(unittest.TestCase):
    def test_stock_image_hashes_and_verdict(self):
        report = inspect_image_file(STOCK)
        self.assertTrue(report.is_prog_size)
        self.assertTrue(report.is_stock)
        self.assertFalse(report.compressed)
        self.assertEqual(report.size, MT35E_PROG_SIZE)
        self.assertEqual(report.sha256, MT35E_STOCK_SHA256)
        self.assertEqual(report.md5, MT35E_STOCK_MD5)
        self.assertEqual(report.crc32, MT35E_STOCK_CRC32)
        self.assertEqual(report.sum16, MT35E_STOCK_SUM16)
        self.assertEqual(report.warnings, ())
        self.assertTrue(report.internal_checksum_valid)
        self.assertEqual(report.cal_checksum_stored, 0x8AC6)
        self.assertEqual(report.cal_checksum_calc, 0x8AC6)
        self.assertEqual(report.cal_marker, 0xDC)
        text = "\n".join(report.lines())
        self.assertIn(MT35E_STOCK_SHA256, text)
        self.assertIn("133E", text)
        self.assertIn("Внутр.КС: 8AC6 ✓", text)
        self.assertIn("совпадает со стоковым образом", text)
        self.assertIn(MT35E_STOCK_FILENAME, text)

    def test_gzip_cache_file_is_decompressed(self):
        data = STOCK.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x0900001.bin1"
            path.write_bytes(gzip.compress(data))
            report = inspect_image_file(path)
        self.assertTrue(report.compressed)
        self.assertTrue(report.is_stock)
        self.assertEqual(report.size, MT35E_PROG_SIZE)
        self.assertEqual(report.sha256, MT35E_STOCK_SHA256)
        self.assertIn("gzip", "\n".join(report.lines()))

    def test_modified_image_same_size_is_not_stock(self):
        data = bytearray(STOCK.read_bytes())
        original = data[100]
        data[100] ^= 0xFF
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modified.bin"
            path.write_bytes(bytes(data))
            report = inspect_image_file(path)
        self.assertTrue(report.is_prog_size)
        self.assertFalse(report.is_stock)
        self.assertNotEqual(report.sha256, MT35E_STOCK_SHA256)
        self.assertEqual(report.sum16, (MT35E_STOCK_SUM16 - original + data[100]) & 0xFFFF)
        self.assertFalse(report.internal_checksum_valid)
        self.assertNotEqual(report.cal_checksum_stored, report.cal_checksum_calc)
        self.assertTrue(any("отличается от стокового" in w for w in report.warnings))
        self.assertTrue(any("внутренняя контрольная сумма не совпадает" in w for w in report.warnings))
        text = "\n".join(report.lines())
        self.assertIn("отличается от стокового образа", text)
        self.assertIn("Внутр.КС: ✗", text)
        self.assertIn("checksum FILE --fix", text)

    def test_modified_image_with_fixed_checksum_is_valid(self):
        data = bytearray(STOCK.read_bytes())
        data[0x100] ^= 0x80
        data[0x70100] ^= 0x55
        fixed = mt35e_fix_calibration_checksum(bytes(data))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tuned.bin"
            path.write_bytes(fixed)
            report = inspect_image_file(path)
        self.assertTrue(report.is_prog_size)
        self.assertFalse(report.is_stock)
        self.assertTrue(report.internal_checksum_valid)
        self.assertEqual(report.cal_checksum_stored, report.cal_checksum_calc)
        self.assertNotEqual(report.cal_checksum_stored, 0x8AC6)
        self.assertTrue(any("модифицированный образ; внутренняя КС верна" in w for w in report.warnings))
        self.assertFalse(any("не совпадает" in w for w in report.warnings))
        text = "\n".join(report.lines())
        self.assertIn("Внутр.КС:", text)
        self.assertIn("✓", text)
        self.assertIn("отличается от стокового образа", text)

    def test_bad_marker_image(self):
        data = bytearray(STOCK.read_bytes())
        data[0x70002] = 0xAA
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "badmarker.bin"
            path.write_bytes(bytes(data))
            report = inspect_image_file(path)
        self.assertFalse(report.internal_checksum_valid)
        self.assertFalse(report.cal_marker_ok)
        text = "\n".join(report.lines())
        self.assertIn("маркер 0xAA", text)
        self.assertIn("формат не MT35E 2.1", text)
        self.assertTrue(any("маркер" in w for w in report.warnings))

    def test_wrong_size_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "small.bin"
            path.write_bytes(b"\xFF" * 1024)
            report = inspect_image_file(path)
        self.assertFalse(report.is_prog_size)
        self.assertFalse(report.is_stock)
        self.assertIsNone(report.internal_checksum_valid)
        self.assertEqual(report.size, 1024)
        self.assertTrue(any("не равен" in w for w in report.warnings))
        self.assertIn("нужен образ", "\n".join(report.lines()))

    def test_missing_file_raises(self):
        with self.assertRaises(FirmwareError):
            inspect_image_file("/nonexistent/mt35e.bin")

    def test_broken_gzip_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.bin1"
            path.write_bytes(b"\x1f\x8b" + b"\x00" * 10)
            with self.assertRaises(FirmwareError):
                inspect_image_file(path)


def _stock_report_or_raise(case: unittest.TestCase):
    if not STOCK.exists():
        case.skipTest("стоковый дамп отсутствует в incoming/dumps")
    return inspect_image_file(STOCK)


class PreflightReportTests(unittest.TestCase):
    def _ok_kwargs(self, **overrides):
        image = _stock_report_or_raise(self)
        kw = dict(
            image=image,
            image_error=None,
            voltage_mv=13750,
            voltage_warning=None,
            ecu_is_mt35e=True,
            ecu_summary="80=DELCO; 81=MT35E 2.1",
            vin="W0L0TEST000000001",
            ecu_error=None,
            shopcode="T123456789",
            prog_date="2026-12-31",
        )
        kw.update(overrides)
        return kw

    def test_all_ok(self):
        rep = build_preflight_report(**self._ok_kwargs())
        text = "\n".join(rep.lines)
        self.assertTrue(rep.ok)
        self.assertIn("✓ Образ: 491520 байт", text)
        self.assertIn("sum16 133E", text)
        self.assertIn("✓ Питание: 13.75 В", text)
        self.assertIn("✓ ЭБУ: опознан как MT35E/Delphi", text)
        self.assertIn("VIN W0L0TEST000000001", text)
        self.assertIn("✓ Shopcode (1A 80): T123456789", text)
        self.assertIn("2026-12-31", text)
        self.assertIn("☐ SPS/Tech2Win закрыты", text)
        self.assertIn("☐ Зажигание ON", text)
        self.assertIn("Итог: безопасные проверки пройдены", text)

    def test_ecu_not_recognised_fails(self):
        rep = build_preflight_report(**self._ok_kwargs(ecu_is_mt35e=False, ecu_summary="80=UNKNOWN"))
        self.assertFalse(rep.ok)
        self.assertIn("✗ ЭБУ: не опознан", "\n".join(rep.lines))
        self.assertIn("не всё готово", "\n".join(rep.lines))

    def test_missing_image_fails(self):
        rep = build_preflight_report(**self._ok_kwargs(image=None, image_error="файл не выбран"))
        self.assertFalse(rep.ok)
        self.assertIn("✗ Образ: файл не выбран", "\n".join(rep.lines))

    def test_low_voltage_fails(self):
        rep = build_preflight_report(**self._ok_kwargs(voltage_mv=9000))
        self.assertFalse(rep.ok)
        self.assertIn("✗ Питание: 9.00 В", "\n".join(rep.lines))

    def test_unknown_voltage_fails(self):
        rep = build_preflight_report(**self._ok_kwargs(voltage_mv=None, voltage_warning="нет связи"))
        self.assertFalse(rep.ok)
        self.assertIn("не удалось измерить", "\n".join(rep.lines))

    def test_voltage_above_threshold_with_warning_is_ok(self):
        rep = build_preflight_report(**self._ok_kwargs(voltage_mv=10800, voltage_warning="низкое напряжение"))
        self.assertTrue(rep.ok)
        text = "\n".join(rep.lines)
        self.assertIn("✓ Питание: 10.80 В", text)
        self.assertIn("предупреждение", text)

    def test_ecu_error_fails(self):
        rep = build_preflight_report(**self._ok_kwargs(ecu_is_mt35e=False, ecu_error="нет ответа"))
        self.assertFalse(rep.ok)
        self.assertIn("✗ ЭБУ: ошибка идентификации", "\n".join(rep.lines))

    def test_modified_image_bad_checksum_fails_preflight(self):
        _stock_report_or_raise(self)
        data = bytearray(STOCK.read_bytes())
        data[0] ^= 0x01
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mod.bin"
            path.write_bytes(bytes(data))
            image = inspect_image_file(path)
        rep = build_preflight_report(**self._ok_kwargs(image=image))
        self.assertFalse(rep.ok)
        text = "\n".join(rep.lines)
        self.assertIn("модифицированный образ", text)
        self.assertIn("✗ Внутренняя КС", text)
        self.assertIn("checksum FILE --fix", text)

    def test_modified_image_fixed_checksum_passes_preflight(self):
        _stock_report_or_raise(self)
        data = bytearray(STOCK.read_bytes())
        data[0] ^= 0x01
        fixed = mt35e_fix_calibration_checksum(bytes(data))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mod_fixed.bin"
            path.write_bytes(fixed)
            image = inspect_image_file(path)
        rep = build_preflight_report(**self._ok_kwargs(image=image))
        self.assertTrue(rep.ok)
        text = "\n".join(rep.lines)
        self.assertIn("модифицированный образ", text)
        self.assertIn("✓ Внутренняя КС:", text)
        self.assertIn("образ модифицированный", text)

    def test_bad_marker_image_fails_preflight(self):
        _stock_report_or_raise(self)
        data = bytearray(STOCK.read_bytes())
        data[0x70002] = 0x00
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad_marker.bin"
            path.write_bytes(bytes(data))
            image = inspect_image_file(path)
        rep = build_preflight_report(**self._ok_kwargs(image=image))
        self.assertFalse(rep.ok)
        text = "\n".join(rep.lines)
        self.assertIn("✗ Внутренняя КС: маркер 0x00", text)
        self.assertIn("не MT35E 2.1", text)


class TerminalGuardTests(unittest.TestCase):
    def test_safe_requests_pass_without_confirmation(self):
        for req in (b"", b"\x1A\x90", b"\x3E", b"\x10\x85", b"\x23\x44", b"\x35\x00", b"\x18\x02\xFF\x00"):
            self.assertIsNone(terminal_guard(req), req)

    def test_dangerous_requests_require_confirmation(self):
        cases = {
            b"\x10\x81": "смена сессии",
            b"\x27\x01": "SecurityAccess",
            b"\x27\x02\x4B\xF8": "27 02",
            b"\x31\x01": "рутина 31",
            b"\x31\xFD": "рутина 31",
            b"\x34": "RequestDownload",
            b"\x36\xA0\x80\x00": "TransferData",
            b"\x37": "RequestTransferExit",
            b"\x3B\x90": "3B",
            b"\x11\x01": "сброс ЭБУ",
            b"\x82": "StopCommunication",
            b"\x83\x03": "AccessTimingParameter",
        }
        for req, needle in cases.items():
            guard = terminal_guard(req)
            self.assertIsNotNone(guard, req)
            assert guard is not None
            self.assertIn(needle.lower(), (guard.title + " " + guard.message).lower(), req)

    def test_wrong_key_warning_is_explicit(self):
        guard = terminal_guard(b"\x27\x02\x00\x00")
        assert guard is not None
        self.assertIn("счётчик", guard.message.lower())
        self.assertIn("блокировк", guard.message.lower())


def _fake_image(
    path: str = "/tmp/mt35e_tuned.bin",
    *,
    size: int = MT35E_PROG_SIZE,
    is_stock: bool = False,
    compressed: bool = False,
    checksum_valid: bool | None = True,
    sum16: int = 0xF401,
) -> ImageReport:
    stored = calc = 0x8A00 if checksum_valid is not False else None
    if checksum_valid is False:
        stored, calc = 0x1111, 0x2222
    return ImageReport(
        path=path,
        size=size,
        sha256="ab" * 32,
        md5="cd" * 16,
        crc32=0x12345678,
        sum16=sum16,
        is_prog_size=size == MT35E_PROG_SIZE,
        is_stock=is_stock,
        compressed=compressed,
        warnings=(),
        cal_checksum_stored=stored,
        cal_checksum_calc=calc,
        cal_marker=0xDC,
    )


def _flags_all_true() -> dict[str, bool]:
    return {key: True for key, _label, _req in PROGRAM_CHECKLIST_ITEMS}


class ProgramChecklistTests(unittest.TestCase):
    def test_required_user_items_present(self):
        texts = " | ".join(label for _key, label, _req in PROGRAM_CHECKLIST_ITEMS)
        for needle in (
            "Подключено зарядное устройство",
            "Напряжение в норме",
            "Питание ноутбука от сети",
            "Адаптер подключён к автомобилю и ПК",
        ):
            self.assertIn(needle, texts)
        keys = [key for key, _label, _req in PROGRAM_CHECKLIST_ITEMS]
        for key in ("charger", "voltage", "laptop_power", "adapter_connected"):
            self.assertIn(key, keys)

    def test_validate_fields_ok(self):
        errors, warnings = validate_program_fields(
            "W0L0TEST000000001", "T123456789", "2026-12-31", real=True
        )
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_validate_fields_errors(self):
        errors, _ = validate_program_fields("SHORT", "T123456789", "2026-12-31", real=True)
        self.assertTrue(any("17" in e for e in errors))
        errors, _ = validate_program_fields("W0L0TEST000000001", "SHORT", "2026-12-31", real=True)
        self.assertTrue(any("10" in e for e in errors))
        errors, _ = validate_program_fields("W0L0TEST000000001", "T123456789", "31.12.2026", real=True)
        self.assertTrue(any("Дата" in e for e in errors))
        errors, _ = validate_program_fields("W0L0ТЕСТ000000001", "T123456789", "2026-12-31", real=True)
        self.assertTrue(any("ASCII" in e for e in errors))
        # Empty date means "today", as in the CLI.
        errors, _ = validate_program_fields("W0L0TEST000000001", "T123456789", "", real=True)
        self.assertEqual(errors, [])

    def test_default_shopcode_forbidden_for_real_but_allowed_in_sim(self):
        errors, warnings = validate_program_fields(
            "W0L0TEST000000001", "T000000000", "2026-12-31", real=True
        )
        self.assertTrue(any("Shopcode" in e and "T000000000" in e for e in errors), errors)
        errors, warnings = validate_program_fields(
            "W0L0TEST000000001", "T000000000", "2026-12-31", real=False
        )
        self.assertEqual(errors, [])
        self.assertTrue(any("T000000000" in w for w in warnings))


class ProgramReadinessTests(unittest.TestCase):
    def _kwargs(self, **overrides):
        path = "/tmp/mt35e_tuned.bin"
        kw = dict(
            connected=True,
            image_path=path,
            image=_fake_image(path),
            image_error=None,
            preflight_ok=True,
            preflight_image_path=path,
            flags=_flags_all_true(),
            vin="W0L0TEST000000001",
            shopcode="T123456789",
            prog_date="2026-12-31",
            real=True,
        )
        kw.update(overrides)
        return kw

    def test_all_steps_ready_real(self):
        rd = evaluate_program_readiness(**self._kwargs())
        self.assertTrue(rd.ok, rd.blockers)
        self.assertEqual(rd.blockers, ())
        self.assertTrue(any("модифицированный" in w for w in rd.warnings))

    def test_missing_checklist_items_block(self):
        for key, needle in (
            ("charger", "Подключено зарядное устройство"),
            ("voltage", "Напряжение в норме"),
            ("laptop_power", "Питание ноутбука от сети"),
            ("adapter_connected", "Адаптер подключён к автомобилю и ПК"),
        ):
            flags = _flags_all_true()
            flags[key] = False
            rd = evaluate_program_readiness(**self._kwargs(flags=flags))
            self.assertFalse(rd.ok)
            self.assertTrue(any(needle in b for b in rd.blockers), rd.blockers)

    def test_risk_required_only_for_real(self):
        flags = _flags_all_true()
        flags["risk"] = False
        rd_real = evaluate_program_readiness(**self._kwargs(flags=flags, real=True))
        self.assertFalse(rd_real.ok)
        self.assertTrue(any("Понимаю" in b for b in rd_real.blockers))
        rd_sim = evaluate_program_readiness(**self._kwargs(flags=flags, real=False, shopcode="T000000000"))
        self.assertTrue(rd_sim.ok, rd_sim.blockers)

    def test_not_connected_and_no_preflight_block(self):
        rd = evaluate_program_readiness(**self._kwargs(connected=False))
        self.assertFalse(rd.ok)
        self.assertTrue(any("подключитесь" in b.lower() for b in rd.blockers))
        rd = evaluate_program_readiness(**self._kwargs(preflight_ok=False))
        self.assertTrue(any("Проверить готовность" in b for b in rd.blockers), rd.blockers)
        rd = evaluate_program_readiness(**self._kwargs(preflight_image_path="/tmp/other.bin"))
        self.assertTrue(any("образ изменён после проверки" in b for b in rd.blockers), rd.blockers)

    def test_image_problems_block(self):
        path = "/tmp/mt35e_tuned.bin"
        rd = evaluate_program_readiness(**self._kwargs(image=None, image_error="файл не выбран"))
        self.assertTrue(any("Шаг 1" in b for b in rd.blockers), rd.blockers)
        rd = evaluate_program_readiness(**self._kwargs(image=_fake_image("/tmp/other.bin")))
        self.assertTrue(any("образ изменён" in b for b in rd.blockers), rd.blockers)
        rd = evaluate_program_readiness(**self._kwargs(image=_fake_image(path, size=1024)))
        self.assertTrue(any("размер" in b for b in rd.blockers), rd.blockers)
        rd = evaluate_program_readiness(**self._kwargs(image=_fake_image(path, checksum_valid=False)))
        self.assertTrue(any("внутренняя КС" in b for b in rd.blockers), rd.blockers)
        rd = evaluate_program_readiness(**self._kwargs(image=_fake_image(path, compressed=True)))
        self.assertTrue(any("gzip" in b for b in rd.blockers), rd.blockers)

    def test_real_default_shopcode_blocks(self):
        rd = evaluate_program_readiness(**self._kwargs(shopcode="T000000000"))
        self.assertFalse(rd.ok)
        self.assertTrue(any("Shopcode" in b for b in rd.blockers), rd.blockers)

    def test_format_program_progress(self):
        line = format_program_progress(0, MT35E_PROG_SIZE, 0.0)
        self.assertIn("0.0%", line)
        self.assertIn(f"блок 0/{MT35E_PROG_BLOCKS}", line)
        self.assertIn("прошло 00:00", line)
        self.assertIn("ETA 00:00", line)
        line = format_program_progress(250, MT35E_PROG_SIZE, 1.0)
        self.assertIn(f"блок 1/{MT35E_PROG_BLOCKS}", line)
        self.assertIn("КиБ/с", line)
        self.assertIn("прошло 00:01", line)
        self.assertIn("ETA ", line)
        line = format_program_progress(MT35E_PROG_SIZE, MT35E_PROG_SIZE, 580.0)
        self.assertIn("100.0%", line)
        self.assertIn(f"блок {MT35E_PROG_BLOCKS}/{MT35E_PROG_BLOCKS}", line)
        self.assertIn("прошло 09:40", line)
        self.assertIn("ETA 00:00", line)
        self.assertLess(line.index("прошло"), line.index("ETA"))


class ChecksumFixFileTests(unittest.TestCase):
    def test_fix_bad_checksum_creates_valid_copy_and_keeps_original(self):
        _stock_report_or_raise(self)
        data = bytearray(STOCK.read_bytes())
        data[0x100] ^= 0xFF
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "tuned_bad.bin"
            bad.write_bytes(bytes(data))
            before = bad.read_bytes()
            out, report = fix_image_checksum_file(bad)
            self.assertEqual(out, Path(tmp) / "tuned_bad_fixed.bin")
            self.assertTrue(out.exists())
            self.assertTrue(report.is_prog_size)
            self.assertFalse(report.is_stock)
            self.assertTrue(report.internal_checksum_valid)
            self.assertEqual(report.cal_checksum_stored, report.cal_checksum_calc)
            self.assertNotEqual(report.sum16, MT35E_STOCK_SUM16)
            self.assertEqual(bad.read_bytes(), before)  # original untouched
            self.assertFalse(inspect_image_file(bad).internal_checksum_valid)

    def test_fix_gzip_bin1_writes_uncompressed_bin(self):
        _stock_report_or_raise(self)
        data = bytearray(STOCK.read_bytes())
        data[0x200] ^= 0x01
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "x0900001.bin1"
            src.write_bytes(gzip.compress(bytes(data)))
            out, report = fix_image_checksum_file(src)
            self.assertEqual(out.suffix, ".bin")
            self.assertEqual(out.name, "x0900001_fixed.bin")
            self.assertFalse(report.compressed)
            self.assertTrue(report.internal_checksum_valid)

    def test_fix_rejects_wrong_size_and_bad_marker(self):
        _stock_report_or_raise(self)
        with tempfile.TemporaryDirectory() as tmp:
            small = Path(tmp) / "small.bin"
            small.write_bytes(b"\xFF" * 1024)
            with self.assertRaises(FirmwareError):
                fix_image_checksum_file(small)
            bad_marker = bytearray(STOCK.read_bytes())
            bad_marker[0x70002] = 0xAA
            bad = Path(tmp) / "bad_marker.bin"
            bad.write_bytes(bytes(bad_marker))
            with self.assertRaises(FirmwareError):
                fix_image_checksum_file(bad)

    def test_default_fixed_path_avoids_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "image.bin"
            self.assertEqual(default_fixed_path(src), Path(tmp) / "image_fixed.bin")
            (Path(tmp) / "image_fixed.bin").write_bytes(b"x")
            self.assertEqual(default_fixed_path(src), Path(tmp) / "image_fixed_2.bin")
            (Path(tmp) / "image_fixed_2.bin").write_bytes(b"x")
            self.assertEqual(default_fixed_path(src), Path(tmp) / "image_fixed_3.bin")
            self.assertEqual(
                default_fixed_path(Path(tmp) / "image_fixed.bin"),
                Path(tmp) / "image_fixed_3.bin",
            )


class ShopcodeDetectionTests(unittest.TestCase):
    def test_parse_helpers_ignore_sanitized_default(self):
        self.assertEqual(parse_vit_shopcode("seed = 1E31\nshopcode = T123456789\n"), "T123456789")
        self.assertIsNone(parse_vit_shopcode("shopcode = T000000000\n"))
        self.assertEqual(parse_flash_plan_shopcode("--shopcode T123456789\n"), "T123456789")
        self.assertIsNone(parse_flash_plan_shopcode("--shopcode T000000000\n"))
        self.assertEqual(parse_shopcode_file("# comment\nshopcode = T123456789\n"), "T123456789")
        self.assertEqual(parse_shopcode_file("T123456789\n"), "T123456789")
        self.assertIsNone(parse_shopcode_file("T000000000\n"))

    def test_nothing_found_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            self.assertEqual(
                detect_local_shopcode(
                    home=t, env={}, cwd=t, extra_dirs=[], sps_debug_dirs=[]
                ),
                (None, None),
            )

    def test_env_and_file_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "shopcode.txt").write_text("shopcode=T111111111\n", encoding="utf-8")
            code, source = detect_local_shopcode(
                home=t, env={"MT35E_SHOPCODE": "T222222222"}, cwd=t,
                extra_dirs=[], sps_debug_dirs=[],
            )
            self.assertEqual(code, "T222222222")
            self.assertIn("MT35E_SHOPCODE", source or "")
            code, source = detect_local_shopcode(
                home=t, env={"MT35E_SHOPCODE": "T000000000"}, cwd=t,
                extra_dirs=[], sps_debug_dirs=[],
            )
            self.assertEqual(code, "T111111111")
            self.assertIn("shopcode.txt", source or "")

    def test_sps_vit2_and_flash_plan_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sps = t / "sps" / "spsDebug"
            sps.mkdir(parents=True)
            (sps / "VIT2_11_0.txt").write_text(
                "seed = 1E31\nshopcode = T333333333\n", encoding="utf-8"
            )
            (t / "Desktop").mkdir()
            (t / "Desktop" / "MT35E_FLASH_PLAN.txt").write_text(
                "--shopcode T444444444\n", encoding="utf-8"
            )
            code, source = detect_local_shopcode(home=t, env={}, cwd=t, extra_dirs=[])
            self.assertEqual(code, "T333333333")
            self.assertIn("VIT2_11_0.txt", source or "")
            # Without SPS debug files the FLASH_PLAN on the Desktop is used.
            (sps / "VIT2_11_0.txt").unlink()
            code, source = detect_local_shopcode(home=t, env={}, cwd=t, extra_dirs=[])
            self.assertEqual(code, "T444444444")
            self.assertIn("MT35E_FLASH_PLAN.txt", source or "")


if __name__ == "__main__":
    unittest.main()
