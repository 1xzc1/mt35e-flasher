"""Simulated CHIPSOFT adapter + MT35E-like KWP2000 ECU.

Used by the unit tests and by ``--sim`` mode.  It implements the public
KWP2000 upload/download/memory services in a way a real ECU *may* implement
them, so the complete flashing pipeline can be exercised without hardware.
It is NOT a model of the proprietary MT35E programming protocol.
"""

from __future__ import annotations

import random
import struct
import time
from collections import deque

from . import constants as c
from .chipsoft import checksum16, decode_msg, encode_msg
from .kline import decode_kline, encode_kline, parse_alfid_data, parse_mem_request
from .transport import VirtualPort

SIM_FLASH_SIZE = 512 * 1024
SIM_BASES = (0x80000000, 0xA0000000, 0x00000000)
SIM_MAX_BLOCK = 64  # total bytes in a 0x76 response, incl. SID
# Real MT35E 2.1 programming geometry captured from SPS (31.12.2026).
SIM_PROG_BASE = 0xA08000
SIM_PROG_SIZE = 491520  # 0x78000, flash region 0xA08000..0xA7FFFF
SIM_PROG_BLOCK = 250
SIM_PROG_SEED = b"\x1E\x31"
SIM_PROG_KEY = b"\x4B\xF8"


def build_demo_flash(size: int = SIM_FLASH_SIZE) -> bytearray:
    rnd = random.Random(0x35E)
    data = bytearray(rnd.randbytes(size))
    banner = b"DELCO MT35E 2.1 K-LINE DEMO FIRMWARE - NOT REAL ECU DATA"
    data[0 : len(banner)] = banner
    data[0x100 : 0x120] = b"MT35E-DEMO-512K".ljust(0x20, b"\x00")
    return data


def build_sim_live_frame(
    *,
    ect_c: float = 90.0,
    iat_c: float = 25.0,
    map_kpa: float = 101.0,
    rpm: float = 750.0,
    speed_kmh: float = 0.0,
    timing_deg: float = 10.0,
    maf_gps: float = 2.50,
    tps_pct: float = 18.0,
    stft_pct: float = 0.0,
) -> bytes:
    """Build a 106-byte simulator answer for live data (KWP 21 01).

    Offsets follow the real MT35E ``21 01`` block decoded in ``live.py``.
    """
    data = bytearray(106)
    data[32:34] = int(round(rpm * 4)).to_bytes(2, "big")
    data[36] = int(round(speed_kmh)) & 0xFF
    data[39] = (int(round(ect_c)) + 40) & 0xFF
    data[41] = (int(round(iat_c)) + 40) & 0xFF
    data[44:46] = int(round(maf_gps * 100)).to_bytes(2, "big")
    data[47] = int(round(map_kpa)) & 0xFF
    data[55] = int(round(tps_pct * 255.0 / 100.0)) & 0xFF
    data[66] = int(round((timing_deg + 64.0) * 2.0)) & 0xFF
    data[82] = int(round(stft_pct * 128.0 / 100.0 + 128.0)) & 0xFF
    return bytes(data)


class SimulatedMT35EEcu:
    """A small KWP2000 server that answers like an MT35E-ish demo ECU."""

    def __init__(self, *, s2_timeout_s: float | None = None, s2_silent: bool = False) -> None:
        self.flash = build_demo_flash()
        self.vin = b"W0L0TEST000000001"
        self.shopcode = b"T123456789"
        self.prog_date_bcd = b"\x26\x12\x31"
        self.ident_80_record: bytes | None = None
        self.dtcs: list[tuple[int, int]] = [(0x0171, 0x2F), (0x0300, 0x24), (0x0420, 0x08)]
        self.comm_started = False
        # Optional S2 idle-timeout model (disabled by default so legacy tests
        # behave as before).  When the tester is silent longer than S2, the
        # ECU leaves the diagnostic session: it either answers with NRC 0x22
        # or (like a real ECU in normal communication) stays silent.
        self.s2_timeout_s = s2_timeout_s
        self.s2_silent = s2_silent
        self.last_request_at: float | None = None
        self.session = 0x81
        self.upload: dict[str, int] | None = None
        self.download: dict | None = None
        self.requests_seen: list[bytes] = []
        # Real MT35E programming state (see SPS capture from 31.12.2026).
        self.security_seed_requested = False
        self.security_unlocked = False
        self.prog_region = bytearray(b"\xFF" * SIM_PROG_SIZE)
        self.prog_vin: bytes | None = None
        self.prog_shopcode: bytes | None = None
        self.prog_date: bytes | None = None
        self.routine_08_attempts = 0
        # Live data block for ReadDataByLocalIdentifier 0x21 0x01.
        self.live_values: dict[str, float] = {
            "ect_c": 90.0,
            "iat_c": 25.0,
            "map_kpa": 101.0,
            "rpm": 750.0,
            "speed_kmh": 0.0,
            "timing_deg": 10.0,
            "maf_gps": 2.50,
            "tps_pct": 18.0,
            "stft_pct": 0.0,
        }
        self.live_reads = 0

    # -- memory map --------------------------------------------------------
    def _offset(self, addr: int, size: int) -> int:
        for base in SIM_BASES:
            if base <= addr and addr + size <= base + len(self.flash):
                return addr - base
        raise KeyError(f"address {addr:#x} size {size} outside demo flash")

    def read_memory(self, addr: int, size: int) -> bytes:
        off = self._offset(addr, size)
        return bytes(self.flash[off : off + size])

    def write_memory(self, addr: int, data: bytes) -> None:
        off = self._offset(addr, len(data))
        self.flash[off : off + len(data)] = data

    # -- K-line framing ----------------------------------------------------
    def fast_init(self, data: bytes) -> bytes | None:
        parsed = decode_kline(data)
        if parsed is None:
            return None
        _fmt, target, source, payload = parsed
        if target != 0x11:
            return None
        reply = self._handle(payload)
        if reply is None:
            return None
        return encode_kline(reply, target=source, source=0x11)

    def five_baud_init(self, address: int) -> bytes | None:
        if address == 0x33:
            return b"\x8f\x3a"
        return None

    def on_message(self, data: bytes) -> bytes | None:
        parsed = decode_kline(data)
        if parsed is None:
            return None
        _fmt, target, source, payload = parsed
        if target != 0x11:
            return None
        reply = self._handle(payload)
        if reply is None:
            return None
        return encode_kline(reply, target=source, source=0x11)

    def _neg(self, sid: int, nrc: int) -> bytes:
        return bytes([0x7F, sid & 0xFF, nrc & 0xFF])

    def _handle(self, payload: bytes) -> bytes | None:
        now = time.monotonic()
        if (
            self.comm_started
            and self.s2_timeout_s is not None
            and self.last_request_at is not None
            and now - self.last_request_at > self.s2_timeout_s
        ):
            self.comm_started = False
            self.session = 0x81
            self.upload = None
            self.download = None
        self.requests_seen.append(bytes(payload))
        if not payload:
            return self._neg(0, 0x10)
        sid = payload[0]
        if sid != 0x81 and not self.comm_started:
            if self.s2_silent:
                return None
            return self._neg(sid, 0x22)
        handler = {
            0x81: self._start_comm,
            0x82: self._stop_comm,
            0x10: self._start_session,
            0x3E: self._tester_present,
            0x1A: self._read_ident,
            0x18: self._read_dtc,
            0x14: self._clear_dtc,
            0x21: self._read_local_id,
            0x23: self._read_memory_by_address,
            0x3D: self._write_memory_by_address,
            0x35: self._request_upload,
            0x34: self._request_download,
            0x36: self._transfer_data,
            0x37: self._request_transfer_exit,
            0x27: self._security_access,
            0x31: self._start_routine,
            0x83: self._access_timing,
            0x3B: self._write_local_id,
            0x11: self._ecu_reset,
        }.get(sid)
        if handler is None:
            return self._neg(sid, 0x11)
        try:
            reply = handler(payload)
        except (ValueError, struct.error):
            return self._neg(sid, 0x31)
        except KeyError:
            return self._neg(sid, 0x31)
        if self.comm_started:
            self.last_request_at = now
        return reply

    # -- service handlers --------------------------------------------------
    def _start_comm(self, payload: bytes) -> bytes:
        self.comm_started = True
        self.session = 0x81
        self.last_request_at = time.monotonic()
        # Note: the real ECU retains the security state across 82 + fast init
        # (SPS calls 31 08 after 82 + fast init without a second 27 02 sequence).
        return bytes([0xC1, 0x8F, 0x3A])

    def _stop_comm(self, payload: bytes) -> bytes:
        self.comm_started = False
        self.last_request_at = None
        return bytes([0xC2])

    # -- real MT35E programming services ----------------------------------
    def _security_access(self, payload: bytes) -> bytes:
        if len(payload) < 2:
            return self._neg(0x27, 0x13)
        sub = payload[1]
        if sub == 0x01:
            if len(payload) != 2:
                return self._neg(0x27, 0x13)
            self.security_seed_requested = True
            self.security_unlocked = False
            return bytes([0x67, 0x01]) + SIM_PROG_SEED
        if sub == 0x02:
            if len(payload) != 4:
                return self._neg(0x27, 0x13)
            if not self.security_seed_requested:
                return self._neg(0x27, 0x22)
            if payload[2:] == SIM_PROG_KEY:
                self.security_unlocked = True
                return bytes([0x67, 0x02])
            self.security_unlocked = False
            return self._neg(0x27, 0x35)
        return self._neg(0x27, 0x12)

    def _start_routine(self, payload: bytes) -> bytes:
        if len(payload) < 2:
            return self._neg(0x31, 0x13)
        if not self.security_unlocked:
            return self._neg(0x31, 0x33)
        lid = payload[1]
        if lid == 0xFD:
            return bytes([0x71, 0xFD])
        if lid == 0x01:
            self.prog_region = bytearray(b"\xFF" * SIM_PROG_SIZE)
            self.download = None
            return bytes([0x71, 0x01])
        if lid == 0x02:
            checksum = sum(self.prog_region) & 0xFFFF
            return bytes([0x71, 0x02]) + checksum.to_bytes(2, "big")
        if lid == 0x08:
            self.routine_08_attempts += 1
            if self.routine_08_attempts < 3:
                return self._neg(0x31, 0x21)  # busyRepeatRequest twice, then OK
            # The real ECU commits 3B 90/98/99 identifiers during 31 08.
            # Observed on the real MT35E 2.1 (02.01.2027): stored DTCs are NOT
            # cleared by 31 08, so post-check compares them with the baseline.
            if self.prog_vin and len(self.prog_vin) == 17:
                self.vin = bytes(self.prog_vin)
            if self.prog_shopcode and len(self.prog_shopcode) == 10:
                self.shopcode = bytes(self.prog_shopcode)
            if self.prog_date and len(self.prog_date) == 4:
                self.prog_date_bcd = bytes(self.prog_date[1:4])
            return bytes([0x71, 0x08])
        return self._neg(0x31, 0x12)

    def _access_timing(self, payload: bytes) -> bytes:
        if len(payload) < 2:
            return self._neg(0x83, 0x13)
        sub = payload[1]
        if sub == 0x00 and len(payload) == 2:
            return bytes([0xC3, 0x00, 0x00, 0xFE, 0x01, 0xFE, 0x00])
        if sub == 0x03 and len(payload) == 7:
            return bytes([0xC3, 0x03])
        return self._neg(0x83, 0x12)

    def _write_local_id(self, payload: bytes) -> bytes:
        if len(payload) < 2:
            return self._neg(0x3B, 0x13)
        if not self.security_unlocked:
            return self._neg(0x3B, 0x33)
        lid = payload[1]
        data = bytes(payload[2:])
        if lid == 0x90:
            self.prog_vin = data
        elif lid == 0x98:
            self.prog_shopcode = data
        elif lid == 0x99:
            self.prog_date = data
        else:
            return self._neg(0x3B, 0x31)
        return bytes([0x7B, lid])

    def _ecu_reset(self, payload: bytes) -> bytes:
        if len(payload) != 2 or payload[1] != 0x01:
            return self._neg(0x11, 0x12)
        self.comm_started = False
        self.last_request_at = None
        self.session = 0x81
        self.upload = None
        self.download = None
        self.security_seed_requested = False
        self.security_unlocked = False
        return bytes([0x51])

    def _start_session(self, payload: bytes) -> bytes:
        if len(payload) != 2:
            return self._neg(0x10, 0x13)
        mode = payload[1]
        if mode not in (0x81, 0x85, 0x86, 0x87, 0x89):
            return self._neg(0x10, 0x12)
        self.session = mode
        return bytes([0x50, mode])

    def _tester_present(self, payload: bytes) -> bytes:
        return bytes([0x7E])

    def _ident_80_default(self) -> bytes:
        # Post-SPS layout of the real ECU: the identity tokens match the
        # x0900001 stock image catalog (12249823 JY / FHWC / D06001 / Z16XEP).
        return (
            self.vin[:17].ljust(17, b" ")
            + self.shopcode[:10].ljust(10, b" ")
            + b" "
            + self.prog_date_bcd[:3]
            + b"DEL  "
            + b"011D22995012249823 JY"
            + b"FHWC\x00\x06"
            + b"D06001Z16XEP\x1d\x02"
            + b"POP3309 "
        )

    def _read_ident(self, payload: bytes) -> bytes:
        if len(payload) != 2:
            return self._neg(0x1A, 0x13)
        ident = payload[1]
        if ident == 0x80 and self.ident_80_record is not None:
            return bytes(self.ident_80_record)
        values = {
            0x80: self._ident_80_default(),
            0x81: b"MT35E 2.1",
            0x82: b"DELPHI",
            0x87: b"1224923",
            0x88: b"FFFR",
            0x89: b"X07",
            0x90: self.vin,
            0x9B: b"K-LINE DEMO",
        }
        if ident in values:
            return bytes([0x5A, ident]) + values[ident]
        return self._neg(0x1A, 0x12)

    def _read_dtc(self, payload: bytes) -> bytes:
        if len(payload) != 4:
            return self._neg(0x18, 0x13)
        out = bytearray([0x58, len(self.dtcs)])
        for code, status in self.dtcs:
            out += code.to_bytes(2, "big") + bytes([status])
        return bytes(out)

    def _clear_dtc(self, payload: bytes) -> bytes:
        if len(payload) != 3:
            return self._neg(0x14, 0x13)
        self.dtcs.clear()
        return bytes([0x54])

    def live_frame(self) -> bytes:
        """Current 106-byte live-data block (KWP 21 01)."""
        self.live_reads += 1
        return build_sim_live_frame(**self.live_values)

    def _read_local_id(self, payload: bytes) -> bytes:
        if len(payload) < 2:
            return self._neg(0x21, 0x13)
        lid = payload[1]
        if lid == 0x01:
            return bytes([0x61, lid]) + self.live_frame()
        table = {
            0x02: bytes([0x00, 0x0D, 0x40, 0x00]),
            0x03: bytes([0x80, 0x30]),
        }
        if lid in table:
            return bytes([0x61, lid]) + table[lid]
        return self._neg(0x21, 0x12)

    def _read_memory_by_address(self, payload: bytes) -> bytes:
        # Real MT35E (SPS/GM KWP2000 dialect): "23 <addr:3> <size:1>" without
        # ALFID, only in the unlocked programming session 0x85.
        if len(payload) == 5 and self.session == 0x85 and self.security_unlocked:
            addr = int.from_bytes(payload[1:4], "big")
            size = payload[4]
            if size == 0 or size > SIM_PROG_BLOCK:
                return self._neg(0x23, 0x31)
            if SIM_PROG_BASE <= addr and addr + size <= SIM_PROG_BASE + len(self.prog_region):
                off = addr - SIM_PROG_BASE
                return bytes([0x63]) + bytes(self.prog_region[off : off + size])
            try:
                return bytes([0x63]) + self.read_memory(addr, size)
            except KeyError:
                return self._neg(0x23, 0x31)
        addr, size = parse_mem_request(payload[1:])
        if size == 0 or size > 62:
            return self._neg(0x23, 0x31)
        return bytes([0x63]) + self.read_memory(addr, size)

    def _write_memory_by_address(self, payload: bytes) -> bytes:
        addr, data = parse_alfid_data(payload[1:])
        if not data:
            return self._neg(0x3D, 0x13)
        self.write_memory(addr, data)
        return bytes([0x7D])

    def _request_upload(self, payload: bytes) -> bytes:
        if len(payload) < 2:
            return self._neg(0x35, 0x13)
        dfi = payload[1]
        if dfi != 0:
            return self._neg(0x35, 0x31)
        addr, size = parse_mem_request(payload[2:])
        if size == 0:
            return self._neg(0x35, 0x31)
        self._offset(addr, size)  # raises KeyError -> NRC 0x31
        self.upload = {"addr": addr, "size": size, "done": 0}
        return bytes([0x75, 0x20, (SIM_MAX_BLOCK >> 8) & 0xFF, SIM_MAX_BLOCK & 0xFF])

    def _request_download(self, payload: bytes) -> bytes:
        if len(payload) == 1:
            # Real MT35E: bare RequestDownload 0x34 -> 74 FF; each 0x36 block
            # carries a 3-byte flash address followed by up to 250 data bytes.
            if not self.security_unlocked:
                return self._neg(0x34, 0x33)
            self.download = {"mode": "mt35e", "done": 0}
            return bytes([0x74, 0xFF])
        if len(payload) < 2:
            return self._neg(0x34, 0x13)
        dfi = payload[1]
        if dfi != 0:
            return self._neg(0x34, 0x31)
        addr, size = parse_mem_request(payload[2:])
        if size == 0:
            return self._neg(0x34, 0x31)
        self._offset(addr, size)  # validate range
        self.download = {"addr": addr, "size": size, "done": 0}
        return bytes([0x74, 0x20, (SIM_MAX_BLOCK >> 8) & 0xFF, SIM_MAX_BLOCK & 0xFF])

    def _transfer_data(self, payload: bytes) -> bytes:
        if self.upload is not None:
            state = self.upload
            chunk = min(SIM_MAX_BLOCK - 1, state["size"] - state["done"])
            if chunk <= 0:
                return self._neg(0x36, 0x31)
            data = self.read_memory(state["addr"] + state["done"], chunk)
            state["done"] += chunk
            return bytes([0x76]) + data
        if self.download is not None and self.download.get("mode") == "mt35e":
            if not self.security_unlocked:
                return self._neg(0x36, 0x33)
            if len(payload) < 5:
                return self._neg(0x36, 0x13)
            addr = int.from_bytes(payload[1:4], "big")
            data = payload[4:]
            state = self.download
            expected_addr = SIM_PROG_BASE + state["done"]
            if len(data) > SIM_PROG_BLOCK or state["done"] + len(data) > SIM_PROG_SIZE:
                return self._neg(0x36, 0x31)
            if addr != expected_addr:
                return self._neg(0x36, 0x31)
            off = state["done"]
            self.prog_region[off : off + len(data)] = data
            state["done"] += len(data)
            return bytes([0x76])
        if self.download is not None:
            state = self.download
            data = payload[1:]
            if not data or len(data) > SIM_MAX_BLOCK - 1:
                return self._neg(0x36, 0x71)
            if state["done"] + len(data) > state["size"]:
                return self._neg(0x36, 0x31)
            self.write_memory(state["addr"] + state["done"], data)
            state["done"] += len(data)
            return bytes([0x76])
        return self._neg(0x36, 0x22)

    def _request_transfer_exit(self, payload: bytes) -> bytes:
        if self.upload is None and self.download is None:
            return self._neg(0x37, 0x24)
        self.upload = None
        self.download = None
        return bytes([0x77])


class VirtualChipSoftAdapter:
    """Emulates the CHIPSOFT USB wire protocol in memory."""

    MAX_DATA = 4128

    def __init__(self, ecu: SimulatedMT35EEcu | None = None, *, battery_mv: int = 13800) -> None:
        self.ecu = ecu or SimulatedMT35EEcu()
        self.battery_mv = battery_mv
        self.prog_mv = 0
        self.model = c.MODEL_PRO
        self.fw = "CHIPSOFT J2534 Pro v. 1.5.1 (sim)"
        self.sn = bytes([0xE3, 0xD7, 0xB0, 0x67, 0xA6, 0x66, 0x8A, 0x7D, 4, 0, 0, 0])
        self.clock = 0
        self.channels: dict[int, dict] = {}
        self.filters: dict[int, dict[int, str]] = {}
        self.next_filter_id = 1
        self.params: dict[tuple[int, int], int] = {}
        self.ecu_rx: dict[int, deque[bytes]] = {}
        self.read_slice_polls = 0

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _reply(cmd: int, payload: bytes = b"", status: int = 0) -> bytes:
        return struct.pack("<HHHH", cmd, len(payload), status, checksum16(payload)) + payload

    def _tick(self, amount: int = 1) -> None:
        self.clock = (self.clock + amount) & 0xFFFFFFFF

    def port(self) -> VirtualPort:
        return VirtualPort(self)

    # -- frame dispatcher --------------------------------------------------
    def handle_frame(self, cmd: int, payload: bytes, checksum: int) -> bytes:
        self._tick()
        if checksum != checksum16(payload):
            return self._reply(cmd, b"", status=0x07)
        try:
            data = self._dispatch(cmd, payload)
            return self._reply(cmd, data)
        except _AdapterStatus as exc:
            return self._reply(cmd, exc.payload, status=exc.status)

    def _need_channel(self, ch: int) -> dict:
        try:
            return self.channels[ch]
        except KeyError:
            raise _AdapterStatus(c.STATUS_INVALID_CHANNEL) from None

    def _dispatch(self, cmd: int, payload: bytes) -> bytes:
        if cmd == c.CMD_OPEN_DEVICE:
            return struct.pack("<Ii", self.clock, 4)
        if cmd == c.CMD_GET_INFO:
            return self.fw.encode()
        if cmd == c.CMD_GET_SN:
            return self.sn
        if cmd == c.CMD_GET_VOLTAGE:
            return struct.pack("<I", self.battery_mv)
        if cmd == c.CMD_GET_PROG_VOLTAGE:
            return struct.pack("<I", self.prog_mv)
        if cmd == c.CMD_SET_PROG_VOLTAGE:
            pin, mv = struct.unpack("<II", payload)
            self.prog_mv = mv
            return b""
        if cmd == c.CMD_CLOSE_DEVICE:
            self.channels.clear()
            return struct.pack("<Ii", self.clock, 4)
        if cmd == c.CMD_CONNECT:
            proto, flags, baud = struct.unpack("<III", payload)
            if proto in self.channels:
                raise _AdapterStatus(c.STATUS_PROTOCOL_ALREADY_OPEN)
            if not c.model_supports(self.model, proto):
                raise _AdapterStatus(c.STATUS_PROTOCOL_NOT_SUPPORTED)
            rng = c.baud_range(proto)
            if rng is not None and not (rng[0] <= baud <= rng[1]):
                raise _AdapterStatus(c.STATUS_INVALID_BAUD_FOR_PROTOCOL)
            self.channels[proto] = {
                "flags": flags,
                "baud": baud,
                "loopback": False,
                "pins": c.default_pins(proto, flags),
            }
            self.ecu_rx.setdefault(proto, deque())
            self.filters[proto] = {}
            self.ecu.comm_started = False
            self.ecu.last_request_at = None
            self.ecu.upload = None
            self.ecu.download = None
            return b""
        if cmd == c.CMD_DISCONNECT:
            (ch,) = struct.unpack("<I", payload)
            if ch not in self.channels:
                raise _AdapterStatus(c.STATUS_INVALID_CHANNEL)
            del self.channels[ch]
            self.filters.pop(ch, None)
            self.ecu_rx.pop(ch, None)
            return b""
        if cmd == c.CMD_SET_PARAM:
            ch, param, value = struct.unpack("<III", payload)
            self._need_channel(ch)
            self.params[(ch, param)] = value
            if param == c.CFG_LOOPBACK:
                self.channels[ch]["loopback"] = value != 0
            elif param == c.CFG_J1962_PINS:
                a, b = (value >> 8) & 0xFF, value & 0xFF
                self.channels[ch]["pins"] = tuple(p for p in (a, b) if p)
            return b""
        if cmd == c.CMD_GET_PARAM:
            ch, param, _ = struct.unpack("<III", payload)
            self._need_channel(ch)
            return struct.pack("<I", self.params.get((ch, param), 0))
        if cmd == c.CMD_ADD_FILTER:
            ch, kind = struct.unpack_from("<II", payload, 0)
            ch_state = self._need_channel(ch)
            if not ch_state["pins"]:
                raise _AdapterStatus(c.STATUS_NEED_J1962_PINS)
            # Validate the three 21-byte blocks.
            if len(payload) != 8 + 63:
                raise _AdapterStatus(0x07)
            fid = self.next_filter_id
            self.next_filter_id += 1
            self.filters[ch][fid] = "pass" if kind == c.FILTER_PASS else "other"
            return struct.pack("<I", fid)
        if cmd == c.CMD_CLEAR_FILTERS:
            (ch,) = struct.unpack("<I", payload)
            self._need_channel(ch)
            self.filters[ch].clear()
            return b""
        if cmd == c.CMD_DEL_FILTER:
            ch, fid = struct.unpack("<II", payload)
            self._need_channel(ch)
            if fid not in self.filters[ch]:
                raise _AdapterStatus(c.STATUS_FILTER_ID_NOT_FOUND)
            del self.filters[ch][fid]
            return b""
        if cmd == c.CMD_CLEAR_RX:
            (ch,) = struct.unpack("<I", payload)
            self._need_channel(ch)
            self.ecu_rx[ch].clear()
            return b""
        if cmd == c.CMD_CLEAR_TX:
            (ch,) = struct.unpack("<I", payload)
            self._need_channel(ch)
            return b""
        if cmd == c.CMD_FAST_INIT:
            if len(payload) < 16:
                raise _AdapterStatus(0x07)
            msg, extra, _ = decode_msg(payload)
            self._need_channel(msg.protocol)
            if not self.channels[msg.protocol]["pins"]:
                raise _AdapterStatus(c.STATUS_NEED_J1962_PINS)
            resp = self.ecu.fast_init(msg.data)
            if resp is None:
                return b""  # request() sees empty -> NO_RESPONSE
            return encode_msg(msg.protocol, self.clock, 0, 0, resp)
        if cmd == c.CMD_FIVE_BAUD_INIT:
            ch = struct.unpack_from("<I", payload, 0)[0]
            addr = payload[4]
            self._need_channel(ch)
            key = self.ecu.five_baud_init(addr)
            if key is None:
                raise _AdapterStatus(c.STATUS_FIVE_BAUD_NO_RESPONSE)
            return key
        if cmd == c.CMD_WRITE_MSG:
            timeout = struct.unpack_from("<I", payload, 0)[0]
            msg, extra, _ = decode_msg(payload[4:])
            ch_state = self._need_channel(msg.protocol)
            if not ch_state["pins"]:
                raise _AdapterStatus(c.STATUS_NEED_J1962_PINS)
            resp = self.ecu.on_message(msg.data)
            if resp is not None:
                self.ecu_rx[msg.protocol].append(
                    encode_msg(msg.protocol, self.clock, 0, 0, resp)
                )
            if ch_state["loopback"]:
                self.ecu_rx[msg.protocol].append(
                    encode_msg(msg.protocol, self.clock, c.RX_TX_MSG_TYPE, 0, msg.data)
                )
            return struct.pack("<II", self.clock, 0)
        if cmd == c.CMD_READ_MSGS:
            ch, wait_ms = struct.unpack("<II", payload)
            self._need_channel(ch)
            queue = self.ecu_rx.get(ch)
            if not queue:
                raise _AdapterStatus(c.STATUS_READ_EMPTY)
            msgs: list[bytes] = []
            while queue and len(msgs) < 8:
                msgs.append(queue.popleft())
            body = struct.pack("<HH", len(msgs), 0) + b"".join(msgs)
            return body
        # Unknown commands are refused, never forwarded to dangerous codes.
        raise _AdapterStatus(0x07)


class _AdapterStatus(Exception):
    def __init__(self, status: int, payload: bytes = b"") -> None:
        super().__init__(status)
        self.status = status
        self.payload = payload


def simulated_port(battery_mv: int = 13800) -> tuple[VirtualPort, VirtualChipSoftAdapter]:
    adapter = VirtualChipSoftAdapter(battery_mv=battery_mv)
    return adapter.port(), adapter


def simulated_port_with_ecu(ecu: SimulatedMT35EEcu, battery_mv: int = 13800) -> tuple[VirtualPort, VirtualChipSoftAdapter]:
    adapter = VirtualChipSoftAdapter(ecu=ecu, battery_mv=battery_mv)
    return adapter.port(), adapter
