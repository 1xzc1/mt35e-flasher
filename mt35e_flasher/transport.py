"""Transport basics: errors, message container, byte ports and discovery."""

from __future__ import annotations
from .i18n import tr

import logging
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Iterable, Protocol, runtime_checkable

from . import constants as c

log = logging.getLogger("mt35e.transport")

CHIPSOFT_USB_VID = 0x0483
CHIPSOFT_USB_PID = 0x5740
DEFAULT_SERIAL_BAUD = 115_200


class TransportError(Exception):
    """An error reported by the adapter, the serial port or the protocol layer."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code

    def is_no_response(self) -> bool:
        return self.status in c.NO_RESPONSE_STATUSES


class AdapterError(TransportError):
    """The adapter replied with a non-zero status code."""

    def __init__(self, status: int, context: str = "") -> None:
        desc = c.STATUS_DESCRIPTIONS.get(status, f"adapter status {status:#04x}")
        msg = f"{context}: {desc}" if context else desc
        super().__init__(msg, status=status, code=c.j2534_code(status))


@dataclass
class Message:
    """A single J2534-style message.

    For K-line protocols (ISO 9141 / ISO 14230) ``data`` carries the K-line
    header and payload without checksum: ``[fmt, target, source, payload...]``
    (plus an extra length byte when payload is longer than 63 bytes).
    For CAN / ISO 15765 ``data`` starts with the 4-byte CAN identifier.
    """

    protocol: int
    data: bytes = b""
    tx_flags: int = 0
    rx_status: int = 0
    timestamp_ms: int = 0
    error: int = 0


@runtime_checkable
class BytePort(Protocol):
    """Minimal serial-port interface used by the CHIPSOFT wire protocol."""

    def write(self, data: bytes) -> int: ...
    def read(self, size: int) -> bytes: ...
    def discard_input(self) -> None: ...
    def close(self) -> None: ...


class SerialBytePort:
    """BytePort backed by pyserial (works on Windows, macOS and Linux)."""

    def __init__(self, port: str, baudrate: int = DEFAULT_SERIAL_BAUD, read_timeout: float = 0.05) -> None:
        try:
            import serial  # type: ignore
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise TransportError(
                tr("Для работы с реальным адаптером нужен пакет pyserial.\n"
                "Установите его командой:  python -m pip install pyserial")
            ) from exc

        self.port_name = port
        self._ser = serial.Serial()
        try:
            self._ser.port = port
            self._ser.baudrate = baudrate
            self._ser.bytesize = serial.EIGHTBITS
            self._ser.parity = serial.PARITY_NONE
            self._ser.stopbits = serial.STOPBITS_ONE
            self._ser.timeout = read_timeout
            self._ser.write_timeout = 2.0
            self._ser.xonxoff = False
            self._ser.rtscts = False
            self._ser.dsrflow = False
            try:
                # POSIX only in pyserial; ignored where unsupported.
                self._ser.exclusive = True
            except Exception:
                pass
            self._ser.open()
            # The vendor driver opens the CDC-ACM port with DTR and RTS asserted.
            try:
                self._ser.dtr = True
                self._ser.rts = True
            except Exception:  # pragma: no cover - some virtual ports reject these
                pass
            self._ser.reset_input_buffer()
            self._ser.reset_output_buffer()
        except Exception as exc:
            try:
                self._ser.close()
            except Exception:
                pass
            raise TransportError(
                tr(f"Не удалось открыть порт {port}: {exc}\n"
                "Проверьте, что порт не занят другой программой (ChipLoader, CombiLoader, сканер) "
                "и что адаптер подключён.")
            ) from exc

    def write(self, data: bytes) -> int:
        try:
            written = self._ser.write(data)
            self._ser.flush()
            return int(written or 0)
        except Exception as exc:
            raise TransportError(tr(f"Ошибка записи в {self.port_name}: {exc}")) from exc

    def read(self, size: int) -> bytes:
        try:
            chunk = self._ser.read(size)
            return bytes(chunk)
        except Exception as exc:
            raise TransportError(tr(f"Ошибка чтения из {self.port_name}: {exc}")) from exc

    def discard_input(self) -> None:
        try:
            self._ser.reset_input_buffer()
        except Exception:
            pass

    def close(self) -> None:
        try:
            if self._ser.is_open:
                self._ser.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Port discovery
# ---------------------------------------------------------------------------
@dataclass
class PortInfo:
    device: str
    description: str = ""
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None
    is_chipsoft: bool = False

    def label(self) -> str:
        mark = "*" if self.is_chipsoft else " "
        desc = self.description or "serial port"
        return f"{mark} {self.device}  —  {desc}"


def _port_infos_from_pyserial() -> list[PortInfo]:
    try:
        from serial.tools import list_ports  # type: ignore
    except ImportError:
        return []
    out: list[PortInfo] = []
    for p in list_ports.comports():
        vid = getattr(p, "vid", None)
        pid = getattr(p, "pid", None)
        desc = " ".join(x for x in (getattr(p, "description", "") or "", getattr(p, "product", "") or "") if x)
        is_cs = (vid == CHIPSOFT_USB_VID and pid == CHIPSOFT_USB_PID) or "CHIPSOFT" in desc.upper()
        out.append(
            PortInfo(
                device=p.device,
                description=desc.strip(),
                vid=vid,
                pid=pid,
                serial_number=getattr(p, "serial_number", None),
                is_chipsoft=bool(is_cs),
            )
        )
    return out


def _fallback_dev_ports() -> list[PortInfo]:
    """Best-effort discovery without pyserial (POSIX only)."""
    out: list[PortInfo] = []
    for directory, prefixes in (("/dev", ("cu.usbmodem", "ttyACM", "cu.usbserial", "ttyUSB")),):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if name.startswith(prefixes):
                out.append(PortInfo(device=os.path.join(directory, name), description="USB serial"))
    return out


def discover_ports() -> list[PortInfo]:
    """List serial ports, marking CHIPSOFT J2534 adapters (VID 0483:5740)."""
    ports = _port_infos_from_pyserial()
    if ports:
        return ports
    return _fallback_dev_ports()


def find_chipsoft_ports() -> list[PortInfo]:
    ports = [p for p in discover_ports() if p.is_chipsoft]
    if not ports:
        # Without pyserial we cannot check VID/PID; try to probe every
        # USB-looking port by its name so the user can still connect.
        ports = [p for p in discover_ports() if "usbmodem" in p.device.lower() or "ttyacm" in p.device.lower()]
    return ports


def pick_port(port: str | None = None) -> str:
    """Resolve an explicitly given port or auto-select the CHIPSOFT adapter."""
    if port:
        return port
    candidates = find_chipsoft_ports()
    if len(candidates) == 1:
        return candidates[0].device
    if not candidates:
        raise TransportError(
            tr("Адаптер CHIPSOFT J2534 не найден. Подключите его по USB, проверьте, что он "
            "в режиме J2534 (не K-Line/CANHacker прошивка), и укажите порт вручную (--port).")
        )
    listing = "\n".join("  " + p.label() for p in candidates)
    raise TransportError(tr("Найдено несколько CHIPSOFT-совместимых портов, укажите нужный через --port:\n") + listing)


# ---------------------------------------------------------------------------
# Simulation port (used by tests and --sim mode)
# ---------------------------------------------------------------------------
class VirtualPort:
    """BytePort loopback that behaves like a serial port attached to a fake adapter."""

    def __init__(self, adapter: "object") -> None:
        self._adapter = adapter  # must implement handle_bytes(request_frame) -> bytes
        self._rx = bytearray()
        self._tx = bytearray()
        self.closed = False

    def write(self, data: bytes) -> int:
        self._tx.extend(data)
        # Process complete CHIPSOFT frames from the TX buffer.
        while len(self._tx) >= 8:
            cmd, length, status, checksum = (
                int.from_bytes(self._tx[0:2], "little"),
                int.from_bytes(self._tx[2:4], "little"),
                int.from_bytes(self._tx[4:6], "little"),
                int.from_bytes(self._tx[6:8], "little"),
            )
            if len(self._tx) < 8 + length:
                break
            payload = bytes(self._tx[8 : 8 + length])
            del self._tx[: 8 + length]
            reply = self._adapter.handle_frame(cmd, payload, checksum)  # type: ignore[attr-defined]
            if reply:
                self._rx.extend(reply)
        return len(data)

    def read(self, size: int) -> bytes:
        if not self._rx:
            return b""
        chunk = bytes(self._rx[:size])
        del self._rx[:size]
        return chunk

    def discard_input(self) -> None:
        self._rx.clear()

    def close(self) -> None:
        self.closed = True


def describe_exception(exc: BaseException) -> str:
    text = str(exc) or exc.__class__.__name__
    return text
