"""Optional SAE J2534-1 (PassThru) DLL transport.

On Windows any installed J2534-1 DLL can be used (CHIPSOFT is selected by
default when present; other adapters are selectable by DLL path or via the
GUI list).  The native CHIPSOFT USB CDC transport works without any DLL.
"""

from __future__ import annotations
from .i18n import tr

import ctypes
import logging
import os
import sys
from dataclasses import dataclass
from typing import Iterable

from . import constants as c
from .transport import Message, TransportError

log = logging.getLogger("mt35e.j2534")

# J2534-1 return codes (PassThru API)
J2534_NOERROR = 0x00
J2534_ERR_NOT_SUPPORTED = 0x01
J2534_ERR_INVALID_CHANNEL_ID = 0x02
J2534_ERR_INVALID_PROTOCOL_ID = 0x03
J2534_ERR_NULL_PARAMETER = 0x04
J2534_ERR_INVALID_IOCTL_VALUE = 0x05
J2534_ERR_INVALID_FLAGS = 0x06
J2534_ERR_FAILED = 0x07
J2534_ERR_DEVICE_NOT_CONNECTED = 0x08
J2534_ERR_TIMEOUT = 0x09
J2534_ERR_INVALID_MSG = 0x0A
J2534_ERR_INVALID_TIME_INTERVAL = 0x0B
J2534_ERR_EXCEEDED_LIMIT = 0x0C
J2534_ERR_INVALID_MSG_ID = 0x0D
J2534_ERR_DEVICE_IN_USE = 0x0E
J2534_ERR_INVALID_IOCTL_ID = 0x0F
J2534_ERR_BUFFER_EMPTY = 0x10
J2534_ERR_BUFFER_FULL = 0x11
J2534_ERR_BUFFER_OVERFLOW = 0x12
J2534_ERR_PIN_INVALID = 0x13
J2534_ERR_CHANNEL_IN_USE = 0x14
J2534_ERR_MSG_PROTOCOL_ID = 0x15
J2534_ERR_INVALID_FILTER_ID = 0x16
J2534_ERR_NO_FLOW_CONTROL = 0x17
J2534_ERR_NOT_UNIQUE = 0x18
J2534_ERR_INVALID_BAUDRATE = 0x19
J2534_ERR_INVALID_DEVICE_ID = 0x1A

J2534_ERROR_NAMES = {
    0x01: "ERR_NOT_SUPPORTED",
    0x02: "ERR_INVALID_CHANNEL_ID",
    0x03: "ERR_INVALID_PROTOCOL_ID",
    0x04: "ERR_NULL_PARAMETER",
    0x05: "ERR_INVALID_IOCTL_VALUE",
    0x06: "ERR_INVALID_FLAGS",
    0x07: "ERR_FAILED",
    0x08: "ERR_DEVICE_NOT_CONNECTED",
    0x09: "ERR_TIMEOUT",
    0x0A: "ERR_INVALID_MSG",
    0x0B: "ERR_INVALID_TIME_INTERVAL",
    0x0C: "ERR_EXCEEDED_LIMIT",
    0x0D: "ERR_INVALID_MSG_ID",
    0x0E: "ERR_DEVICE_IN_USE",
    0x0F: "ERR_INVALID_IOCTL_ID",
    0x10: "ERR_BUFFER_EMPTY",
    0x11: "ERR_BUFFER_FULL",
    0x12: "ERR_BUFFER_OVERFLOW",
    0x13: "ERR_PIN_INVALID",
    0x14: "ERR_CHANNEL_IN_USE",
    0x15: "ERR_MSG_PROTOCOL_ID",
    0x16: "ERR_INVALID_FILTER_ID",
    0x17: "ERR_NO_FLOW_CONTROL",
    0x18: "ERR_NOT_UNIQUE",
    0x19: "ERR_INVALID_BAUDRATE",
    0x1A: "ERR_INVALID_DEVICE_ID",
}

# Ioctl IDs
IOCTL_GET_CONFIG = 0x01
IOCTL_SET_CONFIG = 0x02
IOCTL_READ_VBATT = 0x03
IOCTL_FIVE_BAUD_INIT = 0x04
IOCTL_FAST_INIT = 0x05
IOCTL_CLEAR_TX_BUFFER = 0x07
IOCTL_CLEAR_RX_BUFFER = 0x08
IOCTL_CLEAR_MSG_FILTERS = 0x0A
IOCTL_READ_PROG_VOLTAGE = 0x0E

DATA_SIZE = 4128


class J2534Error(TransportError):
    def __init__(self, code: int, context: str, last_error: str = "") -> None:
        self.return_code = int(code)
        name = J2534_ERROR_NAMES.get(self.return_code, f"J2534 error {self.return_code:#04x}")
        msg = f"{context}: {name}"
        if last_error:
            msg += f" — {last_error.strip()}"
        super().__init__(msg, code=self.return_code)

    def is_no_response(self) -> bool:
        text = self.message.lower()
        return self.return_code == J2534_ERR_TIMEOUT or "no response" in text or "timeout" in text


if ctypes.sizeof(ctypes.c_void_p) == 8:
    c_ulong = ctypes.c_uint32  # Windows x64: unsigned long is 32-bit; explicit is safer
else:  # pragma: no cover - 32-bit Python on Windows: unsigned long == 32-bit too
    c_ulong = ctypes.c_uint32


class PASSTHRU_MSG(ctypes.Structure):
    _fields_ = [
        ("ProtocolID", c_ulong),
        ("RxStatus", c_ulong),
        ("TxFlags", c_ulong),
        ("Timestamp", c_ulong),
        ("DataSize", c_ulong),
        ("ExtraDataIndex", c_ulong),
        ("Data", ctypes.c_ubyte * DATA_SIZE),
    ]


class SCONFIG(ctypes.Structure):
    _fields_ = [("Parameter", c_ulong), ("Value", c_ulong)]


class SCONFIG_LIST(ctypes.Structure):
    _fields_ = [("NumOfConfig", c_ulong), ("ConfigPtr", ctypes.POINTER(SCONFIG))]


class SBYTE_ARRAY(ctypes.Structure):
    _fields_ = [("NumOfBytes", c_ulong), ("BytePtr", ctypes.POINTER(ctypes.c_ubyte))]


@dataclass
class J2534DllInfo:
    name: str
    library: str
    vendor: str = ""

    def label(self) -> str:
        return f"{self.name} ({self.vendor}) — {self.library}" if self.vendor else f"{self.name} — {self.library}"


def discover_j2534_dlls() -> list[J2534DllInfo]:
    """Enumerate installed J2534-1 DLLs from the Windows registry."""
    if sys.platform != "win32":
        return []
    import winreg  # type: ignore[import-not-found]

    out: list[J2534DllInfo] = []
    seen: set[str] = set()
    for path in (r"SOFTWARE\PassThruSupport.04.04", r"SOFTWARE\WOW6432Node\PassThruSupport.04.04"):
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
        except OSError:
            continue
        try:
            idx = 0
            while True:
                try:
                    subname = winreg.EnumKey(key, idx)
                except OSError:
                    break
                idx += 1
                try:
                    sk = winreg.OpenKey(key, subname)
                except OSError:
                    continue
                with sk:
                    def val(n: str) -> str:
                        try:
                            v, _t = winreg.QueryValueEx(sk, n)
                            return str(v) if v is not None else ""
                        except OSError:
                            return ""

                    library = val("FunctionLibrary")
                    if not library or library in seen:
                        continue
                    seen.add(library)
                    out.append(
                        J2534DllInfo(
                            name=val("Name") or subname,
                            library=library,
                            vendor=val("Vendor"),
                        )
                    )
        finally:
            key.Close()
    return sorted(out, key=lambda x: (x.name.lower(), x.library.lower()))


def is_chipsoft_info(info: J2534DllInfo) -> bool:
    blob = f"{info.name} {info.vendor} {info.library}".lower()
    return "chipsoft" in blob or tr("чипсофт") in blob


def is_chipsoft_path(path: str | None) -> bool:
    blob = str(path or "").lower()
    return "chipsoft" in blob or tr("чипсофт") in blob


def find_chipsoft_j2534_dll() -> J2534DllInfo | None:
    for info in discover_j2534_dlls():
        if is_chipsoft_info(info):
            return info
    return None


_UNSET = object()


def pick_j2534_dll(
    dll_path: str | None = None,
    *,
    dlls: object = _UNSET,
    chipsoft: object = _UNSET,
    exists=os.path.exists,
) -> str:
    """Choose a J2534 DLL: explicit path → CHIPSOFT → single installed DLL."""
    if dll_path:
        if not exists(dll_path):
            raise TransportError(tr(f"J2534 DLL не найдена: {dll_path}"))
        return os.path.abspath(dll_path)
    if dlls is _UNSET:
        dlls = discover_j2534_dlls()
    if chipsoft is _UNSET:
        chipsoft = find_chipsoft_j2534_dll()
    if chipsoft is not None and exists(chipsoft.library):  # type: ignore[union-attr]
        return chipsoft.library  # type: ignore[union-attr]
    usable = [x for x in dlls if exists(x.library)]  # type: ignore[union-attr]
    if len(usable) == 1:
        return usable[0].library
    if usable:
        listing = "\n  ".join(x.label() for x in usable)
        raise TransportError(
            tr("Найдено несколько J2534 DLL — выберите адаптер в GUI или укажите --dll:\n  ") + listing
        )
    raise TransportError(
        tr("J2534 DLL не найдена. Установите драйвер CHIPSOFT J2534 или другой J2534-1 адаптер "
        "(например, Tactrix OpenPort, Scanmatik) и укажите DLL в GUI или через --dll путь_к_dll; "
        "также можно использовать нативный USB-режим CHIPSOFT (--transport native).")
    )


class J2534DllDevice:
    """J2534 PassThru device exposing the same subset as ChipSoftDevice."""

    def __init__(self, dll_path: str | None = None, *, device_name: str | None = None) -> None:
        self._dll_path = self._resolve_dll(dll_path)
        self.is_chipsoft = is_chipsoft_path(self._dll_path)
        self.label = self._dll_path
        self.model = "J2534"
        self.info = ""
        try:
            lib = ctypes.WinDLL(self._dll_path) if sys.platform == "win32" else ctypes.CDLL(self._dll_path)
        except OSError as exc:
            raise TransportError(tr(f"Не удалось загрузить J2534 DLL {self._dll_path}: {exc}")) from exc
        self._lib = lib
        try:
            self._bind(lib)
        except AttributeError as exc:
            raise TransportError(
                tr(f"{self._dll_path}: не J2534-1 DLL или неполная реализация PassThru API ({exc})")
            ) from exc
        self._device_id = c_ulong(0)
        name_arg = device_name.encode() if device_name else None
        ret = lib.PassThruOpen(ctypes.c_char_p(name_arg) if name_arg else None, ctypes.byref(self._device_id))
        if ret != J2534_NOERROR:
            raise self._error("PassThruOpen", ret)
        self._channels: dict[int, int] = {}  # channel_id -> protocol_id
        self._closed = False
        self.info = self._read_version()
        self._dll_version = self.info
        if not self.is_chipsoft:
            log.warning(
                tr("Выбран сторонний J2534 DLL %s — на MT35E не проверялся, использование на свой страх и риск "
                "(приоритетный адаптер — CHIPSOFT J2534 Pro)."),
                self._dll_path,
            )

    @staticmethod
    def _resolve_dll(dll_path: str | None) -> str:
        return pick_j2534_dll(dll_path)

    @staticmethod
    def _bind(lib: object) -> None:
        UL = c_ulong
        P = ctypes.POINTER
        def set_(name: str, argtypes: list, restype=ctypes.c_long) -> None:
            fn = getattr(lib, name)
            fn.argtypes = argtypes
            fn.restype = restype

        set_("PassThruOpen", [ctypes.c_void_p, P(UL)])
        set_("PassThruClose", [UL])
        set_("PassThruConnect", [UL, UL, UL, UL, P(UL)])
        set_("PassThruDisconnect", [UL])
        set_("PassThruReadMsgs", [UL, P(PASSTHRU_MSG), P(UL), UL])
        set_("PassThruWriteMsgs", [UL, P(PASSTHRU_MSG), P(UL), UL])
        set_("PassThruStartMsgFilter", [UL, UL, P(PASSTHRU_MSG), P(PASSTHRU_MSG), P(PASSTHRU_MSG), P(UL)])
        set_("PassThruIoctl", [UL, UL, ctypes.c_void_p, ctypes.c_void_p])
        set_("PassThruGetLastError", [ctypes.c_char_p])
        set_("PassThruReadVersion", [UL, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p])
        if hasattr(lib, "PassThruSetProgrammingVoltage"):
            set_("PassThruSetProgrammingVoltage", [UL, UL, UL])

    def _last_error(self) -> str:
        try:
            buf = ctypes.create_string_buffer(256)
            self._lib.PassThruGetLastError(buf)
            return buf.value.decode("utf-8", "replace")
        except Exception:
            return ""

    def _error(self, context: str, ret: int) -> J2534Error:
        return J2534Error(int(ret), context, self._last_error())

    def _read_version(self) -> str:
        try:
            fw = ctypes.create_string_buffer(80)
            dllv = ctypes.create_string_buffer(80)
            api = ctypes.create_string_buffer(80)
            ret = self._lib.PassThruReadVersion(self._device_id, fw, dllv, api)
            if ret == J2534_NOERROR:
                return (
                    f"J2534 DLL {os.path.basename(self._dll_path)} "
                    f"v{dllv.value.decode(errors='replace')} / API {api.value.decode(errors='replace')} / "
                    f"FW {fw.value.decode(errors='replace')}"
                )
        except Exception:
            pass
        return f"J2534 DLL {os.path.basename(self._dll_path)}"

    # -- info --------------------------------------------------------------
    def summary(self) -> str:
        return self.info or f"J2534 DLL {os.path.basename(self._dll_path)}"

    def firmware_version(self) -> str | None:
        text = self.info
        if "FW " in text:
            return text.rsplit("FW ", 1)[1].strip() or None
        return None

    def serial_number(self) -> bytes:
        raise TransportError(tr("J2534 API не предоставляет серийный номер адаптера"))

    def battery_mv(self) -> int:
        value = c_ulong(0)
        ret = self._lib.PassThruIoctl(self._device_id, IOCTL_READ_VBATT, None, ctypes.byref(value))
        if ret != J2534_NOERROR and self._channels:
            ch = next(iter(self._channels))
            ret = self._lib.PassThruIoctl(ch, IOCTL_READ_VBATT, None, ctypes.byref(value))
        if ret != J2534_NOERROR:
            raise self._error("READ_VBATT", ret)
        return int(value.value)

    # -- channels ----------------------------------------------------------
    def _protocol(self, channel: int) -> int:
        try:
            return self._channels[channel]
        except KeyError:
            raise TransportError(tr(f"J2534: неизвестный канал {channel}")) from None

    def connect(self, protocol: int, flags: int, baud: int) -> int:
        ch = c_ulong(0)
        ret = self._lib.PassThruConnect(self._device_id, protocol, flags, baud, ctypes.byref(ch))
        if ret != J2534_NOERROR:
            raise self._error(f"PassThruConnect(protocol={protocol:#x}, flags={flags:#x}, baud={baud})", ret)
        self._channels[int(ch.value)] = protocol
        return int(ch.value)

    def disconnect(self, channel: int) -> None:
        self._protocol(channel)
        ret = self._lib.PassThruDisconnect(channel)
        self._channels.pop(channel, None)
        if ret != J2534_NOERROR:
            raise self._error("PassThruDisconnect", ret)

    def set_config(self, channel: int, params: Iterable[tuple[int, int]]) -> None:
        self._protocol(channel)
        items = list(params)
        arr = (SCONFIG * len(items))(*[SCONFIG(Parameter=p, Value=v) for p, v in items])
        clist = SCONFIG_LIST(NumOfConfig=len(items), ConfigPtr=arr)
        ret = self._lib.PassThruIoctl(channel, IOCTL_SET_CONFIG, ctypes.byref(clist), None)
        if ret != J2534_NOERROR:
            raise self._error("SET_CONFIG", ret)

    def get_config(self, channel: int, param: int) -> int:
        self._protocol(channel)
        in_arr = (SCONFIG * 1)(SCONFIG(Parameter=param, Value=0))
        in_list = SCONFIG_LIST(NumOfConfig=1, ConfigPtr=in_arr)
        out_arr = (SCONFIG * 1)(SCONFIG(Parameter=param, Value=0))
        out_list = SCONFIG_LIST(NumOfConfig=1, ConfigPtr=out_arr)
        ret = self._lib.PassThruIoctl(
            channel, IOCTL_GET_CONFIG, ctypes.byref(in_list), ctypes.byref(out_list)
        )
        if ret != J2534_NOERROR:
            raise self._error("GET_CONFIG", ret)
        return int(out_arr[0].Value)

    # -- messages ----------------------------------------------------------
    def write(self, channel: int, message: Message | bytes, timeout_ms: int = 1000) -> None:
        protocol = self._protocol(channel)
        if isinstance(message, Message):
            data, tx_flags = bytes(message.data), message.tx_flags
        else:
            data, tx_flags = bytes(message), 0
        msg = PASSTHRU_MSG()
        msg.ProtocolID = protocol
        msg.TxFlags = tx_flags
        msg.DataSize = len(data)
        if not data or len(data) > DATA_SIZE:
            raise TransportError(tr("J2534: неверная длина сообщения"), code=J2534_ERR_INVALID_MSG)
        for i, b in enumerate(data):
            msg.Data[i] = b
        count = c_ulong(1)
        ret = self._lib.PassThruWriteMsgs(channel, ctypes.byref(msg), ctypes.byref(count), max(0, int(timeout_ms)))
        if ret != J2534_NOERROR:
            raise self._error("PassThruWriteMsgs", ret)
        if count.value < 1:
            raise J2534Error(J2534_ERR_TIMEOUT, "PassThruWriteMsgs", tr("сообщение не отправлено"))

    def read(self, channel: int, max_msgs: int = 1, timeout_ms: int = 1000) -> list[Message]:
        protocol = self._protocol(channel)
        n = max(1, min(int(max_msgs), 64))
        arr = (PASSTHRU_MSG * n)()
        count = c_ulong(n)
        ret = self._lib.PassThruReadMsgs(channel, arr, ctypes.byref(count), max(0, int(timeout_ms)))
        if ret in (J2534_ERR_BUFFER_EMPTY, J2534_ERR_TIMEOUT):
            return []
        if ret != J2534_NOERROR:
            raise self._error("PassThruReadMsgs", ret)
        out: list[Message] = []
        for i in range(min(int(count.value), n)):
            m = arr[i]
            size = int(m.DataSize)
            data = bytes(m.Data[j] for j in range(min(size, DATA_SIZE)))
            out.append(
                Message(
                    protocol=int(m.ProtocolID) or protocol,
                    data=data,
                    tx_flags=0,
                    rx_status=int(m.RxStatus),
                    timestamp_ms=int(m.Timestamp) // 1000,
                )
            )
        return out

    def clear_rx(self, channel: int) -> None:
        self._protocol(channel)
        ret = self._lib.PassThruIoctl(channel, IOCTL_CLEAR_RX_BUFFER, None, None)
        if ret != J2534_NOERROR:
            raise self._error("CLEAR_RX_BUFFER", ret)

    def clear_tx(self, channel: int) -> None:
        self._protocol(channel)
        ret = self._lib.PassThruIoctl(channel, IOCTL_CLEAR_TX_BUFFER, None, None)
        if ret != J2534_NOERROR:
            raise self._error("CLEAR_TX_BUFFER", ret)

    # -- filters -----------------------------------------------------------
    @staticmethod
    def _zero_msg(protocol: int, size: int, tx_flags: int = 0) -> PASSTHRU_MSG:
        msg = PASSTHRU_MSG()
        msg.ProtocolID = protocol
        msg.TxFlags = tx_flags
        msg.DataSize = size
        return msg

    def pass_all(self, channel: int) -> int:
        protocol = self._protocol(channel)
        last_ret = J2534_ERR_FAILED
        for size in (4, 1):
            mask = self._zero_msg(protocol, size)
            pattern = self._zero_msg(protocol, size)
            fid = c_ulong(0)
            ret = self._lib.PassThruStartMsgFilter(
                channel, c.FILTER_PASS, ctypes.byref(mask), ctypes.byref(pattern), None, ctypes.byref(fid)
            )
            if ret == J2534_NOERROR:
                return int(fid.value)
            last_ret = ret
        raise self._error("PassThruStartMsgFilter(PASS_ALL)", last_ret)

    # -- initialisation ----------------------------------------------------
    def fast_init(self, channel: int, request: bytes | Message, timeout_ms: int | None = None) -> Message:
        protocol = self._protocol(channel)
        data = bytes(request.data) if isinstance(request, Message) else bytes(request)
        in_msg = PASSTHRU_MSG()
        in_msg.ProtocolID = protocol
        in_msg.TxFlags = 0
        in_msg.DataSize = len(data)
        for i, b in enumerate(data):
            in_msg.Data[i] = b
        out_msg = PASSTHRU_MSG()
        ret = self._lib.PassThruIoctl(
            channel, IOCTL_FAST_INIT, ctypes.byref(in_msg), ctypes.byref(out_msg)
        )
        if ret != J2534_NOERROR:
            raise self._error("FAST_INIT", ret)
        size = int(out_msg.DataSize)
        if size == 0:
            raise J2534Error(J2534_ERR_TIMEOUT, "FAST_INIT", "no response from ECU")
        return Message(
            protocol=int(out_msg.ProtocolID) or protocol,
            data=bytes(out_msg.Data[i] for i in range(min(size, DATA_SIZE))),
            rx_status=int(out_msg.RxStatus),
            timestamp_ms=int(out_msg.Timestamp) // 1000,
        )

    def five_baud_init(self, channel: int, address: int = 0x33, timeout_ms: int = 6000) -> bytes:
        self._protocol(channel)
        addr_buf = (ctypes.c_ubyte * 1)(address & 0xFF)
        key_buf = (ctypes.c_ubyte * 3)()
        in_arr = SBYTE_ARRAY(NumOfBytes=1, BytePtr=addr_buf)
        out_arr = SBYTE_ARRAY(NumOfBytes=3, BytePtr=key_buf)
        ret = self._lib.PassThruIoctl(channel, IOCTL_FIVE_BAUD_INIT, ctypes.byref(in_arr), ctypes.byref(out_arr))
        if ret != J2534_NOERROR:
            raise self._error("FIVE_BAUD_INIT", ret)
        n = min(int(out_arr.NumOfBytes), 3)
        if n == 0:
            raise J2534Error(J2534_ERR_TIMEOUT, "FIVE_BAUD_INIT", "no response from ECU")
        return bytes(key_buf[:n])

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for ch in list(self._channels):
            try:
                self._lib.PassThruDisconnect(ch)
            except Exception:
                pass
        self._channels.clear()
        try:
            self._lib.PassThruClose(self._device_id)
        except Exception:
            pass

    def __enter__(self) -> "J2534DllDevice":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
