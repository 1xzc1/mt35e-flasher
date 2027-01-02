"""Prevent Windows from sleeping during long K-line operations."""

from __future__ import annotations
from .i18n import tr

import ctypes
import logging
import sys
from contextlib import contextmanager
from typing import Iterator

log = logging.getLogger("mt35e.power")

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _set_execution_state(flags: int) -> bool:
    """Call SetThreadExecutionState on Windows; return True when accepted."""
    if sys.platform != "win32":
        return False
    try:
        previous = ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint32(flags))
        return int(previous) != 0
    except Exception as exc:  # noqa: BLE001
        log.warning(tr("SetThreadExecutionState не сработал: %s"), exc)
        return False


@contextmanager
def keep_awake() -> Iterator[bool]:
    """Keep Windows system awake (no idle sleep) while the block is running.

    Does not override closing the laptop lid or manual sleep. Restores the
    previous execution state on exit.
    """
    active = _set_execution_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    if active:
        log.info(tr("Блокировка сна Windows включена на время длительной операции"))
    try:
        yield active
    finally:
        if active:
            _set_execution_state(ES_CONTINUOUS)
            log.info(tr("Блокировка сна Windows снята"))
