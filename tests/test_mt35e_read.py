"""Tests for MT35E OBD flash reading (SPS/GM KWP2000 bare 0x23)."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.cli import main
from mt35e_flasher.mt35e import (
    MT35E_PROG_BASE,
    MT35E_PROG_BLOCKS,
    MT35E_PROG_BLOCK_SIZE,
    MT35E_PROG_SIZE,
    FlashCancelled,
    FlashError,
    mt35e_image_checksum,
    mt35e_read_flash,
)
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SIM_PROG_SIZE, SimulatedMT35EEcu


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def build_read_image() -> bytes:
    data = bytearray((i * 29 + 0x11) & 0xFF for i in range(SIM_PROG_SIZE))
    data[:8] = b"READIMG1"
    data[-4:] = b"END!"
    return bytes(data)


class MT35EReadSimTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.image = build_read_image()
        self.ecu.prog_region[:] = self.image
        self.session = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.session.close()

    def test_read_flash_matches_simulator_region(self):
        steps: list[str] = []
        progress: list[tuple[int, int]] = []
        data = mt35e_read_flash(
            self.session.client,
            reset=False,
            step=steps.append,
            progress=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(data, self.image)
        self.assertEqual(len(data), MT35E_PROG_SIZE)
        self.assertEqual(progress[-1], (MT35E_PROG_SIZE, MT35E_PROG_SIZE))
        self.assertEqual(len(progress), MT35E_PROG_BLOCKS)
        self.assertEqual(progress[0][0], MT35E_PROG_BLOCK_SIZE)
        self.assertTrue(any("Сессия 10 85" in s for s in steps))
        self.assertTrue(any("27 02" in s and "4B F8" in s for s in steps))
        self.assertTrue(any("Чтение FLASH" in s and "1967" in s for s in steps))
        self.assertFalse(any("Сброс ЭБУ" in s for s in steps))
        # The first block request uses the bare SPS format: 23 <addr:3> <size:1>.
        first_read = next(r for r in self.ecu.requests_seen if len(r) == 5 and r[0] == 0x23)
        self.assertEqual(first_read, bytes([0x23, 0xA0, 0x80, 0x00, 0xFA]))
        # Last block is short (20 bytes for the stock 491520-byte region).
        last_reads = [r for r in self.ecu.requests_seen if len(r) == 5 and r[0] == 0x23]
        self.assertEqual(len(last_reads), MT35E_PROG_BLOCKS)
        self.assertEqual(last_reads[-1], bytes([0x23, 0xA7, 0xFF, 0xEC, 0x14]))
        self.assertEqual(self.session.client.long_format, False)  # restored

    def test_read_with_reset(self):
        steps: list[str] = []
        data = mt35e_read_flash(self.session.client, reset=True, step=steps.append)
        self.assertEqual(data, self.image)
        self.assertTrue(any("Сброс ЭБУ 11 01" in s for s in steps))
        self.assertFalse(self.ecu.comm_started)

    def test_read_cancel(self):
        calls = {"n": 0}

        def cancel() -> bool:
            calls["n"] += 1
            return calls["n"] > 5

        with self.assertRaises(FlashCancelled):
            mt35e_read_flash(self.session.client, reset=False, cancel=cancel)
        reads = [r for r in self.ecu.requests_seen if len(r) == 5 and r[0] == 0x23]
        self.assertEqual(len(reads), 5)

    def test_read_validation(self):
        with self.assertRaises(FlashError):
            mt35e_read_flash(self.session.client, block_size=251)
        with self.assertRaises(FlashError):
            mt35e_read_flash(self.session.client, block_size=0)
        with self.assertRaises(FlashError):
            mt35e_read_flash(self.session.client, base=0xFFFFF0, size=0x20)
        with self.assertRaises(FlashError):
            mt35e_read_flash(self.session.client, base=-1)
        with self.assertRaises(FlashError):
            mt35e_read_flash(self.session.client, size=0)


class MT35EReadSimExtraTests(unittest.TestCase):
    def test_small_custom_region_and_block_size(self):
        ecu = SimulatedMT35EEcu()
        region = bytes(range(100)) * 3  # 300 bytes
        ecu.prog_region[: len(region)] = region
        s = open_sim(ecu=ecu)
        try:
            data = mt35e_read_flash(
                s.client, base=MT35E_PROG_BASE, size=300, block_size=64, reset=False
            )
        finally:
            s.close()
        self.assertEqual(data, region)

    def test_sim_bare_23_requires_unlocked_session(self):
        # In the simulator the bare 23 form only works in 10 85 + security unlocked;
        # mt35e_read_flash performs that prologue itself.
        ecu = SimulatedMT35EEcu()
        s = open_sim(ecu=ecu)
        try:
            with self.assertRaises(Exception):
                s.client.request(bytes([0x23, 0xA0, 0x80, 0x00, 0x10]))
        finally:
            s.close()


class MT35EReadCliSimTests(unittest.TestCase):
    def test_cli_read_mt35e_sim_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "dump.bin"
            rc, stdout, stderr = run_cli("read-mt35e", "--sim", "-o", str(out))
            self.assertEqual(rc, 0, stderr)
            self.assertEqual(out.stat().st_size, MT35E_PROG_SIZE)
            self.assertEqual(out.read_bytes(), b"\xFF" * MT35E_PROG_SIZE)
            self.assertIn("[OK] Чтение FLASH: 491520 байт, 1967 блоков — выполнено", stdout)
            self.assertIn("sum16   : 8000", stdout)
            self.assertIn("SHA-256", stdout)

            # compare against the same all-FF image -> OK
            rc, stdout, stderr = run_cli(
                "read-mt35e", "--sim", "-o", str(out), "--overwrite", "--compare", str(out)
            )
            self.assertEqual(rc, 0, stderr)
            self.assertIn("совпадает побайтно. OK", stdout)

            # existing file without --overwrite refused
            rc, _out, stderr = run_cli("read-mt35e", "--sim", "-o", str(out))
            self.assertEqual(rc, 2)
            self.assertIn("уже существует", stderr)

    def test_cli_read_mt35e_compare_mismatch(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "dump.bin"
            ref = Path(d) / "ref.bin"
            ref.write_bytes(b"\x00" * MT35E_PROG_SIZE)
            rc, stdout, _stderr = run_cli(
                "read-mt35e", "--sim", "-o", str(out), "--compare", str(ref)
            )
            self.assertEqual(rc, 1)
            self.assertIn("РАЗЛИЧИЯ", stdout)

    def test_cli_read_mt35e_bad_block_size(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "dump.bin"
            rc, _out, stderr = run_cli(
                "read-mt35e", "--sim", "-o", str(out), "--block-size", "251"
            )
            self.assertEqual(rc, 2)
            self.assertIn("--block-size", stderr)


if __name__ == "__main__":
    unittest.main()
