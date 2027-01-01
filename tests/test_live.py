"""Tests for read-only MT35E live data (KWP 21 01)."""

from __future__ import annotations

import contextlib
import csv
import io
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.cli import main
from mt35e_flasher.live import (
    LIVE_CHANNELS,
    LIVE_CSV_HEADER,
    LIVE_FRAME_LEN,
    FanDetector,
    changed_offsets,
    decode_live_frame,
    fan_stage_from_byte,
    fan_stage_from_raw,
    format_changed_bytes,
    format_frame_hex,
    read_live_frame,
    write_live_csv,
)
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SimulatedMT35EEcu, build_sim_live_frame

# Real answer to 21 01 captured 31.12.2026 from Meriva A Z16XEP MT35E 2.1
# (incoming/session_logs/car_probe.log), 106 bytes after the "61 01" header.
# Ignition ON, engine OFF; later analysis decoded ECT=22 C, IAT=16 C, MAP=101 kPa.
REAL_LIVE_FRAME_HEX = (
    "01 01 70 22 00 00 00 C0 3D 00 43 00 00 A2 EF 00 A1 0F 00 00 01 01 00 01 83 91 80 00 "
    "01 20 06 7A 00 00 5C 60 00 80 5E 3E 95 38 2A 00 00 00 F7 65 31 18 7A 00 37 C9 33 2E "
    "0E 00 30 00 00 19 7B 00 2B 00 8E 2A 1A FF 00 00 00 00 00 00 00 00 00 00 00 00 80 00 "
    "FF FF 00 00 00 00 00 90 00 4D 49 12 00 08 2E DE 00 90 D9 BF 4B 00"
)
REAL_LIVE_FRAME = bytes.fromhex(REAL_LIVE_FRAME_HEX)


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class LiveDecodeTests(unittest.TestCase):
    def test_real_capture_values(self):
        frame = decode_live_frame(REAL_LIVE_FRAME)
        self.assertTrue(frame.complete)
        self.assertEqual(frame.length, LIVE_FRAME_LEN)
        self.assertEqual(frame.ect_c(), 22.0)  # 0x3E - 40
        self.assertEqual(frame.value("iat"), 16.0)  # 0x38 - 40
        self.assertEqual(frame.value("map"), 101.0)  # 0x65
        self.assertEqual(frame.value("rpm"), 0.0)
        self.assertEqual(frame.value("speed"), 0.0)
        self.assertEqual(frame.value("timing"), 7.0)  # 142 / 2 - 64
        self.assertEqual(frame.value("maf"), 0.0)
        self.assertAlmostEqual(frame.value("tps") or 0.0, 46 * 100.0 / 255.0, places=4)
        self.assertEqual(frame.value("stft"), 0.0)  # (0x80 - 128) -> 0 %
        self.assertEqual(frame.formatted("ect"), "22")
        self.assertEqual(frame.formatted("maf"), "0.00")
        self.assertEqual(len(LIVE_CHANNELS), 9)

    def test_synthetic_frame_values(self):
        raw = build_sim_live_frame(
            ect_c=105.0,
            iat_c=32.0,
            map_kpa=64.0,
            rpm=2500.0,
            speed_kmh=72.0,
            timing_deg=15.5,
            maf_gps=12.34,
            tps_pct=40.0,
            stft_pct=-6.25,
        )
        frame = decode_live_frame(raw)
        self.assertEqual(frame.ect_c(), 105.0)
        self.assertEqual(frame.value("iat"), 32.0)
        self.assertEqual(frame.value("map"), 64.0)
        self.assertEqual(frame.value("rpm"), 2500.0)
        self.assertEqual(frame.value("speed"), 72.0)
        self.assertEqual(frame.value("timing"), 15.5)
        self.assertEqual(frame.value("maf"), 12.34)
        self.assertAlmostEqual(frame.value("tps") or 0.0, 40.0, delta=0.2)
        self.assertAlmostEqual(frame.value("stft") or 0.0, -6.25, places=2)

    def test_truncated_frame_gracefully_decodes_available_fields(self):
        frame = decode_live_frame(REAL_LIVE_FRAME[:40])
        self.assertFalse(frame.complete)
        self.assertEqual(frame.ect_c(), 22.0)  # byte 39 present
        self.assertIsNone(frame.value("iat"))  # byte 41 absent
        self.assertEqual(frame.formatted("iat"), "—")
        csv_row = frame.csv_row(wall_time=0, elapsed_s=0.0)
        self.assertEqual(len(csv_row), len(LIVE_CSV_HEADER))
        self.assertEqual(csv_row[2], "22")
        self.assertEqual(csv_row[3], "")

    def test_empty_frame(self):
        frame = decode_live_frame(b"")
        self.assertEqual(frame.length, 0)
        self.assertEqual(frame.values, {})
        self.assertEqual(frame.formatted("ect"), "—")

    def test_write_live_csv_buffered_log_and_append(self):
        frame1 = decode_live_frame(REAL_LIVE_FRAME)
        changed = bytearray(REAL_LIVE_FRAME)
        changed[39] = 0x3F  # ECT 22 -> 23 °C
        frame2 = decode_live_frame(bytes(changed))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub" / "live_log.csv"
            n = write_live_csv(path, [(1700000000.25, 0.0, frame1), (1700000001.25, 1.0, frame2)])
            self.assertEqual(n, 2)
            with path.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(tuple(rows[0]), LIVE_CSV_HEADER)
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[1][2], "22")
            self.assertEqual(rows[2][2], "23")
            self.assertEqual(rows[2][3], "16")
            self.assertEqual(rows[2][-1], bytes(changed).hex())
            # append=True adds rows without duplicating the header
            n2 = write_live_csv(path, [(1700000002.25, 2.0, frame2)], append=True)
            self.assertEqual(n2, 1)
            with path.open(encoding="utf-8", newline="") as fh:
                rows2 = list(csv.reader(fh))
            self.assertEqual(len(rows2), 4)
            self.assertEqual(tuple(rows2[0]), LIVE_CSV_HEADER)
            self.assertEqual(rows2[3][2], "23")

    def test_change_helpers(self):
        changed = bytearray(REAL_LIVE_FRAME)
        changed[39] = 0x3F  # ECT 22 -> 23 °C
        changed[41] = 0x39  # IAT 16 -> 17 °C
        self.assertEqual(changed_offsets(REAL_LIVE_FRAME, bytes(changed)), [39, 41])
        text = format_changed_bytes(REAL_LIVE_FRAME, bytes(changed))
        # Positions are printed in hex (0x27 = 39, 0x29 = 41) to match the hex dump.
        self.assertIn("27: 3E→3F", text)
        self.assertIn("29: 38→39", text)
        self.assertIn("изменилось байт: 2", text)
        self.assertEqual(changed_offsets(None, REAL_LIVE_FRAME), [])
        self.assertIn("изменений нет", format_changed_bytes(REAL_LIVE_FRAME, REAL_LIVE_FRAME))
        dump = format_frame_hex(REAL_LIVE_FRAME)
        self.assertIn("00: 01 01 70 22", dump)
        self.assertIn("60: ", dump)


def _fan_frame(status: int, ect_c: int) -> bytes:
    data = bytearray(LIVE_FRAME_LEN)
    data[19] = status
    data[39] = (ect_c + 40) & 0xFF
    return bytes(data)


class FanDetectorTests(unittest.TestCase):
    def test_stage_bits(self):
        self.assertEqual(fan_stage_from_byte(0x00), 0)
        self.assertEqual(fan_stage_from_byte(0x10), 1)
        self.assertEqual(fan_stage_from_byte(0x11), 1)
        self.assertEqual(fan_stage_from_byte(0x01), 0)
        self.assertEqual(fan_stage_from_byte(0x20), 2)
        self.assertEqual(fan_stage_from_byte(0x40), 3)
        self.assertEqual(fan_stage_from_byte(0x80), 4)
        self.assertEqual(fan_stage_from_byte(0x30), 2)
        self.assertEqual(fan_stage_from_raw(b"\x00" * 19), 0)
        self.assertEqual(fan_stage_from_raw(_fan_frame(0x10, 108)), 1)

    def test_detects_on_off_and_remembers_temperatures(self):
        det = FanDetector()
        self.assertIsNone(det.update(_fan_frame(0x00, 100), 0.0))
        ev = det.update(_fan_frame(0x11, 108), 1.0)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.kind, "on")
        self.assertEqual(ev.stage, 1)
        self.assertEqual(ev.ect_c, 108.0)
        self.assertEqual(ev.elapsed_s, 1.0)
        self.assertIn("ВКЛ (ступень 1) при ECT 108 °C", ev.describe())
        # No event while the status does not change.
        self.assertIsNone(det.update(_fan_frame(0x11, 109), 2.0))
        self.assertEqual(len(det.events), 1)
        ev = det.update(_fan_frame(0x00, 105), 10.0)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.kind, "off")
        self.assertEqual(ev.previous_stage, 1)
        self.assertEqual(ev.ect_c, 105.0)
        self.assertIn("ВЫКЛ при ECT 105 °C", ev.describe())
        self.assertEqual(det.stage, 0)
        self.assertEqual(det.last_on_ect_c, 108.0)
        self.assertEqual(det.last_off_ect_c, 105.0)
        status = det.status_text()
        self.assertIn("ВЫКЛ", status)
        self.assertIn("вкл при 108 °C", status)
        self.assertIn("выкл при 105 °C", status)

    def test_stage_up_and_down(self):
        det = FanDetector()
        det.update(_fan_frame(0x10, 108), 0.0)
        ev = det.update(_fan_frame(0x20, 112), 1.0)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.kind, "up")
        self.assertEqual(ev.previous_stage, 1)
        self.assertEqual(ev.stage, 2)
        self.assertIn("ступень 1 → 2", ev.describe())
        self.assertIn("ступень 2", det.status_text())
        ev = det.update(_fan_frame(0x10, 109), 2.0)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.kind, "down")
        self.assertEqual(ev.stage, 1)
        self.assertIn("снижение", ev.describe())

    def test_status_before_any_transition(self):
        det = FanDetector()
        self.assertEqual(
            det.status_text(), "Вентилятор: ВЫКЛ · переходы ещё не зафиксированы"
        )


class LiveSimTests(unittest.TestCase):
    def test_sim_read_live_frame_and_changes(self):
        ecu = SimulatedMT35EEcu()
        session = open_sim(ecu=ecu)
        try:
            frame = read_live_frame(session.client)
            self.assertEqual(frame.length, LIVE_FRAME_LEN)
            self.assertEqual(frame.ect_c(), 90.0)
            self.assertEqual(frame.value("iat"), 25.0)
            self.assertEqual(frame.value("rpm"), 750.0)
            self.assertEqual(frame.value("maf"), 2.50)
            self.assertEqual(ecu.live_reads, 1)

            ecu.live_values["ect_c"] = 105.0
            ecu.live_values["rpm"] = 1900.0
            frame2 = read_live_frame(session.client)
            self.assertEqual(frame2.ect_c(), 105.0)
            self.assertEqual(frame2.value("rpm"), 1900.0)
            self.assertEqual(changed_offsets(frame.raw, frame2.raw), [32, 33, 39])
            self.assertEqual(ecu.live_reads, 2)
        finally:
            session.close()

    def test_live_polling_is_read_only_on_kline(self):
        ecu = SimulatedMT35EEcu()
        session = open_sim(ecu=ecu)
        try:
            before = len(ecu.requests_seen)
            for _ in range(3):
                read_live_frame(session.client)
            sent_during_live = ecu.requests_seen[before:]
            self.assertEqual(sent_during_live, [bytes([0x21, 0x01])] * 3)
            self.assertTrue(all(not (r and r[0] in (0x14, 0x27, 0x31, 0x34, 0x35, 0x36, 0x37, 0x3B, 0x3D)) for r in sent_during_live))
        finally:
            session.close()


class LiveCliTests(unittest.TestCase):
    def test_cli_live_sim_count_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            csv_path = Path(d) / "live.csv"
            rc, out, err = run_cli(
                "live", "--sim", "--count", "2", "--interval", "0", "--csv", str(csv_path)
            )
            self.assertEqual(rc, 0, err + out)
            self.assertIn("Live данные: KWP 21 01", out)
            self.assertIn("ECT°C", out)
            self.assertIn("[OK] Live данные: 2 сэмплов", out)
            self.assertIn("выполнено", out)
            self.assertIn(str(csv_path), out)
            with csv_path.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(tuple(rows[0]), LIVE_CSV_HEADER)
            self.assertEqual(len(rows), 3)  # header + 2 samples
            self.assertEqual(len(rows[1]), len(LIVE_CSV_HEADER))
            # Simulator defaults: ECT 90, IAT 25, MAP 101, RPM 750, MAF 2.50.
            self.assertEqual(rows[1][2], "90")
            self.assertEqual(rows[1][3], "25")
            self.assertEqual(rows[1][4], "101")
            self.assertEqual(rows[1][5], "750")
            self.assertEqual(rows[1][8], "2.50")
            self.assertEqual(len(rows[1][-1]), LIVE_FRAME_LEN * 2)

    def test_cli_live_bad_arguments(self):
        rc, _out, err = run_cli("live", "--sim", "--interval", "-1", "--count", "1")
        self.assertEqual(rc, 2)
        self.assertIn("--interval", err)
        rc, _out, err = run_cli("live", "--sim", "--count", "-1")
        self.assertEqual(rc, 2)
        self.assertIn("--count", err)

    def test_cli_live_csv_append_keeps_single_header(self):
        with tempfile.TemporaryDirectory() as d:
            csv_path = Path(d) / "live.csv"
            self.assertEqual(run_cli("live", "--sim", "--count", "1", "--interval", "0", "--csv", str(csv_path))[0], 0)
            # Second CLI run to the same file uses append in GUI; CLI always opens "w" (fresh log).
            self.assertEqual(run_cli("live", "--sim", "--count", "1", "--interval", "0", "--csv", str(csv_path))[0], 0)
            with csv_path.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(len(rows), 2)
            self.assertEqual(tuple(rows[0]), LIVE_CSV_HEADER)


if __name__ == "__main__":
    unittest.main()
