"""Connection helpers: open the adapter, connect K-line and start KWP2000."""

from __future__ import annotations
from .i18n import tr

import logging
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import constants as c
from .chipsoft import ChipSoftDevice
from .j2534 import J2534DllDevice, find_chipsoft_j2534_dll
from .kwp import KwpClient, NoResponseError
from .mt35e import MT35E_KLINE_BAUD, MT35E_SOURCE, MT35E_TARGET, FlashError
from .sim import SimulatedMT35EEcu, VirtualChipSoftAdapter, simulated_port_with_ecu
from .transport import SerialBytePort, TransportError, pick_port

log = logging.getLogger("mt35e.session")


DEFAULT_KEEPALIVE_INTERVAL_S = 1.5
DEFAULT_KEEPALIVE_TIMEOUT_MS = 1000


@dataclass
class EcuSession:
    device: Any
    client: KwpClient
    channel: int
    port_name: str
    simulated: bool = False
    adapter: object | None = None
    keepalive_interval_s: float = DEFAULT_KEEPALIVE_INTERVAL_S
    keepalive_timeout_ms: int = DEFAULT_KEEPALIVE_TIMEOUT_MS
    _keepalive_stop: threading.Event = field(
        default_factory=threading.Event, init=False, repr=False
    )
    _keepalive_thread: threading.Thread | None = field(default=None, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)
    _keepalive_allowed: threading.Event = field(
        default_factory=threading.Event, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self._keepalive_allowed.set()
        if self.keepalive_interval_s and self.keepalive_interval_s > 0:
            self._keepalive_thread = threading.Thread(
                target=self._keepalive_loop,
                name="mt35e-keepalive",
                daemon=True,
            )
            self._keepalive_thread.start()

    def _keepalive_loop(self) -> None:
        """Send TesterPresent (3E) while idle so the ECU does not drop the session (S2)."""
        interval = self.keepalive_interval_s
        client = self.client
        while not self._keepalive_stop.wait(interval):
            if self._closed or not client.comm_active or not self._keepalive_allowed.is_set():
                continue
            lock = client.io_lock
            if not lock.acquire(blocking=False):
                continue  # a request is in flight — it already keeps the session alive
            try:
                if self._closed or not client.comm_active or not self._keepalive_allowed.is_set():
                    continue
                if client.idle_seconds < interval * 0.8:
                    continue
                resp = client.send_raw(b"\x3e", timeout_ms=self.keepalive_timeout_ms)
                if resp is None:
                    log.warning(
                        tr("TesterPresent (keepalive): ЭБУ не ответил — связь потеряна; "
                        "следующий запрос заново откроет сессию (StartCommunication 81)")
                    )
                    client.comm_active = False
                elif resp[:1] != b"\x7e":
                    log.warning(
                        tr("TesterPresent (keepalive): неожиданный ответ %s — сессия будет переоткрыта"),
                        resp.hex(" ").upper(),
                    )
                    client.comm_active = False
                else:
                    log.debug("TesterPresent (keepalive): OK")
            except Exception as exc:  # noqa: BLE001
                log.debug(tr("TesterPresent (keepalive): ошибка %s"), exc)
            finally:
                lock.release()

    def suspend_keepalive(self) -> None:
        """Disable background TesterPresent (3E) for programming/backup/read."""
        self._keepalive_allowed.clear()

    def resume_keepalive(self) -> None:
        self._keepalive_allowed.set()

    @contextmanager
    def keepalive_suspended(self) -> Iterator[None]:
        self.suspend_keepalive()
        try:
            yield
        finally:
            self.resume_keepalive()

    def close(self) -> None:
        self._closed = True
        self._keepalive_stop.set()
        thread = self._keepalive_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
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
    keepalive_interval_s: float = DEFAULT_KEEPALIVE_INTERVAL_S,
    auto_recover: bool | None = None,
) -> EcuSession:
    flags = c.ISO9141_K_LINE_ONLY if k_line_only else 0
    channel = device.connect(c.PROTO_ISO14230, flags, baud)
    try:
        # P1_MAX = 40 (0.5 ms units -> 20 ms between response bytes).
        try:
            device.set_config(channel, [(c.CFG_P1_MAX, p1_max)])
        except Exception as exc:  # noqa: BLE001
            log.warning(tr("Не удалось применить P1_MAX=%d: %s"), p1_max, exc)
        device.pass_all(channel)
        client = KwpClient(device, channel, target=target, source=source, timeout_ms=request_timeout_ms)
        if auto_recover is None:
            auto_recover = init != "none"
        client.auto_recover = auto_recover
        client.recover_timeout_ms = init_timeout_ms
        client.start_communication(init, five_baud_address=five_baud_address, timeout_ms=init_timeout_ms)
        return EcuSession(
            device=device,
            client=client,
            channel=channel,
            port_name="",
            keepalive_interval_s=keepalive_interval_s,
        )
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
        return 0, tr(f"не удалось измерить напряжение: {exc}")
    if mv < 500:
        return mv, tr("напряжение на OBD pin 16 почти нулевое — адаптер питается только от USB?")
    if mv < 11_000:
        return mv, tr(f"низкое напряжение {mv / 1000:.2f} В — зарядите АКБ/включите зажигание")
    if mv > 15_000:
        return mv, tr(f"высокое напряжение {mv / 1000:.2f} В — проверьте питание")
    return mv, None


def ensure_flash_voltage(
    device: Any,
    *,
    allow_low: bool = False,
    min_mv: int = 10_500,
) -> tuple[int, str | None]:
    """Return (mv, warning) or raise FlashError if voltage is unsafe/unknown.

    Unlike the older ``if mv and mv < 10500`` checks, an unmeasurable voltage
    (``mv <= 0``) is always treated as a blocker: real flashing must not start
    without a confirmed supply voltage.  ``allow_low`` only waives a measured
    low value (CLI ``--allow-low-voltage``), never an unknown voltage.
    """
    mv, warn = check_battery(device)
    if mv <= 0:
        detail = f": {warn}" if warn else ""
        raise FlashError(tr(f"не удалось измерить напряжение{detail} — запись отменена"))
    if mv < min_mv and not allow_low:
        raise FlashError(
            tr(f"напряжение {mv / 1000.0:.2f} В ниже {min_mv / 1000.0:.1f} В — запись отменена")
        )
    return mv, warn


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
    keepalive_interval_s: float = DEFAULT_KEEPALIVE_INTERVAL_S,
    auto_recover: bool | None = None,
) -> EcuSession:
    """Open a real CHIPSOFT adapter over USB CDC and start KWP2000 on K-line."""
    port_name = pick_port(port)
    log.info(tr("Открываю CHIPSOFT адаптер на %s ..."), port_name)
    byte_port = SerialBytePort(port_name, baudrate=serial_baud)
    try:
        device = ChipSoftDevice(byte_port, check_firmware=check_firmware, label=port_name)
    except Exception:
        try:
            byte_port.close()
        except Exception:
            pass
        raise
    log.info(tr("Адаптер: %s"), device.summary())
    mv, warn = check_battery(device)
    if mv:
        log.info(tr("Напряжение на OBD pin 16: %.2f В"), mv / 1000.0)
    if warn:
        log.warning(tr("Внимание: %s"), warn)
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
            keepalive_interval_s=keepalive_interval_s,
            auto_recover=auto_recover,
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
    keepalive_interval_s: float = DEFAULT_KEEPALIVE_INTERVAL_S,
    auto_recover: bool | None = None,
) -> EcuSession:
    """Open a CHIPSOFT (or compatible) J2534 DLL on Windows and start KWP2000."""
    log.info(tr("Открываю J2534 DLL ..."))
    device = J2534DllDevice(dll_path)
    log.info(tr("Адаптер: %s"), device.summary())
    mv, warn = check_battery(device)
    if mv:
        log.info(tr("Напряжение на OBD pin 16: %.2f В"), mv / 1000.0)
    if warn:
        log.warning(tr("Внимание: %s"), warn)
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
            keepalive_interval_s=keepalive_interval_s,
            auto_recover=auto_recover,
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
    keepalive_interval_s: float = DEFAULT_KEEPALIVE_INTERVAL_S,
    auto_recover: bool | None = None,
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
        keepalive_interval_s=keepalive_interval_s,
        auto_recover=auto_recover,
    )
    session.port_name = "sim"
    session.simulated = True
    session.adapter = adapter
    return session
