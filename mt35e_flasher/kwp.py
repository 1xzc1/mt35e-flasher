"""KWP2000 (ISO 14230-3) client carried over K-line via a CHIPSOFT adapter."""

from __future__ import annotations
from .i18n import tr

import logging
import threading
import time
from dataclasses import dataclass
from typing import Iterable, Sequence

from . import constants as c
from .chipsoft import ChipSoftDevice
from .kline import decode_kline, encode_kline
from .transport import Message, TransportError

log = logging.getLogger("mt35e.kwp")

# Negative response codes (ISO 14230-3 / KWP2000, plus common UDS aliases).
NRC_DESCRIPTIONS: dict[int, str] = {
    0x10: "generalReject",
    0x11: "serviceNotSupported",
    0x12: "subFunctionNotSupported-invalidFormat",
    0x13: "incorrectMessageLengthOrInvalidFormat",
    0x14: "responseTooLong",
    0x20: "busyRepeatRequest?",
    0x21: "busyRepeatRequest",
    0x22: "conditionsNotCorrect or requestSequenceError",
    0x23: "routineNotComplete",
    0x24: "uploadDownloadNotAccepted",
    0x25: "transferDataNotAccepted / responsePending?",
    0x26: "requestOutOfRange?",
    0x31: "requestOutOfRange",
    0x33: "securityAccessDenied",
    0x35: "invalidKey",
    0x36: "exceedNumberOfAttempts",
    0x37: "requiredTimeDelayNotExpired",
    0x40: "downloadNotAccepted",
    0x41: "improperDownloadType",
    0x42: "cantDownloadToSpecifiedAddress",
    0x43: "cantDownloadNumberOfBytesRequested",
    0x50: "uploadNotAccepted",
    0x51: "improperUploadType",
    0x52: "cantUploadFromSpecifiedAddress",
    0x53: "cantUploadNumberOfBytesRequested",
    0x71: "transferSuspended",
    0x72: "transferAborted",
    0x74: "illegalAddressInBlockTransfer",
    0x75: "illegalByteCountInBlockTransfer",
    0x76: "illegalBlockTransferType",
    0x77: "blockTransferDataChecksumError",
    0x78: "requestCorrectlyReceived-ResponsePending",
    0x79: "incorrectByteCountDuringBlockTransfer",
    0x7F: "serviceNotSupportedInActiveDiagnosticSession",
    0x80: "serviceNotSupportedInActiveDiagnosticSession",
    0x81: "rpmTooHigh",
    0x82: "rpmTooLow",
    0x83: "engineIsRunning",
    0x84: "engineIsNotRunning",
    0x85: "engineRunTimeTooLow",
    0x86: "temperatureTooHigh",
    0x87: "temperatureTooLow",
    0x88: "vehicleSpeedTooHigh",
    0x89: "vehicleSpeedTooLow",
    0x8A: "throttleOrPedalTooHigh",
    0x8B: "throttleOrPedalTooLow",
    0x8C: "transmissionRangeNotInNeutral",
    0x8D: "transmissionRangeNotInGear",
    0x8F: "brakeSwitchNotClosed",
    0x90: "shifterLeverNotInPark",
    0x91: "torqueConverterClutchLocked",
    0x92: "voltageTooHigh",
    0x93: "voltageTooLow",
    0x94: "resourceTemporarilyNotAvailable",
}


class KwpError(TransportError):
    """Base class for KWP2000 errors."""


class NoResponseError(KwpError):
    def __init__(self, request: bytes, timeout_ms: int) -> None:
        sid = request[0] if request else 0
        super().__init__(
            tr(f"ЭБУ не ответил на запрос {sid:#04x} за {timeout_ms} мс"),
            status=c.STATUS_NO_REPLY,
        )


class NegativeResponseError(KwpError):
    def __init__(self, sid: int, nrc: int, raw: bytes = b"") -> None:
        self.sid = sid
        self.nrc = nrc
        self.raw = raw
        name = NRC_DESCRIPTIONS.get(nrc, "unknownNRC")
        super().__init__(tr(f"ЭБУ отклонил запрос {sid:#04x}: NRC {nrc:#04x} ({name})"))


class KwpProtocolError(KwpError):
    def __init__(self, message: str, raw: bytes = b"") -> None:
        self.raw = raw
        super().__init__(message)


@dataclass(frozen=True)
class Dtc:
    code: int
    status: int

    @property
    def code_text(self) -> str:
        return decode_dtc_code(self.code)

    def __str__(self) -> str:
        return f"{self.code_text} (status {self.status:#04x})"


def decode_dtc_code(code: int) -> str:
    """Convert a 16-bit OBD/KWP2000 DTC to P/C/B/U + 4 characters."""
    system = "PCBU"[(code >> 14) & 0x03]
    first_digit = (code >> 12) & 0x03
    rest = code & 0x0FFF
    return f"{system}{first_digit}{rest:03X}"


def parse_dtc_code(text: str) -> int:
    """Parse a DTC code like ``P0170`` (or ``0x0170``) into its 16-bit value."""
    s = text.strip().upper().replace(" ", "")
    if not s:
        raise ValueError(tr("пустой код DTC"))
    if s.startswith("0X"):
        try:
            code = int(s, 16)
        except ValueError as exc:
            raise ValueError(tr(f"некорректный код DTC: {text!r}")) from exc
        if not 0 <= code <= 0xFFFF:
            raise ValueError(tr(f"код DTC вне диапазона 16 бит: {text!r}"))
        return code
    if len(s) != 5 or s[0] not in "PCBU" or s[1] not in "0123":
        raise ValueError(tr(f"некорректный код DTC: {text!r} (ожидается P0170/C1234/B0001/U0100)"))
    try:
        rest = int(s[2:], 16)
    except ValueError as exc:
        raise ValueError(tr(f"некорректный код DTC: {text!r}")) from exc
    if rest > 0xFFF:
        raise ValueError(tr(f"код DTC вне диапазона: {text!r}"))
    return ("PCBU".index(s[0]) << 14) | (int(s[1]) << 12) | rest


def format_hex(data: bytes, sep: str = " ") -> str:
    return sep.join(f"{b:02X}" for b in data)


# Stand-alone diagnostic requests that are safe to repeat after the ECU has
# silently left the KWP2000 session (S2 timeout, e.g. after an idle pause).
# Programming/security/transfer services are intentionally NOT listed here:
# re-initialising the K-line in the middle of a flashing sequence would lose
# the security state and abort the transfer.
RECOVERABLE_REQUEST_SIDS = frozenset({0x10, 0x18, 0x1A, 0x21, 0x23, 0x3E})


class KwpClient:
    """KWP2000 client on an already connected K-line channel."""

    def __init__(
        self,
        device: ChipSoftDevice,
        channel: int,
        *,
        target: int = 0x11,
        source: int = 0xF1,
        timeout_ms: int = 1500,
    ) -> None:
        self.device = device
        self.channel = channel
        self.target = target
        self.source = source
        self.timeout_ms = timeout_ms
        self.initialized = False
        self.last_key_bytes: bytes | None = None
        # GM SPS/Tech2 always sends requests with format byte 0x80 followed by
        # a separate length byte.  Programming routines enable this flag.
        self.long_format = False
        # Serialises all K-line traffic (keepalive thread + UI/CLI requests).
        self._io_lock = threading.RLock()
        self._last_activity = time.monotonic()
        self._recovering = False
        # When True (normal diagnostic session), a lost/expired session is
        # transparently re-opened with StartCommunication (81) and the safe
        # diagnostic request is retried once.  Programming disables this.
        self.auto_recover = False
        self.recover_timeout_ms = 6000
        # Client-side knowledge whether a diagnostic session is believed open.
        # 82 (StopCommunication) and 11 01 (ECU reset) close it; 81/10 open it.
        self.comm_active = False

    @property
    def io_lock(self) -> threading.RLock:
        """Lock protecting device I/O; keepalive acquires it non-blockingly."""
        return self._io_lock

    @property
    def idle_seconds(self) -> float:
        return max(0.0, time.monotonic() - self._last_activity)

    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    # -- low-level I/O -----------------------------------------------------
    def _decode_message(self, msg: Message) -> bytes | None:
        # Ignore loopback/echo, TX indications and empty status events
        # (the native adapter emits a zero-length message before the reply).
        if not msg.data or msg.rx_status & (c.RX_TX_MSG_TYPE | c.RX_TX_INDICATION):
            log.debug("RX empty/echo ignored: status=%#x data=%s", msg.rx_status, format_hex(msg.data))
            return None
        parsed = decode_kline(msg.data)
        if parsed is None:
            log.warning(tr("Некорректный K-line кадр от адаптера: %s"), format_hex(msg.data))
            return None
        _fmt, target, source, payload = parsed
        log.info("RX  [t=%#04x s=%#04x] %s", target, source, format_hex(payload))
        return payload

    def _read_payload(self, timeout_ms: int) -> bytes | None:
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return None
            # Ask for one message at a time so a response is returned
            # immediately instead of waiting for a full batch.
            msgs = self.device.read(self.channel, 1, max(1, remaining_ms))
            for msg in msgs:
                payload = self._decode_message(msg)
                if payload:
                    return payload

    def clear_buffers(self) -> None:
        """Drop stale adapter RX bytes (safe no-op if the driver does not support it)."""
        with self._io_lock:
            try:
                self.device.clear_rx(self.channel)
            except Exception:  # noqa: BLE001
                pass

    def send_raw(
        self,
        payload: bytes,
        *,
        timeout_ms: int | None = None,
        expect_response: bool = True,
        clear_rx: bool = True,
    ) -> bytes | None:
        """Send one KWP2000 request and return the raw response payload."""
        with self._io_lock:
            timeout = self.timeout_ms if timeout_ms is None else timeout_ms
            data = encode_kline(payload, self.target, self.source, force_long=self.long_format)
            log.info("TX  -> %s", format_hex(payload))
            self._touch()
            try:
                if clear_rx:
                    try:
                        self.device.clear_rx(self.channel)
                    except Exception:
                        pass
                self.device.write(self.channel, data, timeout_ms=min(timeout, 2000))
                if not expect_response:
                    return None
                return self._read_payload(timeout)
            finally:
                self._touch()

    def _raise_negative(self, resp: bytes) -> None:
        sid = resp[1] if len(resp) > 1 else 0
        nrc = resp[2] if len(resp) > 2 else 0
        name = NRC_DESCRIPTIONS.get(nrc, "unknownNRC")
        log.info("NEG [%#04x] %#04x %s", sid, nrc, name)
        raise NegativeResponseError(sid, nrc, resp)

    def _should_recover(self, payload: bytes, exc: Exception, allow_recover: bool) -> bool:
        if not allow_recover or self._recovering or not self.auto_recover:
            return False
        if not payload or payload[0] not in RECOVERABLE_REQUEST_SIDS:
            return False
        if isinstance(exc, NegativeResponseError):
            # 0x22 = conditionsNotCorrect / requestSequenceError: the ECU is
            # no longer in a diagnostic session and wants StartCommunication.
            return exc.nrc == 0x22
        return isinstance(exc, NoResponseError)

    def _request_locked(
        self, payload: bytes, *, timeout_ms: int | None, busy_retries: int
    ) -> bytes:
        timeout = self.timeout_ms if timeout_ms is None else timeout_ms
        for attempt in range(busy_retries + 1):
            resp = self.send_raw(payload, timeout_ms=timeout)
            if resp is None:
                raise NoResponseError(payload, timeout)
            pending = 0
            while resp and resp[0] == 0x7F:
                nrc = resp[2] if len(resp) > 2 else 0
                if nrc == 0x78:  # ResponsePending: wait for the real answer.
                    pending += 1
                    if pending > 12:
                        raise KwpProtocolError(tr("слишком много ответов ResponsePending"), resp)
                    log.info(tr("... ЭБУ просит подождать (NRC 0x78)"))
                    resp = self._read_payload(timeout)
                    if resp is None:
                        raise NoResponseError(payload, timeout)
                    continue
                if nrc == 0x21 and attempt < busy_retries:  # busyRepeatRequest
                    log.info(tr("... ЭБУ занят (NRC 0x21), повторяем запрос"))
                    time.sleep(0.05)
                    break
                self._raise_negative(resp)
            else:
                expected = (payload[0] + 0x40) & 0xFF
                if resp[0] != expected:
                    raise KwpProtocolError(
                        tr(f"неожиданный положительный ответ {resp[0]:#04x}, ожидался {expected:#04x}"),
                        resp,
                    )
                sid = payload[0]
                if sid == 0x82 or (sid == 0x11 and len(payload) > 1 and payload[1] == 0x01):
                    self.comm_active = False
                elif sid == 0x10:
                    self.comm_active = True
                self._touch()
                return resp
        raise KwpError(tr("не удалось выполнить запрос после повторов"))

    def request(
        self,
        payload: bytes,
        *,
        timeout_ms: int | None = None,
        busy_retries: int = 2,
        _allow_recover: bool = True,
    ) -> bytes:
        """Send a request, handle negative responses / response-pending, verify SID.

        If ``auto_recover`` is enabled and a safe diagnostic request gets no
        reply (or NRC 0x22 after an idle pause), StartCommunication (81 fast
        init) is sent again and the request is repeated once.
        """
        with self._io_lock:
            try:
                return self._request_locked(
                    payload, timeout_ms=timeout_ms, busy_retries=busy_retries
                )
            except (NoResponseError, NegativeResponseError) as exc:
                if not self._should_recover(payload, exc, _allow_recover):
                    raise
                log.warning(
                    tr("K-line: %s — переинициализация (StartCommunication 81) и повтор %s"),
                    exc,
                    format_hex(payload),
                )
                self._recovering = True
                try:
                    self.start_communication("fast", timeout_ms=self.recover_timeout_ms)
                except Exception as rec_exc:  # noqa: BLE001
                    log.warning(tr("K-line: переинициализация не удалась: %s"), rec_exc)
                    raise exc from rec_exc
                finally:
                    self._recovering = False
                return self.request(
                    payload,
                    timeout_ms=timeout_ms,
                    busy_retries=busy_retries,
                    _allow_recover=False,
                )

    # -- K-line initialisation --------------------------------------------
    def start_communication(
        self,
        method: str = "fast",
        *,
        five_baud_address: int = 0x33,
        timeout_ms: int = 6000,
    ) -> bytes:
        """Start KWP2000 communication (StartCommunication, SID 0x81)."""
        with self._io_lock:
            req = b"\x81"
            if method == "fast":
                msg_data = encode_kline(req, self.target, self.source)
                log.info("FAST INIT -> %s", format_hex(req))
                self._touch()
                try:
                    reply_msg = self.device.fast_init(self.channel, msg_data, timeout_ms)
                except TransportError as exc:
                    if exc.is_no_response():
                        raise NoResponseError(req, timeout_ms) from exc
                    raise
                finally:
                    self._touch()
                payload = self._decode_message(reply_msg)
                if payload is None:
                    raise KwpProtocolError(tr("адаптер вернул пустой/некорректный ответ на fast init"))
            elif method == "five":
                log.info("5-BAUD INIT -> addr %#04x", five_baud_address)
                self._touch()
                try:
                    keys = self.device.five_baud_init(self.channel, five_baud_address, timeout_ms)
                except TransportError as exc:
                    if exc.is_no_response():
                        raise NoResponseError(req, timeout_ms) from exc
                    raise
                finally:
                    self._touch()
                log.info("5-BAUD key bytes: %s", format_hex(keys))
                payload = self.request(req, timeout_ms=timeout_ms)
            elif method == "none":
                self.initialized = True
                self.comm_active = False
                return b""
            else:
                raise ValueError(f"unknown init method: {method!r}")

            if payload[0] == 0x7F:
                self._raise_negative(payload)
            if payload[0] != 0xC1:
                raise KwpProtocolError(
                    tr(f"StartCommunication: неожиданный ответ {format_hex(payload)}"), payload
                )
            self.last_key_bytes = payload[1:3] if len(payload) >= 3 else None
            self.initialized = True
            self.comm_active = True
            self._touch()
            return payload

    def tester_present(self) -> bytes:
        try:
            return self.request(b"\x3e")
        except NegativeResponseError as exc:
            # A few ECUs expect the UDS-style sub-function byte.
            if exc.nrc in (0x12, 0x13):
                return self.request(b"\x3e\x00")
            raise

    def stop_communication(self) -> bytes:
        return self.request(b"\x82")

    def start_diagnostic_session(self, session: int = 0x81, *, timeout_ms: int | None = None) -> bytes:
        return self.request(bytes([0x10, session & 0xFF]), timeout_ms=timeout_ms)

    def ecu_reset(self, mode: int = 0x01) -> bytes:
        return self.request(bytes([0x11, mode & 0xFF]))

    # -- identification / diagnostics -------------------------------------
    def read_identification(self, ident: int, *, timeout_ms: int | None = None) -> bytes:
        resp = self.request(bytes([0x1A, ident & 0xFF]), timeout_ms=timeout_ms)
        if len(resp) < 2:
            raise KwpProtocolError(tr("слишком короткий ответ ReadEcuIdentification"), resp)
        return resp[2:]

    def read_dtc_by_status(
        self,
        status: int = 0x02,
        group: int = 0xFF00,
        *,
        timeout_ms: int | None = None,
    ) -> list[Dtc]:
        resp = self.request(
            bytes([0x18, status & 0xFF, (group >> 8) & 0xFF, group & 0xFF]),
            timeout_ms=timeout_ms,
        )
        if len(resp) < 2:
            raise KwpProtocolError(tr("слишком короткий ответ ReadDTCByStatus"), resp)
        count = resp[1]
        body = resp[2:]
        dtcs: list[Dtc] = []
        if len(body) >= count * 3 and count > 0:
            for i in range(count):
                code = int.from_bytes(body[i * 3 : i * 3 + 2], "big")
                dtcs.append(Dtc(code=code, status=body[i * 3 + 2]))
        elif count == 0:
            dtcs = []
        else:
            raise KwpProtocolError(
                tr(f"ReadDTCByStatus: заявлено {count} кодов, но ответ {len(body)} байт"), resp
            )
        return dtcs

    def clear_dtc(self, group: int = 0xFF00) -> bytes:
        try:
            return self.request(bytes([0x14, (group >> 8) & 0xFF, group & 0xFF]))
        except NegativeResponseError as exc:
            if group != 0xFFFF and exc.nrc in (0x12, 0x13, 0x31):
                return self.request(b"\x14\xff\xff")
            raise

    def read_data_by_local_id(self, local_id: int, params: bytes = b"") -> bytes:
        lid = local_id & 0xFF
        resp = self.request(bytes([0x21, lid]) + params)
        if len(resp) < 2:
            raise KwpProtocolError(tr("слишком короткий ответ ReadDataByLocalIdentifier"), resp)
        if resp[1] != lid:
            raise KwpProtocolError(
                tr(f"ReadDataByLocalIdentifier: в ответе localId {resp[1]:#04x}, запрошен {lid:#04x}"), resp
            )
        return resp[2:]

    # -- memory / flash services ------------------------------------------
    @staticmethod
    def _pack_addr_size(address: int, size: int, alfid: int) -> bytes:
        addr_len = alfid & 0x0F
        size_len = (alfid >> 4) & 0x0F
        if not (1 <= addr_len <= 4 and 1 <= size_len <= 4):
            raise ValueError(f"invalid ALFID {alfid:#04x}")
        try:
            return address.to_bytes(addr_len, "big") + size.to_bytes(size_len, "big")
        except OverflowError as exc:
            raise ValueError(
                f"address {address:#x} or size {size:#x} does not fit ALFID {alfid:#04x}"
            ) from exc

    def read_memory_by_address(
        self, address: int, size: int, *, alfid: int = 0x44, timeout_ms: int | None = None
    ) -> bytes:
        """ReadMemoryByAddress (0x23) -> positive 0x63 + data."""
        req = b"\x23" + bytes([alfid]) + self._pack_addr_size(address, size, alfid)
        resp = self.request(req, timeout_ms=timeout_ms)
        return resp[1:]

    def write_memory_by_address(
        self, address: int, data: bytes, *, alfid: int = 0x44, timeout_ms: int | None = None
    ) -> bytes:
        """WriteMemoryByAddress (0x3D) -> positive 0x7D."""
        req = b"\x3D" + bytes([alfid]) + address.to_bytes(alfid & 0x0F, "big") + data
        resp = self.request(req, timeout_ms=timeout_ms)
        return resp[1:]

    @staticmethod
    def _parse_max_block(resp: bytes) -> int:
        if len(resp) < 3:
            raise KwpProtocolError(tr("слишком короткий ответ на RequestUpload/Download"), resp)
        lfi = resp[1]
        values: list[int] = []
        for n in (lfi >> 4, lfi & 0x0F):
            if 1 <= n <= 4 and 2 + n <= len(resp):
                values.append(int.from_bytes(resp[2 : 2 + n], "big"))
        for value in values:
            if value > 0:
                return value
        raise KwpProtocolError(tr(f"не удалось разобрать maxNumberOfBlockLength (LFI={lfi:#04x})"), resp)

    def request_upload(
        self, address: int, size: int, *, alfid: int = 0x44, dfi: int = 0x00, timeout_ms: int | None = None
    ) -> int:
        """RequestUpload (0x35) -> positive 0x75; returns maxNumberOfBlockLength."""
        req = bytes([0x35, dfi & 0xFF, alfid]) + self._pack_addr_size(address, size, alfid)
        resp = self.request(req, timeout_ms=timeout_ms)
        return self._parse_max_block(resp)

    def request_download(
        self, address: int, size: int, *, alfid: int = 0x44, dfi: int = 0x00, timeout_ms: int | None = None
    ) -> int:
        """RequestDownload (0x34) -> positive 0x74; returns maxNumberOfBlockLength."""
        req = bytes([0x34, dfi & 0xFF, alfid]) + self._pack_addr_size(address, size, alfid)
        resp = self.request(req, timeout_ms=timeout_ms)
        return self._parse_max_block(resp)

    def upload_block(self, timeout_ms: int | None = None) -> bytes:
        """TransferData (0x36) in upload direction -> data."""
        resp = self.request(b"\x36", timeout_ms=timeout_ms)
        return resp[1:]

    def download_block(self, data: bytes, timeout_ms: int | None = None) -> bytes:
        """TransferData (0x36) in download direction -> response bytes after 0x76."""
        if not data:
            raise ValueError("empty download block")
        if len(data) > 254:
            raise ValueError("download block is too long for one K-line message")
        resp = self.request(b"\x36" + data, timeout_ms=timeout_ms)
        return resp[1:]

    def request_transfer_exit(self, timeout_ms: int | None = None) -> bytes:
        resp = self.request(b"\x37", timeout_ms=timeout_ms)
        return resp[1:]

    def start_routine_by_local_id(
        self, local_id: int, params: bytes = b"", *, timeout_ms: int | None = None
    ) -> bytes:
        resp = self.request(bytes([0x31, local_id & 0xFF]) + params, timeout_ms=timeout_ms)
        return resp[2:]

    def security_access(self, level: int, key: bytes = b"") -> bytes:
        """SecurityAccess (0x27).  Sends seed request or key; no key algorithm is built in."""
        req = bytes([0x27, level & 0xFF]) + key
        resp = self.request(req)
        return resp[2:]
