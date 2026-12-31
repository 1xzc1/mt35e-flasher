"""Connection helpers: open the adapter, connect K-line and start KWP2000."""

from __future__ import annotations

import logging
import sys
import time
from dataclasses import dataclass
from typing import Any

from . import constants as c
from .chipsoft import ChipSoftDevice
from .j2534 import J2534DllDevice, find_chipsoft_j2534_dll
from .kwp import KwpClient, NoResponseError
from .mt35e import MT35E_KLINE_BAUD, MT35E_SOURCE, MT35E_TARGET
from .sim import SimulatedMT35EEcu, VirtualChipSoftAdapter, simulated_port_with_ecu
from .transport import SerialBytePort, TransportError, pick_port

log = logging.getLogger("mt35e.session")


@dataclass
class EcuSession:
    device: Any
    client: KwpClient
    channel: int
    port_name: str
    simulated: bool = False
    adapter: object | None = None

    def close(self) -> None:
        try:
            self.device.disconnect(self.channel)
        except Exception:
            pass
        try:
            self.device.close()
        except Exception:
            pass

    def __enter__(self) -> "EcuSession":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def resolve_transport(transport: str = "auto", dll_path: str | None = None) -> str:
    """Pick a transport: J2534 DLL on Windows when available, native USB otherwise."""
    if transport == "j2534":
        return "j2534"
    if transport == "native":
        return "native"
    if sys.platform == "win32":
        if dll_path:
            return "j2534"
        try:
            if find_chipsoft_j2534_dll() is not None:
                return "j2534"
        except Exception:
            pass
    return "native"


def _prepare_klink_channel(
    device: Any,
    *,
    baud: int = MT35E_KLINE_BAUD,
    k_line_only: bool = True,
    target: int = MT35E_TARGET,
    source: int = MT35E_SOURCE,
    init: str = "fast",
    five_baud_address: int = 0x33,
    init_timeout_ms: int = 6000,
    request_timeout_ms: int = 1500,
    p1_max: int = 40,
) -> EcuSession:
    flags = c.ISO9141_K_LINE_ONLY if k_line_only else 0
    channel = device.connect(c.PROTO_ISO14230, flags, baud)
    try:
        # P1_MAX = 40 (0.5 ms units -> 20 ms between response bytes).
        try:
            device.set_config(channel, [(c.CFG_P1_MAX, p1_max)])
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось применить P1_MAX=%d: %s", p1_max, exc)
        device.pass_all(channel)
        client = KwpClient(device, channel, target=target, source=source, timeout_ms=request_timeout_ms)
        client.start_communication(init, five_baud_address=five_baud_address, timeout_ms=init_timeout_ms)
        return EcuSession(device=device, client=client, channel=channel, port_name="")
    except Exception:
        try:
            device.disconnect(channel)
        except Exception:
            pass
        raise


def check_battery(device: ChipSoftDevice) -> tuple[int, str | None]:
    """Return (millivolts, warning or None)."""
    try:
        mv = device.battery_mv()
    except Exception as exc:  # noqa: BLE001
        return 0, f"не удалось измерить напряжение: {exc}"
    if mv < 500:
        return mv, "напряжение на OBD pin 16 почти нулевое — адаптер питается только от USB?"
    if mv < 11_000:
        return mv, f"низкое напряжение {mv / 1000:.2f} В — зарядите АКБ/включите зажигание"
    if mv > 15_000:
        return mv, f"высокое напряжение {mv / 1000:.2f} В — проверьте питание"
    return mv, None


def open_native(
    port: str | None = None,
    *,
    baud: int = MT35E_KLINE_BAUD,
    k_line_only: bool = True,
    target: int = MT35E_TARGET,
    source: int = MT35E_SOURCE,
    init: str = "fast",
    five_baud_address: int = 0x33,
    init_timeout_ms: int = 6000,
    request_timeout_ms: int = 1500,
    serial_baud: int = 115_200,
    check_firmware: bool = True,
    p1_max: int = 40,
) -> EcuSession:
    """Open a real CHIPSOFT adapter over USB CDC and start KWP2000 on K-line."""
    port_name = pick_port(port)
    log.info("Открываю CHIPSOFT адаптер на %s ...", port_name)
    byte_port = SerialBytePort(port_name, baudrate=serial_baud)
    try:
        device = ChipSoftDevice(byte_port, check_firmware=check_firmware, label=port_name)
    except Exception:
        try:
            byte_port.close()
        except Exception:
            pass
        raise
    log.info("Адаптер: %s", device.summary())
    mv, warn = check_battery(device)
    if mv:
        log.info("Напряжение на OBD pin 16: %.2f В", mv / 1000.0)
    if warn:
        log.warning("Внимание: %s", warn)
    try:
        session = _prepare_klink_channel(
            device,
            baud=baud,
            k_line_only=k_line_only,
            target=target,
            source=source,
            init=init,
            five_baud_address=five_baud_address,
            init_timeout_ms=init_timeout_ms,
            request_timeout_ms=request_timeout_ms,
            p1_max=p1_max,
        )
        session.port_name = port_name
        return session
    except Exception:
        try:
            device.close()
        except Exception:
            pass
        raise


def open_j2534(
    dll_path: str | None = None,
    *,
    baud: int = MT35E_KLINE_BAUD,
    k_line_only: bool = True,
    target: int = MT35E_TARGET,
    source: int = MT35E_SOURCE,
    init: str = "fast",
    five_baud_address: int = 0x33,
    init_timeout_ms: int = 6000,
    request_timeout_ms: int = 1500,
    p1_max: int = 40,
) -> EcuSession:
    """Open a CHIPSOFT (or compatible) J2534 DLL on Windows and start KWP2000."""
    log.info("Открываю J2534 DLL ...")
    device = J2534DllDevice(dll_path)
    log.info("Адаптер: %s", device.summary())
    mv, warn = check_battery(device)
    if mv:
        log.info("Напряжение на OBD pin 16: %.2f В", mv / 1000.0)
    if warn:
        log.warning("Внимание: %s", warn)
    try:
        session = _prepare_klink_channel(
            device,
            baud=baud,
            k_line_only=k_line_only,
            target=target,
            source=source,
            init=init,
            five_baud_address=five_baud_address,
            init_timeout_ms=init_timeout_ms,
            request_timeout_ms=request_timeout_ms,
            p1_max=p1_max,
        )
        session.port_name = getattr(device, "_dll_path", str(dll_path or "J2534 DLL"))
        return session
    except Exception:
        try:
            device.close()
        except Exception:
            pass
        raise


def open_sim(
    *,
    init: str = "fast",
    five_baud_address: int = 0x33,
    request_timeout_ms: int = 1500,
    p1_max: int = 40,
    ecu: SimulatedMT35EEcu | None = None,
    battery_mv: int = 13800,
) -> EcuSession:
    """Open the built-in simulator (no hardware, no pyserial required)."""
    port, adapter = simulated_port_with_ecu(ecu or SimulatedMT35EEcu(), battery_mv=battery_mv)
    device = ChipSoftDevice(port, label="sim")
    session = _prepare_klink_channel(
        device,
        baud=MT35E_KLINE_BAUD,
        k_line_only=True,
        target=MT35E_TARGET,
        source=MT35E_SOURCE,
        init=init,
        five_baud_address=five_baud_address,
        init_timeout_ms=3000,
        request_timeout_ms=request_timeout_ms,
        p1_max=p1_max,
    )
    session.port_name = "sim"
    session.simulated = True
    session.adapter = adapter
    return session
