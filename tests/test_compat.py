"""Tests for the Software-ID compatibility check (image catalog ↔ 1A 80)."""

from __future__ import annotations

import unittest
from pathlib import Path

from mt35e_flasher.compat import (
    check_software_compat,
    parse_image_identity,
)
from mt35e_flasher.gui_logic import MT35E_STOCK_PATH, build_preflight_report, inspect_image_file
from mt35e_flasher.mt35e import MT35E_PROG_SIZE

ROOT = Path(__file__).resolve().parents[1]
STOCK = ROOT / MT35E_STOCK_PATH

# Sanitized 1A 80 records (test VIN + test shopcode) with the real tail layout.
# Post-SPS layout: tokens 12249823 JY / FHWC / D06001 / Z16XEP match the
# x0900001 stock image catalog.
# Pre-SPS layout: older software/calibration (EZFHWD / D060015).
def _raw80(shopcode: bytes, tail: bytes, date_bcd: bytes = b"\x26\x12\x31") -> bytes:
    return b"W0L0TEST000000001" + shopcode + b" " + date_bcd + b"DEL  " + tail


RAW_80_POST_SPS = _raw80(
    b"T000000000",
    b"011D22995012249823 JY" + b"FHWC\x00\x06" + b"D06001Z16XEP\x1d\x02" + b"POP3309 ",
)
RAW_80_PRE_SPS = _raw80(
    b"T000000000",
    b"011D22995055562925 " + b"EZFHWD\x00\x07" + b"D060015Z16XEP\x1d\x02" + b"POP3309 ",
    date_bcd=b"\x26\x09\x21",
)


@unittest.skipUnless(STOCK.exists(), "стоковый дамп отсутствует в incoming/dumps")
class SoftwareCompatTests(unittest.TestCase):
    def setUp(self):
        self.stock = STOCK.read_bytes()

    def test_parse_stock_image_identity(self):
        identity = parse_image_identity(self.stock)
        self.assertEqual(
            identity.tokens and [(t.kind, t.value) for t in identity.tokens],
            [
                ("engine", "Z16XEP"),
                ("software", "D06001"),
                ("part", "12249823 JY"),
                ("calibration", "FHWC"),
            ],
        )
        self.assertEqual(identity.token("engine"), "Z16XEP")
        self.assertEqual(identity.token("software"), "D06001")
        self.assertEqual(identity.token("part"), "12249823 JY")
        self.assertEqual(identity.token("calibration"), "FHWC")

    def test_post_sps_ecu_matches_stock_image(self):
        compat = check_software_compat(self.stock, RAW_80_POST_SPS)
        self.assertTrue(compat.ok)
        self.assertFalse(compat.unknown)
        self.assertEqual(compat.missing, ())
        self.assertEqual(len(compat.matched), 4)
        line = compat.lines()[0]
        self.assertIn("✓ Совместимость ПО", line)
        self.assertIn("12249823 JY", line)
        self.assertIn("FHWC", line)
        self.assertIn("D06001", line)
        self.assertIn("Z16XEP", line)
        self.assertIn("совпадают", compat.summary)

    def test_pre_sps_ecu_is_rejected(self):
        compat = check_software_compat(self.stock, RAW_80_PRE_SPS)
        self.assertFalse(compat.ok)
        self.assertFalse(compat.unknown)
        self.assertEqual([t.value for t in compat.missing], ["12249823 JY", "FHWC"])
        self.assertEqual([t.value for t in compat.matched], ["Z16XEP", "D06001"])
        text = "\n".join(compat.lines())
        self.assertIn("✗ Совместимость ПО", text)
        self.assertIn("12249823 JY", text)
        self.assertIn("FHWC", text)
        self.assertIn("не совпадают", compat.summary)

    def test_empty_ident_80_is_rejected(self):
        compat = check_software_compat(self.stock, b"")
        self.assertFalse(compat.ok)
        self.assertEqual(len(compat.missing), 4)

    def test_image_without_catalog_is_unknown(self):
        compat = check_software_compat(bytes(MT35E_PROG_SIZE), RAW_80_POST_SPS)
        self.assertFalse(compat.ok)
        self.assertTrue(compat.unknown)
        self.assertIn("проверить нельзя", compat.lines()[0])
        self.assertIn("не проверить", compat.summary)

    def test_preflight_report_includes_compat_and_blocks_on_mismatch(self):
        image = inspect_image_file(STOCK)
        good = build_preflight_report(
            image=image,
            voltage_mv=13_900,
            ecu_is_mt35e=True,
            vin="W0L0TEST000000001",
            shopcode="T123456789",
            prog_date="2026-12-31",
            software_compat=check_software_compat(self.stock, RAW_80_POST_SPS),
        )
        self.assertTrue(good.ok, good.lines)
        self.assertTrue(any("✓ Совместимость ПО" in ln for ln in good.lines))

        bad = build_preflight_report(
            image=image,
            voltage_mv=13_900,
            ecu_is_mt35e=True,
            vin="W0L0TEST000000001",
            shopcode="T123456789",
            prog_date="2026-09-21",
            software_compat=check_software_compat(self.stock, RAW_80_PRE_SPS),
        )
        self.assertFalse(bad.ok)
        self.assertTrue(any("✗ Совместимость ПО" in ln for ln in bad.lines))
        self.assertTrue(any("не всё готово" in ln for ln in bad.lines))


if __name__ == "__main__":
    unittest.main()
