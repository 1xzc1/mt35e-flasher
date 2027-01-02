import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.cli import main
from mt35e_flasher.mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_CAL_CHECKSUM_MARKER_OFFSET,
    MT35E_CAL_CHECKSUM_OFFSET,
    MT35E_PROG_SIZE,
    FlashError,
    mt35e_calibration_checksum,
    mt35e_calibration_marker,
    mt35e_fix_calibration_checksum,
    mt35e_image_checksum,
    mt35e_program_flash,
    mt35e_stored_calibration_checksum,
    mt35e_verify_calibration_checksum,
    mt35e_word_sum16,
)
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu

ROOT = Path(__file__).resolve().parent.parent
STOCK = ROOT / "incoming" / "dumps" / "MT35E_2.1_obd_read_2026-12-31.bin"


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def make_valid_image() -> bytes:
    data = bytearray((i * 29 + 3) & 0xFF for i in range(MT35E_PROG_SIZE))
    data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = MT35E_CAL_CHECKSUM_MARKER
    return mt35e_fix_calibration_checksum(bytes(data))


class ChecksumAlgorithmTests(unittest.TestCase):
    def test_word_sum16_is_little_endian(self):
        self.assertEqual(mt35e_word_sum16(b"\x01\x02\x03\x04"), 0x0604)
        self.assertEqual(mt35e_word_sum16(b"\xff\xff\x01\x00"), 0x0000)
        with self.assertRaises(FlashError):
            mt35e_word_sum16(b"\x01\x02\x03")

    def test_synthetic_image_fix_and_verify(self):
        data = bytearray((i * 29 + 3) & 0xFF for i in range(MT35E_PROG_SIZE))
        data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = MT35E_CAL_CHECKSUM_MARKER
        # The initial stored checksum is whatever random pattern fell there.
        self.assertFalse(mt35e_verify_calibration_checksum(bytes(data)))
        fixed = mt35e_fix_calibration_checksum(bytes(data))
        self.assertTrue(mt35e_verify_calibration_checksum(fixed))
        old_stored = mt35e_stored_calibration_checksum(bytes(data))
        new_stored = mt35e_stored_calibration_checksum(fixed)
        # checksum == sum16_le(all other words); since the field itself is
        # included in word_sum16, subtract the OLD stored value.
        expected = (mt35e_word_sum16(bytes(data)) - old_stored) & 0xFFFF
        self.assertEqual(new_stored, expected)
        self.assertEqual(mt35e_calibration_checksum(bytes(data)), expected)
        # Only the 2-byte checksum field changes.
        diff = [i for i, (a, b) in enumerate(zip(data, fixed)) if a != b]
        self.assertTrue(all(i in (0x70000, 0x70001) for i in diff))

    def test_edit_anywhere_requires_fix(self):
        base = make_valid_image()
        old_cs = mt35e_stored_calibration_checksum(base)
        cases = [
            (0x00010, 0x5A),  # code region, low byte
            (0x00011, 0x5A),  # code region, high byte
            (0x70010, 0x01),  # calibration block, low byte
            (0x77FFF, 0x80),  # last byte, high byte
            (0x70003, 0x01),  # ID string byte (excluded checksum field)
        ]
        for offset, xor in cases:
            with self.subTest(offset=hex(offset)):
                data = bytearray(base)
                old_word = data[offset & ~1] | (data[(offset & ~1) + 1] << 8)
                data[offset] ^= xor
                new_word = data[offset & ~1] | (data[(offset & ~1) + 1] << 8)
                delta = (new_word - old_word) & 0xFFFF
                self.assertFalse(mt35e_verify_calibration_checksum(bytes(data)))
                self.assertEqual(
                    mt35e_calibration_checksum(bytes(data)),
                    (old_cs + delta) & 0xFFFF,
                )
                fixed = mt35e_fix_calibration_checksum(bytes(data))
                self.assertTrue(mt35e_verify_calibration_checksum(fixed))
                self.assertEqual(
                    mt35e_stored_calibration_checksum(fixed),
                    (old_cs + delta) & 0xFFFF,
                )
                self.assertEqual(bytes(fixed[:0x70000]), bytes(data[:0x70000]))
                self.assertEqual(bytes(fixed[0x70002:]), bytes(data[0x70002:]))

    def test_edit_of_checksum_field_is_repaired(self):
        base = make_valid_image()
        data = bytearray(base)
        data[0x70000] ^= 0xFF
        data[0x70001] ^= 0x01
        self.assertFalse(mt35e_verify_calibration_checksum(bytes(data)))
        fixed = mt35e_fix_calibration_checksum(bytes(data))
        self.assertEqual(fixed, base)

    def test_bad_marker_rejected(self):
        base = bytearray(make_valid_image())
        base[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = 0xAA
        with self.assertRaises(FlashError) as cm:
            mt35e_fix_calibration_checksum(bytes(base))
        self.assertIn("маркер", str(cm.exception))
        self.assertFalse(mt35e_verify_calibration_checksum(bytes(base)))
        self.assertEqual(mt35e_calibration_marker(bytes(base)), 0xAA)

    def test_wrong_size_rejected(self):
        with self.assertRaises(FlashError):
            mt35e_calibration_checksum(b"\x00" * 1024)
        with self.assertRaises(FlashError):
            mt35e_stored_calibration_checksum(b"\x00" * 1024)


@unittest.skipUnless(STOCK.exists(), "стоковый OBD-дамп отсутствует в incoming/dumps")
class RealStockChecksumTests(unittest.TestCase):
    def test_stock_dump_known_checksums(self):
        data = STOCK.read_bytes()
        self.assertEqual(len(data), MT35E_PROG_SIZE)
        self.assertEqual(mt35e_calibration_marker(data), 0xDC)
        self.assertEqual(mt35e_stored_calibration_checksum(data), 0x8AC6)
        self.assertEqual(mt35e_calibration_checksum(data), 0x8AC6)
        self.assertEqual(mt35e_word_sum16(data), 0x158C)
        self.assertEqual(mt35e_image_checksum(data), 0x133E)
        self.assertTrue(mt35e_verify_calibration_checksum(data))

    def test_real_dump_edit_and_fix_preserves_other_bytes(self):
        data = bytearray(STOCK.read_bytes())
        data[0x12345] ^= 0xFF
        data[0x71234] ^= 0x0F
        broken = bytes(data)
        self.assertFalse(mt35e_verify_calibration_checksum(broken))
        fixed = mt35e_fix_calibration_checksum(broken)
        self.assertTrue(mt35e_verify_calibration_checksum(fixed))
        self.assertEqual(fixed[0x70002:], broken[0x70002:])
        self.assertEqual(fixed[:0x70000], broken[:0x70000])


class ChecksumCliTests(unittest.TestCase):
    def test_cli_checksum_valid_and_fix(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d) / "good.bin"
            good.write_bytes(make_valid_image())
            rc, out, err = run_cli("checksum", str(good))
            self.assertEqual(rc, 0, err)
            self.assertIn("Статус   : OK", out)
            self.assertIn("31 02", out)

            mod_data = bytearray(good.read_bytes())
            mod_data[0x100] ^= 0x42
            mod = Path(d) / "mod.bin"
            mod.write_bytes(mod_data)
            rc, out, _err = run_cli("checksum", str(mod))
            self.assertEqual(rc, 1)
            self.assertIn("НЕ СОВПАДАЕТ", out)

            fixed = Path(d) / "fixed.bin"
            rc, out, err = run_cli("checksum", str(mod), "--fix", "-o", str(fixed))
            self.assertEqual(rc, 0, err)
            self.assertIn("[OK] Внутренняя КС пересчитана", out)
            self.assertTrue(mt35e_verify_calibration_checksum(fixed.read_bytes()))
            # Other bytes of the image are untouched.
            fixed_data = fixed.read_bytes()
            self.assertEqual(fixed_data[:0x70000], bytes(mod_data[:0x70000]))
            self.assertEqual(fixed_data[0x70002:], bytes(mod_data[0x70002:]))
            rc, out, err = run_cli("checksum", str(fixed))
            self.assertEqual(rc, 0, err)
            self.assertIn("Статус   : OK", out)

            # --fix without -o is refused.
            rc, _out, err = run_cli("checksum", str(mod), "--fix")
            self.assertEqual(rc, 2)
            self.assertIn("--output", err)

    def test_cli_bad_marker_and_wrong_size(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "badmarker.bin"
            data = bytearray(make_valid_image())
            data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = 0x00
            bad.write_bytes(data)
            rc, out, _err = run_cli("checksum", str(bad))
            self.assertEqual(rc, 1)
            self.assertIn("WARNING", out)
            self.assertIn("НЕВЕРНЫЙ ФОРМАТ", out)
            out_file = Path(d) / "out.bin"
            rc, _out, err = run_cli("checksum", str(bad), "--fix", "-o", str(out_file))
            self.assertEqual(rc, 2)
            self.assertIn("маркер", err)
            self.assertFalse(out_file.exists())

            small = Path(d) / "small.bin"
            small.write_bytes(b"\xff" * 1024)
            rc, _out, err = run_cli("checksum", str(small))
            self.assertEqual(rc, 2)
            self.assertIn("491520", err)

    def test_program_rejects_bad_internal_checksum_before_ecu_talk(self):
        data = bytearray(make_valid_image())
        data[0x100] ^= 0x01  # breaks internal checksum, not marker
        ecu = SimulatedMT35EEcu()
        session = open_sim(ecu=ecu)
        try:
            before = list(ecu.requests_seen)
            with self.assertRaises(FlashError) as cm:
                mt35e_program_flash(
                    session.client,
                    bytes(data),
                    vin="W0L0TEST000000001",
                    prog_date="2026-12-31",
                    reset_delay_s=0.0,
                    reauth_delay_s=0.0,
                )
            self.assertIn("внутренняя контрольная сумма", str(cm.exception))
            self.assertEqual(list(ecu.requests_seen), before)
        finally:
            session.close()

    def test_program_rejects_bad_marker_before_ecu_talk(self):
        data = bytearray(make_valid_image())
        data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = 0xAA
        ecu = SimulatedMT35EEcu()
        session = open_sim(ecu=ecu)
        try:
            before = list(ecu.requests_seen)
            with self.assertRaises(FlashError) as cm:
                mt35e_program_flash(
                    session.client,
                    bytes(data),
                    vin="W0L0TEST000000001",
                    prog_date="2026-12-31",
                    reset_delay_s=0.0,
                    reauth_delay_s=0.0,
                )
            self.assertIn("маркер", str(cm.exception))
            self.assertEqual(list(ecu.requests_seen), before)
        finally:
            session.close()

    def test_program_sim_accepts_fixed_image(self):
        with tempfile.TemporaryDirectory() as d:
            mod_data = bytearray(make_valid_image())
            mod_data[0x100] ^= 0x01
            mod = Path(d) / "mod.bin"
            mod.write_bytes(mod_data)
            fixed = Path(d) / "fixed.bin"
            rc, out, err = run_cli("checksum", str(mod), "--fix", "-o", str(fixed))
            self.assertEqual(rc, 0, err)
            rc, out, err = run_cli(
                "program", "--sim", str(fixed),
                "--vin", "W0L0TEST000000001",
                "--shopcode", "T000000000",
                "--prog-date", "2026-12-31",
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("Программирование MT35E завершено", out)
            self.assertNotIn("внутренняя контрольная сумма не совпадает", out + err)


if __name__ == "__main__":
    unittest.main()
