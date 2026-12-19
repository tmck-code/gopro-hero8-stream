'Terminal output helpers for the GoPro CLI and library.'

from __future__ import annotations

import builtins
import sys
from collections.abc import Callable

GREEN = '\033[32m'
YELLOW = '\033[33m'
RED = '\033[31m'
DIM = '\033[2m'
RESET = '\033[0m'


class Console:
    'Human-readable console output with optional colour and BLE trace logging.'

    def __init__(self, verbose: bool = False, color: bool = True) -> None:
        self.verbose = verbose
        self.color = color
        self._green = GREEN if color else ''
        self._yellow = YELLOW if color else ''
        self._red = RED if color else ''
        self._dim = DIM if color else ''
        self._reset = RESET if color else ''

    def info(self, msg: str) -> None:
        self.print(f'{self._dim}·{self._reset} {msg}')

    def ok(self, msg: str) -> None:
        self.print(f'{self._green}✓{self._reset} {msg}')

    def warn(self, msg: str) -> None:
        self.print(f'{self._yellow}!{self._reset} {msg}')

    def error(self, msg: str) -> None:
        builtins.print(f'{self._red}✗{self._reset} {msg}', file=sys.stderr, flush=True)

    def print(self, msg: str) -> None:
        builtins.print(msg, flush=True)

    def tx(self, uuid: str, payload: bytes) -> None:
        if self.verbose:
            self.print(f'{self._dim}  -> {uuid[4:8]} {payload.hex(" ")}{self._reset}')

    def rx(self, uuid: str, msg: bytes) -> None:
        if self.verbose:
            self.print(f'{self._dim}  <- {uuid[4:8]} {msg.hex(" ")}{self._reset}')


class NullConsole(Console):
    'Console that suppresses all output; useful in tests and headless services.'

    def __init__(self) -> None:
        super().__init__(verbose=False, color=False)

    def info(self, msg: str) -> None:
        pass

    def ok(self, msg: str) -> None:
        pass

    def warn(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass

    def print(self, msg: str) -> None:
        pass

    def tx(self, uuid: str, payload: bytes) -> None:
        pass

    def rx(self, uuid: str, msg: bytes) -> None:
        pass


class RecordingConsole(Console):
    'Console that delegates output to a base console and forwards raw events to a callback.'

    def __init__(self, base: Console, on_event: Callable[[str, str], None] | None = None) -> None:
        self._base = base
        self._on_event = on_event
        super().__init__(verbose=base.verbose, color=base.color)

    @property
    def verbose(self) -> bool:
        return self._base.verbose

    @verbose.setter
    def verbose(self, value: bool) -> None:
        self._base.verbose = value

    def _emit(self, level: str, message: str) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(level, message)
        except Exception:
            pass

    def info(self, msg: str) -> None:
        self._base.info(msg)
        self._emit('info', msg)

    def ok(self, msg: str) -> None:
        self._base.ok(msg)
        self._emit('ok', msg)

    def warn(self, msg: str) -> None:
        self._base.warn(msg)
        self._emit('warn', msg)

    def error(self, msg: str) -> None:
        self._base.error(msg)
        self._emit('error', msg)

    def print(self, msg: str) -> None:
        self._base.print(msg)
        self._emit('print', msg)

    def tx(self, uuid: str, payload: bytes) -> None:
        self._base.tx(uuid, payload)
        if self.verbose:
            self._emit('tx', f'{uuid[4:8]} {payload.hex(" ")}')

    def rx(self, uuid: str, msg: bytes) -> None:
        self._base.rx(uuid, msg)
        if self.verbose:
            self._emit('rx', f'{uuid[4:8]} {msg.hex(" ")}')
