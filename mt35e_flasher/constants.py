"""Protocol constants for CHIPSOFT J2534 adapters and KWP2000 (ISO 14230).

The CHIPSOFT USB wire protocol constants are based on the publicly documented
reverse engineering of the vendor driver (chipsoft-j2534, MIT/Apache-2.0) and
on SAE J2534-1 / ISO 14230 definitions.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# CHIPSOFT USB commands
# ---------------------------------------------------------------------------
CMD_GET_INFO = 0x01
CMD_GET_SN = 0x03
CMD_CONNECT = 0x04
CMD_DISCONNECT = 0x05
CMD_FAST_INIT = 0x06
CMD_FIVE_BAUD_INIT = 0x07
CMD_OPEN_DEVICE = 0x08
CMD_SET_PARAM = 0x0B
CMD_GET_PARAM = 0x0C
CMD_GET_VOLTAGE = 0x0D
CMD_SET_PROG_VOLTAGE = 0x0E
CMD_WRITE_MSG = 0x0F
CMD_READ_MSGS = 0x10
CMD_CLEAR_TX = 0x11
CMD_CLEAR_RX = 0x12
CMD_ADD_FILTER = 0x17
CMD_CLEAR_FILTERS = 0x18
CMD_DEL_FILTER = 0x19
CMD_ADD_PERIODIC = 0x1A
CMD_DEL_PERIODIC = 0x1B
CMD_CLEAR_PERIODIC = 0x1C
CMD_CLOSE_DEVICE = 0x20
CMD_GET_PROG_VOLTAGE = 0x21
CMD_WRITE_ASYNC = 0x22
CMD_IOCTL = 0x23

# ---------------------------------------------------------------------------
# J2534 protocol IDs
# ---------------------------------------------------------------------------
PROTO_ISO9141 = 0x03
PROTO_ISO14230 = 0x04
PROTO_CAN = 0x05
PROTO_ISO15765 = 0x06
PROTO_ISO9141_PS = 0x8002
PROTO_ISO14230_PS = 0x8003
PROTO_CAN_PS = 0x8004
PROTO_ISO15765_PS = 0x8005
PROTO_SW_ISO15765_PS = 0x8007
PROTO_SW_CAN_PS = 0x8008
PROTO_GM_UART_PS = 0x8009
PROTO_FT_CAN_PS = 0x800F
PROTO_FT_ISO15765_PS = 0x8010
PROTO_RS485_ISO9141 = 0x10000
PROTO_RS485_ISO14230 = 0x10001

# ---------------------------------------------------------------------------
# J2534 connect flags
# ---------------------------------------------------------------------------
CAN_29BIT_ID = 0x100
ISO9141_NO_CHECKSUM = 0x200
CAN_ID_BOTH = 0x800
ISO9141_K_LINE_ONLY = 0x1000

# ---------------------------------------------------------------------------
# J2534 TxFlags / RxStatus / filter types
# ---------------------------------------------------------------------------
TX_ISO15765_FRAME_PAD = 0x40
TX_ISO15765_ADDR_TYPE = 0x80
TX_CAN_29BIT_ID = 0x100
TX_WAIT_P3_MIN_ONLY = 0x200

RX_TX_MSG_TYPE = 0x01
RX_START_OF_MESSAGE = 0x02
RX_TX_INDICATION = 0x08
RX_ISO15765_PADDING_ERROR = 0x10
RX_ISO15765_ADDR_TYPE = 0x80
RX_CAN_29BIT_ID = 0x100

FILTER_PASS = 0x01
FILTER_BLOCK = 0x02
FILTER_FLOW_CONTROL = 0x03

# ---------------------------------------------------------------------------
# J2534 configuration parameters
# ---------------------------------------------------------------------------
CFG_DATA_RATE = 0x01
CFG_LOOPBACK = 0x03
CFG_NODE_ADDRESS = 0x04
CFG_NETWORK_LINE = 0x05
CFG_P1_MIN = 0x06
CFG_P1_MAX = 0x07
CFG_P2_MIN = 0x08
CFG_P2_MAX = 0x09
CFG_P3_MIN = 0x0A
CFG_P3_MAX = 0x0B
CFG_P4_MIN = 0x0C
CFG_P4_MAX = 0x0D
CFG_W1 = 0x0E
CFG_W2 = 0x0F
CFG_W3 = 0x10
CFG_W4 = 0x11
CFG_W5 = 0x12
CFG_TIDLE = 0x13
CFG_TINIL = 0x14
CFG_TWUP = 0x15
CFG_PARITY = 0x16
CFG_BIT_SAMPLE_POINT = 0x17
CFG_SYNC_JUMP_WIDTH = 0x18
CFG_W0 = 0x19
CFG_T1_MAX = 0x1A
CFG_T2_MAX = 0x1B
CFG_T4_MAX = 0x1C
CFG_T5_MAX = 0x1D
CFG_ISO15765_BS = 0x1E
CFG_ISO15765_STMIN = 0x1F
CFG_DATA_BITS = 0x20
CFG_FIVE_BAUD_MOD = 0x21
CFG_BS_TX = 0x22
CFG_STMIN_TX = 0x23
CFG_T3_MAX = 0x24
CFG_ISO15765_WFT_MAX = 0x25
CFG_CAN_MIXED_FORMAT = 0x8000
CFG_J1962_PINS = 0x8001

# ---------------------------------------------------------------------------
# CHIPSOFT adapter models
# ---------------------------------------------------------------------------
MODEL_LITE = "Lite"
MODEL_MID = "Mid"
MODEL_PRO = "Pro"
MODEL_UNKNOWN = "Unknown"

_MODEL_MAP = {2: MODEL_LITE, -1: MODEL_LITE, 3: MODEL_MID, 4: MODEL_PRO}

_COMMON_PROTOCOLS = {
    PROTO_ISO9141,
    PROTO_ISO14230,
    PROTO_CAN,
    PROTO_ISO15765,
    PROTO_GM_UART_PS,
    PROTO_RS485_ISO9141,
    PROTO_RS485_ISO14230,
}
_MID_EXTRA = {
    PROTO_CAN_PS,
    PROTO_ISO15765_PS,
    PROTO_SW_ISO15765_PS,
    PROTO_SW_CAN_PS,
    PROTO_FT_CAN_PS,
    PROTO_FT_ISO15765_PS,
}
_PRO_EXTRA = {PROTO_ISO9141_PS, PROTO_ISO14230_PS}

SUPPORTED_PROTOCOLS = {
    MODEL_LITE: frozenset(_COMMON_PROTOCOLS),
    MODEL_MID: frozenset(_COMMON_PROTOCOLS | _MID_EXTRA),
    MODEL_PRO: frozenset(_COMMON_PROTOCOLS | _MID_EXTRA | _PRO_EXTRA),
    MODEL_UNKNOWN: frozenset(),
}

# J1962 pins used by a channel when no explicit J1962_PINS parameter is set.
_KLINE_PROTOCOLS = {
    PROTO_ISO9141,
    PROTO_ISO14230,
    PROTO_ISO9141_PS,
    PROTO_ISO14230_PS,
    PROTO_GM_UART_PS,
    PROTO_RS485_ISO9141,
    PROTO_RS485_ISO14230,
}
_CAN_PROTOCOLS = {
    PROTO_CAN,
    PROTO_ISO15765,
    PROTO_CAN_PS,
    PROTO_ISO15765_PS,
    PROTO_SW_ISO15765_PS,
    PROTO_SW_CAN_PS,
    PROTO_FT_CAN_PS,
    PROTO_FT_ISO15765_PS,
}


def default_pins(protocol: int, flags: int) -> tuple[int, ...]:
    """J1962 pins a protocol uses by default (empty for switchable _PS ones)."""
    if protocol in (PROTO_ISO9141, PROTO_ISO14230):
        if flags & ISO9141_K_LINE_ONLY:
            return (7,)
        return (7, 15)
    if protocol in (PROTO_CAN, PROTO_ISO15765, PROTO_RS485_ISO9141, PROTO_RS485_ISO14230):
        return (6, 14)
    return ()


def baud_range(protocol: int) -> tuple[int, int] | None:
    """Inclusive baud rate range accepted by the vendor driver."""
    if protocol in (
        PROTO_ISO9141,
        PROTO_ISO14230,
        PROTO_ISO9141_PS,
        PROTO_ISO14230_PS,
        PROTO_GM_UART_PS,
        PROTO_RS485_ISO9141,
        PROTO_RS485_ISO14230,
    ):
        return 1, 115_200
    if protocol in (
        PROTO_CAN,
        PROTO_ISO15765,
        PROTO_CAN_PS,
        PROTO_ISO15765_PS,
        PROTO_FT_CAN_PS,
        PROTO_FT_ISO15765_PS,
    ):
        return 2_400, 1_000_000
    if protocol in (PROTO_SW_ISO15765_PS, PROTO_SW_CAN_PS):
        return 2_400, 83_333
    return None


def model_from_raw(raw: int) -> str:
    # The adapter reports a signed 32-bit integer; -1 means Lite.
    if raw == 0xFFFFFFFF:
        raw = -1
    return _MODEL_MAP.get(raw, MODEL_UNKNOWN)


def model_supports(model: str, protocol: int) -> bool:
    return protocol in SUPPORTED_PROTOCOLS.get(model, frozenset())


# ---------------------------------------------------------------------------
# Adapter status codes (reply header "status" field)
# ---------------------------------------------------------------------------
STATUS_NO_REPLY = 0x05
STATUS_BAD_LENGTH = 0x08
STATUS_READ_EMPTY = 0x0F
STATUS_INVALID_IOCTL_PARAM = 0x10
STATUS_KLINE_NO_POWER = 0x11
STATUS_INVALID_BAUD = 0x1B
STATUS_ZERO_MESSAGES = 0x1F
STATUS_TOO_MANY_FILTERS = 0x22
STATUS_FILTER_EXISTS = 0x23
STATUS_FILTER_NOT_FOUND = 0x25
STATUS_PROTOCOL_NOT_SUPPORTED = 0x26
STATUS_INVALID_KWP_MSG = 0x27
STATUS_NO_PERIODIC = 0x30
STATUS_PERIODIC_NOT_FOUND = 0x31
STATUS_TOO_MANY_PERIODIC = 0x32
STATUS_INVALID_VOLTAGE = 0x38
STATUS_INVALID_PIN = 0x39
STATUS_INVALID_CAN_BAUD = 0x41
STATUS_NEED_J1962_PINS = 0x45
STATUS_PROTOCOL_ALREADY_OPEN = 0x49
STATUS_PROTOCOL_NOT_OPEN = 0x4A
STATUS_INVALID_CAN_FLAGS = 0x4F
STATUS_INVALID_KLINE_FLAGS = 0x50
STATUS_UNKNOWN_PROTOCOL = 0x51
STATUS_DEVICE_NOT_OPEN = 0x54
STATUS_FAST_INIT_NO_RESPONSE = 0x56
STATUS_FIVE_BAUD_NO_RESPONSE = 0x57
STATUS_FILTER_ID_NOT_FOUND = 0x5D
STATUS_PINS_IN_USE = 0x86
STATUS_INCOMPATIBLE_FIRMWARE = 0x88
STATUS_INVALID_BAUD_FOR_PROTOCOL = 0x8F
STATUS_INVALID_CHANNEL = 0x90
STATUS_INVALID_INTERVAL = 0x96
STATUS_INVALID_PERIODIC_LEN = 0x99
STATUS_INVALID_PIN_CONFIG_CAN = 0xB5
STATUS_INVALID_PROTOCOL_FOR_PINS = 0xBC
STATUS_DATA_BUS_NOT_CONNECTED = 0xBD
STATUS_INVALID_PIN_CONFIG = 0xC7
STATUS_INVALID_CAN_MIXED_VALUE = 0xCC
STATUS_MIXED_PROTOCOL_ALREADY_OPEN = 0xCD
STATUS_SW_CAN_NO_VOLTAGE = 0xD4

# Statuses meaning "no message arrived" during READ_MSGS.
READ_EMPTY_STATUSES = frozenset({0x0F, 0x1F, 0x25, 0x37, 0x40, 0x5F, 0x85, 0x9C, 0xCF})
NO_RESPONSE_STATUSES = frozenset({STATUS_FAST_INIT_NO_RESPONSE, STATUS_FIVE_BAUD_NO_RESPONSE})

STATUS_DESCRIPTIONS = {
    STATUS_NO_REPLY: "no reply from the adapter",
    STATUS_BAD_LENGTH: "reply has the wrong length",
    STATUS_READ_EMPTY: "no messages received",
    STATUS_ZERO_MESSAGES: "no messages received",
    STATUS_INVALID_IOCTL_PARAM: "parameter not supported",
    STATUS_KLINE_NO_POWER: "K-line not found; is the adapter powered from the car?",
    STATUS_INVALID_BAUD: "invalid baud rate",
    0x41: "invalid CAN baud rate",
    STATUS_INVALID_BAUD_FOR_PROTOCOL: "invalid baud rate",
    STATUS_TOO_MANY_FILTERS: "too many filters (max 64)",
    STATUS_FILTER_EXISTS: "filter already exists",
    STATUS_FILTER_NOT_FOUND: "filter not found",
    STATUS_FILTER_ID_NOT_FOUND: "filter not found",
    STATUS_PROTOCOL_NOT_SUPPORTED: "protocol not supported by this adapter",
    STATUS_UNKNOWN_PROTOCOL: "protocol not supported by this adapter",
    STATUS_INVALID_KWP_MSG: "invalid K-line message",
    STATUS_NO_PERIODIC: "no periodic messages",
    STATUS_PERIODIC_NOT_FOUND: "periodic message not found",
    STATUS_TOO_MANY_PERIODIC: "too many periodic messages (max 5)",
    STATUS_INVALID_VOLTAGE: "invalid programming voltage",
    STATUS_INVALID_PIN: "invalid pin",
    STATUS_NEED_J1962_PINS: "set J1962_PINS first",
    STATUS_PROTOCOL_ALREADY_OPEN: "protocol already connected",
    STATUS_PROTOCOL_NOT_OPEN: "protocol not connected",
    STATUS_INVALID_CAN_FLAGS: "invalid connect flags for CAN",
    STATUS_INVALID_KLINE_FLAGS: "invalid connect flags for K-line",
    STATUS_DEVICE_NOT_OPEN: "device not open",
    STATUS_FAST_INIT_NO_RESPONSE: "fast init: no response from the ECU",
    STATUS_FIVE_BAUD_NO_RESPONSE: "five-baud init: no response from the ECU",
    STATUS_PINS_IN_USE: "J1962 pins in use by another channel",
    STATUS_INCOMPATIBLE_FIRMWARE: "unsupported adapter firmware (1.5.x needed)",
    STATUS_INVALID_CHANNEL: "invalid channel",
    STATUS_INVALID_INTERVAL: "interval must be 5..=65535 ms",
    STATUS_INVALID_PERIODIC_LEN: "periodic message must be 1..=12 bytes",
    STATUS_INVALID_PIN_CONFIG_CAN: "invalid pins for CAN",
    STATUS_INVALID_PROTOCOL_FOR_PINS: "protocol does not take J1962_PINS",
    STATUS_DATA_BUS_NOT_CONNECTED: "data bus not connected",
    STATUS_INVALID_PIN_CONFIG: "invalid pin configuration",
    STATUS_INVALID_CAN_MIXED_VALUE: "CAN_MIXED_FORMAT must be 0, 1 or 2",
    STATUS_MIXED_PROTOCOL_ALREADY_OPEN: "the matching CAN channel is already open",
    STATUS_SW_CAN_NO_VOLTAGE: "single-wire CAN: no vehicle voltage",
}

# J2534 status codes
J2534_STATUS_NOERROR = 0x00
J2534_ERR_FAILED = 0x07
J2534_ERR_DEVICE_NOT_CONNECTED = 0x08
J2534_ERR_TIMEOUT = 0x09
J2534_ERR_INVALID_MSG = 0x0A
J2534_ERR_BUFFER_EMPTY = 0x10
J2534_ERR_INVALID_MSG_ID = 0x0D

_J2534_MAP = {
    0x0F: 0x10,
    0x1F: 0x10,
    0x25: 0x10,
    0x37: 0x10,
    0x40: 0x10,
    0x5F: 0x10,
    0x85: 0x10,
    0x9C: 0x10,
    0xCF: 0x10,
    0x10: 0x01,
    0x21: 0x01,
    0x1D: 0x09,
    0x55: 0x09,
    0xBE: 0x09,
    0xC8: 0x09,
    0xCE: 0x09,
    0xD0: 0x09,
    0x22: 0x0C,
    0x32: 0x0C,
    0x23: 0x18,
    0x41: 0x19,
    0x8F: 0x19,
    0x45: 0x13,
    0x4F: 0x06,
    0x50: 0x06,
    0x51: 0x03,
    0x54: 0x08,
    0x8B: 0x08,
    0x8C: 0x08,
    0x8A: 0x04,
    0x8D: 0x1A,
    0x90: 0x02,
    0x91: 0x0A,
    0x97: 0x0A,
    0x98: 0x0A,
    0x99: 0x0A,
    0xA5: 0x0A,
    0xA6: 0x0A,
    0xA7: 0x0A,
    0xA8: 0x0A,
    0xA9: 0x0A,
    0xAA: 0x0A,
    0xB2: 0x0A,
    0x96: 0x0B,
    0xA1: 0x12,
}


def j2534_code(adapter_status: int) -> int:
    """Map an adapter status to the J2534 code the vendor driver reports."""
    return _J2534_MAP.get(adapter_status, J2534_ERR_FAILED)


# ---------------------------------------------------------------------------
# Programming voltage helpers
# ---------------------------------------------------------------------------
VOLTAGE_SHORT_TO_GROUND = 0xFFFFFFFE
VOLTAGE_OFF = 0xFFFFFFFF
AUX_PIN = 0

# ---------------------------------------------------------------------------
# MT35E / Meriva A constants (publicly known facts; flash base is a guess)
# ---------------------------------------------------------------------------
MT35E_FLASH_SIZE = 512 * 1024  # AM29BL802CB: 512K x 16 = 1 MiB? See README.
# NOTE: AM29BL802CB is 8 Mbit = 512K x 16 = 1 MiB. Most tuning files for the
# MT35E are 512 KiB, so we keep 512 KiB as the default "calibration/flash half"
# and allow the size to be overridden. See docs in mt35e.py.
