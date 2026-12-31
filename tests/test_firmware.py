import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.firmware import (
    FirmwareError,
    FirmwareImage,
    firmware_warnings,
    format_size,
    load_firmware,
    load_intel_hex,
    parse_int,
    parse_size,
)


def make_ihex(data: bytes, addr: int = 0) -> str:
    lines: list[str] = []
    if addr >= 0x10000:
        upper = (addr >> 16) & 0xFFFF
        rec = bytes([2, 0, 0, 4, upper >> 8, upper & 0xFF])
        lines.append(":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper())
        addr &= 0xFFFF
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        rec = bytes([len(chunk), (addr + off) >> 8 & 0xFF, (addr + off) & 0xFF, 0]) + chunk
        lines.append(":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper())
    eof = bytes([0, 0, 0, 1])
    lines.append(":" + (eof + bytes([(-sum(eof)) & 0xFF])).hex().upper())
    return "\n".join(lines) + "\n"


class FirmwareTests(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(parse_size("512K"), 512 * 1024)
        self.assertEqual(parse_size("512KB"), 512 * 1024)
        self.assertEqual(parse_size("1M"), 1024 * 1024)
        self.assertEqual(parse_size("0x80000"), 0x80000)
        self.assertEqual(parse_size("1024"), 1024)
        self.assertEqual(parse_size("1_000"), 1000)
        self.assertEqual(parse_int("0x44"), 0x44)
        with self.assertRaises(ValueError):
            parse_size("abc")
        with self.assertRaises(ValueError):
            parse_size("-1K")
        self.assertIn("КиБ", format_size(512 * 1024))
        self.assertIn("МиБ", format_size(1024 * 1024))
        self.assertIn("байт", format_size(123))

    def test_image_hash_compare_save_and_backup(self):
        a = FirmwareImage(bytes(range(256)) * 4, "a.bin")
        b = FirmwareImage(bytes(range(256)) * 4, "b.bin")
        self.assertEqual(a.compare(b), [])
        self.assertEqual(len(a.sha256), 64)
        changed = bytearray(a.data)
        changed[10] = 0xEE
        changed[11] = 0xEF
        changed[200] = 0x00
        c = FirmwareImage(bytes(changed))
        diffs = c.compare(a)
        self.assertEqual([(s, e) for s, e, _x, _y in diffs], [(10, 12), (200, 201)])
        self.assertEqual(diffs[0][2], 0xEE)
        self.assertEqual(diffs[0][3], 10)

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "out.bin"
            a.save(p)
            self.assertEqual(p.read_bytes(), a.data)
            b2 = FirmwareImage(b"new data")
            b2.save(p, backup_existing=True)
            self.assertEqual(p.read_bytes(), b"new data")
            backups = list(Path(d).glob("out.bin.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), a.data)
            p2 = Path(d) / "sub" / "atomic.bin"
            b2.write_atomic(p2)
            self.assertEqual(p2.read_bytes(), b"new data")
            self.assertFalse((p2.parent / "atomic.bin.part").exists())

    def test_warnings(self):
        self.assertEqual(firmware_warnings(FirmwareImage(bytes(range(256)) * 2048)), [])
        w = firmware_warnings(FirmwareImage(b"\xff" * 1024))
        self.assertTrue(any("512" in x for x in w))
        self.assertTrue(any("0xFF" in x for x in w))
        w2 = firmware_warnings(FirmwareImage(b"\x00" * (2 * 1024 * 1024)))
        self.assertTrue(any("1 МиБ" in x for x in w2))

    def test_intel_hex_roundtrip(self):
        data = bytes(range(64)) * 3
        text = make_ihex(data)
        parsed = load_intel_hex(text)
        self.assertEqual(parsed, data)
        # Upper-address record, non-zero base gets shifted to 0.
        text2 = make_ihex(data, addr=0x10000)
        self.assertEqual(load_intel_hex(text2), data)
        # Corrupted checksum is rejected.
        with self.assertRaises(FirmwareError):
            load_intel_hex(text.replace(":10000000", ":10000001", 1))
        with self.assertRaises(FirmwareError):
            load_intel_hex("not a hex file")

    def test_load_firmware_bin_and_hex_detection(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "fw.bin"
            p.write_bytes(b"\x01\x02\x03")
            img = load_firmware(p)
            self.assertEqual(img.data, b"\x01\x02\x03")
            self.assertEqual(img.name, "fw.bin")
            h = Path(d) / "fw.hex"
            h.write_text(make_ihex(b"\xAA\x55\xAA\x55"))
            self.assertEqual(load_firmware(h).data, b"\xAA\x55\xAA\x55")
            bad = Path(d) / "bad.hex"
            bad.write_text(":::")
            with self.assertRaises(FirmwareError):
                load_firmware(bad)
            with self.assertRaises(FirmwareError):
                load_firmware(Path(d) / "missing.bin")


if __name__ == "__main__":
    unittest.main()
