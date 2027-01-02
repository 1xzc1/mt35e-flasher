"""Pure-Python driver for CHIPSOFT J2534 Lite/Mid/Pro adapters (USB CDC-ACM).

The adapter is a USB CDC-ACM device (VID 0x0483, PID 0x5740) and speaks a
compact binary command protocol over a virtual serial port.  This module
implements that protocol directly, so the vendor Windows DLL is not required:
the same code works on Windows, macOS and Linux with pyserial installed.

The wire protocol was documented by the open-source ``chipsoft-j2534`` project
(https://github.com/dezemand/chipsoft-j2534, MIT/Apache-2.0).
"""

from __future__ import annotations
from .i18n import tr

import logging
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import constants as c
from .transport import AdapterError, BytePort, Message, TransportError

log = logging.getLogger("mt35e.chipsoft")
wire_log = logging.getLogger("mt35e.wire")

MAX_DATA = 4128
BASE_TIMEOUT = 3.0
FIRMWARE_MARK = "1.5"


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _i32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<i", data, offset)[0]


def _u32s(*values: int) -> bytes:
    return struct.pack("<" + "I" * len(values), *values)


def checksum16(data: bytes) -> int:
    return sum(data) & 0xFFFF


def frame(command: int, payload: bytes = b"") -> bytes:
    return struct.pack("<HHHH", command, len(payload), 0, checksum16(payload)) + payload


def encode_msg(protocol: int, timestamp_ms: int, flags: int, extra: int, data: bytes) -> bytes:
    return struct.pack("<IIHIH", protocol, timestamp_ms & 0xFFFFFFFF, len(data), flags & 0xFFFFFFFF, extra & 0xFFFF) + data


def decode_msg(data: bytes) -> tuple[Message, int, int]:
    if len(data) < 16:
        raise TransportError("malformed message: header cut short")
    protocol, timestamp, length, flags, extra = struct.unpack_from("<IIHIH", data, 0)
    if len(data) < 16 + length:
        raise TransportError("malformed message: data cut short")
    msg = Message(
        protocol=protocol,
        timestamp_ms=timestamp,
        data=bytes(data[16 : 16 + length]),
        rx_status=flags,
        error=extra,
    )
    return msg, extra, 16 + length


def decode_read(payload: bytes) -> list[tuple[Message, int]]:
    if not payload:
        return []
    if len(payload) < 4:
        raise AdapterError(c.STATUS_BAD_LENGTH, "read")
    count = _u16(payload, 0)
    at = 4
    out: list[tuple[Message, int]] = []
    for _ in range(count):
        msg, err, used = decode_msg(payload[at:])
        out.append((msg, err))
        at += used
    return out


def filter_block(data: bytes, protocol: int, tx_flags: int) -> bytes:
    if len(data) > 12:
        raise TransportError("filter message is longer than 12 bytes")
    return data.ljust(12, b"\x00") + bytes([len(data)]) + _u32s(protocol, tx_flags)


def reply_len_ok(command: int, payload: bytes) -> bool:
    n = len(payload)
    if command in (c.CMD_GET_SN, 0x02):
        return n == 12
    if command in (
        c.CMD_CONNECT,
        c.CMD_DISCONNECT,
        0x0A,
        c.CMD_SET_PARAM,
        c.CMD_SET_PROG_VOLTAGE,
        c.CMD_CLEAR_TX,
        c.CMD_CLEAR_RX,
        c.CMD_CLEAR_FILTERS,
        c.CMD_DEL_FILTER,
        c.CMD_DEL_PERIODIC,
        c.CMD_CLEAR_PERIODIC,
        c.CMD_IOCTL,
    ):
        return n == 0
    if command == c.CMD_FAST_INIT:
        return n == 0 or (n >= 16 and n == 16 + _u16(payload, 8))
    if command == c.CMD_FIVE_BAUD_INIT:
        return n in (2, 3)
    if command in (c.CMD_OPEN_DEVICE, c.CMD_CLOSE_DEVICE):
        return n == 8
    if command in (c.CMD_GET_PARAM, c.CMD_GET_VOLTAGE, c.CMD_ADD_FILTER, c.CMD_GET_PROG_VOLTAGE):
        return n == 4
    if command == c.CMD_ADD_PERIODIC:
        return n == 2
    return True


@dataclass
class _Channel:
    protocol: int
    flags: int
    loopback: bool = False
    mixed_format: int = 0
    pins: tuple[int, ...] = ()
    rx: deque[Message] = field(default_factory=deque)


class ChipSoftDevice:
    """A CHIPSOFT J2534 adapter accessed through a byte port."""

    def __init__(self, port: BytePort, *, check_firmware: bool = True, label: str = "") -> None:
        self.port = port
        self.label = label
        self.model: str = c.MODEL_UNKNOWN
        self.info: str = ""
        self.clock0: int = 0
        self._opened_at: float = time.monotonic()
        self._channels: dict[int, _Channel] = {}
        self._aux_pin = 0
        self._read_slice_ms = 100
        self._closed = False
        self._io_lock = threading.RLock()
        self._open(check_firmware)

    # -- low level ---------------------------------------------------------
    def _open(self, check_firmware: bool) -> None:
        try:
            self.port.discard_input()
        except Exception:
            pass
        reply = self.request(c.CMD_OPEN_DEVICE, b"", BASE_TIMEOUT)
        self._opened_at = time.monotonic()
        self.clock0 = _u32(reply, 0)
        raw_model = _i32(reply, 4)
        self.model = c.model_from_raw(raw_model & 0xFFFFFFFF)
        self._aux_pin = 12 if self.model in (c.MODEL_MID, c.MODEL_PRO) else 0
        info = self.request(c.CMD_GET_INFO, b"", BASE_TIMEOUT)
        end = info.find(b"\x00")
        if end >= 0:
            info = info[:end]
        self.info = info.decode("utf-8", "replace")
        if check_firmware and FIRMWARE_MARK not in self.info:
            try:
                self.request(c.CMD_CLOSE_DEVICE, b"", BASE_TIMEOUT)
            except Exception:
                pass
            self._closed = True
            raise AdapterError(
                c.STATUS_INCOMPATIBLE_FIRMWARE,
                tr(f"{self.info!r} (нужна прошивка адаптера 1.5.x; перепрошейте адаптер в J2534-режим)"),
            )

    def _read_exact(self, size: int, deadline: float, what: str) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            left = deadline - time.monotonic()
            if left <= 0:
                # Drop any late bytes so the next command starts in sync.
                try:
                    self.port.discard_input()
                except Exception:
                    pass
                raise AdapterError(c.STATUS_NO_REPLY, what)
            try:
                chunk = self.port.read(size - len(buf))
            except TransportError:
                raise
            except Exception as exc:
                raise TransportError(tr(f"Ошибка чтения из порта адаптера: {exc}")) from exc
            if chunk:
                buf.extend(chunk)
            else:
                time.sleep(min(0.002, max(0.0, left)))
        return bytes(buf)

    def request(self, command: int, payload: bytes = b"", timeout: float = BASE_TIMEOUT) -> bytes:
        """Send one command frame and return the reply payload."""
        with self._io_lock:
            what = tr(f"команда {command:#06x}")
            wire_log.debug("TX %#06x len=%d  %s", command, len(payload), payload.hex(" "))
            try:
                self.port.write(frame(command, payload))
            except TransportError:
                raise
            except Exception as exc:
                raise TransportError(tr(f"Ошибка записи в порт адаптера: {exc}")) from exc
            deadline = time.monotonic() + timeout
            header = self._read_exact(8, deadline, what)
            code, length, status, got_sum = struct.unpack("<HHHH", header)
            body = self._read_exact(length, deadline, what) if length else b""
            wire_log.debug("RX %#06x len=%d status=%#06x  %s", code, length, status, body.hex(" "))
            if code != command:
                try:
                    self.port.discard_input()
                except Exception:
                    pass
                raise TransportError(
                    tr(f"{what}: ответ на чужую команду {code:#06x} — сбросьте адаптер (переподключите USB)"),
                    code=c.J2534_ERR_FAILED,
                )
            if status != 0:
                raise AdapterError(status, what)
            if checksum16(body) != got_sum:
                raise TransportError(
                    tr(f"{what}: неверная контрольная сумма ответа адаптера"), code=c.J2534_ERR_FAILED
                )
            if not reply_len_ok(command, body):
                raise AdapterError(c.STATUS_BAD_LENGTH, what)
            return body

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.request(c.CMD_CLOSE_DEVICE, b"", BASE_TIMEOUT)
        except Exception:
            pass
        try:
            self.port.close()
        except Exception:
            pass

    def __enter__(self) -> "ChipSoftDevice":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- information -------------------------------------------------------
    def clock_ms(self) -> int:
        elapsed_ms = int((time.monotonic() - self._opened_at) * 1000)
        return (self.clock0 + elapsed_ms) & 0xFFFFFFFF

    def serial_number(self) -> bytes:
        return self.request(c.CMD_GET_SN, b"", BASE_TIMEOUT)

    def firmware_version(self) -> str | None:
        if "v. " in self.info:
            return self.info.rsplit("v. ", 1)[1].strip() or None
        return None

    def summary(self) -> str:
        fw = self.firmware_version()
        extra = tr(f", прошивка {fw}") if fw else ""
        return f"{self.info or 'CHIPSOFT'} [{self.model}{extra}]"

    def battery_mv(self) -> int:
        reply = self.request(c.CMD_GET_VOLTAGE, b"", BASE_TIMEOUT)
        return _u32(reply, 0)

    def programming_voltage_mv(self) -> int:
        reply = self.request(c.CMD_GET_PROG_VOLTAGE, b"", BASE_TIMEOUT)
        return _u32(reply, 0)

    def set_programming_voltage(self, pin: int, millivolts: int) -> None:
        if pin == c.AUX_PIN:
            pin = self._aux_pin
        self.request(c.CMD_SET_PROG_VOLTAGE, _u32s(pin, millivolts & 0xFFFFFFFF), BASE_TIMEOUT)

    # -- channels ----------------------------------------------------------
    def connect(self, protocol: int, flags: int, baud: int) -> int:
        ctx = "connect"
        if protocol in self._channels:
            raise AdapterError(c.STATUS_PROTOCOL_ALREADY_OPEN, ctx)
        if not c.model_supports(self.model, protocol):
            raise AdapterError(c.STATUS_PROTOCOL_NOT_SUPPORTED, ctx)
        rng = c.baud_range(protocol)
        if rng is not None and not (rng[0] <= baud <= rng[1]):
            raise AdapterError(c.STATUS_INVALID_BAUD_FOR_PROTOCOL, ctx)
        self.request(c.CMD_CONNECT, _u32s(protocol, flags, baud), BASE_TIMEOUT)
        self._channels[protocol] = _Channel(
            protocol=protocol, flags=flags, pins=c.default_pins(protocol, flags)
        )
        return protocol

    def disconnect(self, channel: int) -> None:
        if channel not in self._channels:
            raise AdapterError(c.STATUS_INVALID_CHANNEL, "disconnect")
        self.request(c.CMD_DISCONNECT, _u32s(channel), BASE_TIMEOUT)
        self._channels.pop(channel, None)

    def _channel(self, channel: int) -> _Channel:
        try:
            return self._channels[channel]
        except KeyError:
            raise AdapterError(c.STATUS_INVALID_CHANNEL, "channel") from None

    def _ready(self, channel: int) -> None:
        if not self._channel(channel).pins:
            raise AdapterError(c.STATUS_NEED_J1962_PINS, "channel")

    def set_config(self, channel: int, params: Sequence[tuple[int, int]]) -> None:
        for param, value in params:
            ch = self._channel(channel)
            if param == c.CFG_CAN_MIXED_FORMAT and value > 2:
                raise AdapterError(c.STATUS_INVALID_CAN_MIXED_VALUE, "CAN_MIXED_FORMAT")
            new_pins: tuple[int, ...] | None = None
            if param == c.CFG_J1962_PINS:
                a, b = (value >> 8) & 0xFF, value & 0xFF
                if a == b:
                    raise AdapterError(c.STATUS_INVALID_PIN_CONFIG, "J1962_PINS")
                new_pins = tuple(p for p in (a, b) if p != 0)
            self.request(c.CMD_SET_PARAM, _u32s(channel, param, value), BASE_TIMEOUT)
            if param == c.CFG_LOOPBACK:
                ch.loopback = value != 0
            elif param == c.CFG_CAN_MIXED_FORMAT:
                ch.mixed_format = value
            if new_pins is not None:
                ch.pins = new_pins

    def get_config(self, channel: int, param: int) -> int:
        self._channel(channel)
        reply = self.request(c.CMD_GET_PARAM, _u32s(channel, param, 0), BASE_TIMEOUT)
        return _u32(reply, 0)

    # -- messages ----------------------------------------------------------
    def write(self, channel: int, message: Message | bytes, timeout_ms: int = 1000) -> None:
        self._ready(channel)
        if isinstance(message, Message):
            data, tx_flags, proto = bytes(message.data), message.tx_flags, message.protocol
        else:
            data, tx_flags, proto = bytes(message), 0, channel
        if proto not in (0, channel):
            raise TransportError("message protocol differs from channel", code=0x15)
        if not data or len(data) > MAX_DATA:
            raise TransportError("message length is invalid", code=c.J2534_ERR_INVALID_MSG)
        payload = struct.pack("<I", max(0, int(timeout_ms))) + encode_msg(
            channel, self.clock_ms(), tx_flags, 0, data
        )
        self.request(c.CMD_WRITE_MSG, payload, BASE_TIMEOUT + max(0, timeout_ms) / 1000.0)
        ch = self._channel(channel)
        if ch.loopback:
            ch.rx.append(
                Message(
                    protocol=channel,
                    timestamp_ms=self.clock_ms(),
                    data=data,
                    rx_status=(tx_flags & 0x100) | c.RX_TX_MSG_TYPE,
                )
            )

    def read(self, channel: int, max_msgs: int = 1, timeout_ms: int = 1000) -> list[Message]:
        """Read up to ``max_msgs`` messages, waiting at most ``timeout_ms``."""
        self._channel(channel)
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        out: list[Message] = []
        while True:
            ch = self._channel(channel)
            while len(out) < max_msgs and ch.rx:
                out.append(ch.rx.popleft())
            if len(out) >= max_msgs:
                return out
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return out
            wait_ms = max(1, min(remaining_ms, self._read_slice_ms))
            try:
                reply = self.request(
                    c.CMD_READ_MSGS, _u32s(channel, wait_ms), BASE_TIMEOUT + wait_ms / 1000.0
                )
            except AdapterError as exc:
                if exc.status in c.READ_EMPTY_STATUSES:
                    continue
                raise
            self._route(channel, reply)
            if time.monotonic() >= deadline and not self._channel(channel).rx:
                return out

    def _route(self, reader: int, reply: bytes) -> None:
        reader_ch = self._channel(reader)
        for msg, err in decode_read(reply):
            if err == c.STATUS_INVALID_KWP_MSG:
                continue
            if err != 0:
                raise AdapterError(err, "received message")
            target = msg.protocol
            if reader_ch.mixed_format in (1, 2):
                # With CAN_MIXED_FORMAT raw CAN frames arrive on the ISO15765
                # channel; keep them on the reader channel for simplicity.
                target = reader
            ch = self._channels.get(target)
            if ch is not None:
                ch.rx.append(msg)

    def clear_rx(self, channel: int) -> None:
        self._ready(channel)
        self._channel(channel).rx.clear()
        self.request(c.CMD_CLEAR_RX, _u32s(channel), BASE_TIMEOUT)

    def clear_tx(self, channel: int) -> None:
        self._ready(channel)
        self.request(c.CMD_CLEAR_TX, _u32s(channel), BASE_TIMEOUT)

    # -- K-line initialisation --------------------------------------------
    def fast_init(self, channel: int, request: bytes | Message, timeout_ms: int | None = None) -> Message:
        if channel not in (
            c.PROTO_ISO9141,
            c.PROTO_ISO14230,
            c.PROTO_ISO9141_PS,
            c.PROTO_ISO14230_PS,
            c.PROTO_RS485_ISO9141,
            c.PROTO_RS485_ISO14230,
        ):
            raise AdapterError(c.STATUS_UNKNOWN_PROTOCOL, "fast init")
        self._ready(channel)
        data = bytes(request.data) if isinstance(request, Message) else bytes(request)
        wait = timeout_ms if timeout_ms is not None else 6000
        payload = encode_msg(channel, self.clock_ms(), 0, 1, data)
        reply = self.request(c.CMD_FAST_INIT, payload, max(BASE_TIMEOUT, wait / 1000.0) + 1.0)
        if not reply:
            raise AdapterError(c.STATUS_FAST_INIT_NO_RESPONSE, "fast init")
        msg, err, _ = decode_msg(reply)
        if err not in (0, c.STATUS_INVALID_KWP_MSG):
            raise AdapterError(err, "fast init")
        return msg

    def five_baud_init(self, channel: int, address: int = 0x33, timeout_ms: int = 6000) -> bytes:
        if channel not in (
            c.PROTO_ISO9141,
            c.PROTO_ISO14230,
            c.PROTO_ISO9141_PS,
            c.PROTO_ISO14230_PS,
        ):
            raise AdapterError(c.STATUS_UNKNOWN_PROTOCOL, "five-baud init")
        self._ready(channel)
        payload = _u32s(channel) + bytes([address & 0xFF])
        reply = self.request(c.CMD_FIVE_BAUD_INIT, payload, max(BASE_TIMEOUT, timeout_ms / 1000.0) + 1.0)
        return reply[:2]

    # -- filters -----------------------------------------------------------
    def start_filter(
        self,
        channel: int,
        kind: int,
        mask: Message,
        pattern: Message,
        flow_control: Message | None = None,
    ) -> int:
        self._ready(channel)
        if kind == c.FILTER_FLOW_CONTROL and flow_control is None:
            raise TransportError("flow-control filter needs a flow-control message", code=0x04)
        fc_data = bytes(flow_control.data) if flow_control is not None else b""
        if any(len(d) > 12 for d in (mask.data, pattern.data, fc_data)):
            raise TransportError("filter messages are at most 12 bytes", code=c.J2534_ERR_INVALID_MSG)
        payload = _u32s(channel, kind)
        payload += filter_block(bytes(mask.data), channel, mask.tx_flags)
        payload += filter_block(bytes(pattern.data), channel, mask.tx_flags)
        payload += filter_block(fc_data, channel, 0)
        reply = self.request(c.CMD_ADD_FILTER, payload, BASE_TIMEOUT)
        return _u32(reply, 0)

    def pass_all(self, channel: int) -> int:
        zero = Message(protocol=channel, data=b"\x00")
        return self.start_filter(channel, c.FILTER_PASS, zero, zero, None)

    def stop_filter(self, channel: int, filter_id: int) -> None:
        self._ready(channel)
        self.request(c.CMD_DEL_FILTER, _u32s(channel, filter_id), BASE_TIMEOUT)

    def clear_filters(self, channel: int) -> None:
        self._ready(channel)
        self.request(c.CMD_CLEAR_FILTERS, _u32s(channel), BASE_TIMEOUT)
