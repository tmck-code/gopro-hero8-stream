'Background pairing state machine for the web UI onboarding flow.'

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress

from gopro_live.console import Console, NullConsole, RecordingConsole

MAX_EVENTS = 200


def _no_adapter() -> str | None:
    return None


class PairingController:
    'Run camera pairing in the background and expose a copy-safe snapshot.'

    def __init__(
        self,
        connect: Callable[[], Awaitable[None]],
        is_connected: Callable[[], bool],
        *,
        ever_connected: Callable[[], bool] | None = None,
        describe_adapter: Callable[[], str | None] | None = None,
        console: Console | None = None,
    ) -> None:
        self._connect = connect
        self._is_connected = is_connected
        self._ever_connected = ever_connected if ever_connected is not None else is_connected
        self._describe_adapter = describe_adapter if describe_adapter is not None else _no_adapter
        base = console if console is not None else NullConsole()
        self.console = RecordingConsole(base, self._on_console_event)
        self._task: asyncio.Task[None] | None = None
        self._seq = 0
        self._events: deque[dict[str, object]] = deque(maxlen=MAX_EVENTS)
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._error: str | None = None

    def _is_active(self) -> bool:
        return self._task is not None and not self._task.done()

    def _on_console_event(self, level: str, message: str) -> None:
        self.record(level, message)

    def record(self, level: str, message: str) -> None:
        'Append a console event using epoch wall-clock timestamps.'
        now = time.time()
        started = self._started_at if self._started_at is not None else now
        elapsed_ms = max(0, int((now - started) * 1000))
        self._seq += 1
        self._events.append({
            'seq': self._seq,
            'at': now,
            'elapsed_ms': elapsed_ms,
            'level': level,
            'message': message,
        })

    def start(self) -> dict[str, object]:
        'Start a background pairing attempt unless already connected or pairing.'
        if self._is_connected() or self._is_active():
            return self.snapshot()
        self._events.clear()
        self._seq = 0
        self._error = None
        self._finished_at = None
        self._started_at = time.time()
        adapter = self._describe_adapter() or 'system default'
        self.console.info(f'Using Bluetooth adapter: {adapter}')
        self.console.info('Scanning for a GoPro camera…')
        self._task = asyncio.create_task(self._run_pairing())
        return self.snapshot()

    async def _run_pairing(self) -> None:
        current = asyncio.current_task()
        try:
            await self._connect()
        except asyncio.CancelledError:
            self._error = None
            self.console.warn('Pairing cancelled')
            raise
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            self._error = message
            self.console.error(message)
        else:
            self._error = None
            self.console.ok('Pairing complete')
        finally:
            self._finished_at = time.time()
            if self._task is current:
                self._task = None

    async def cancel(self) -> dict[str, object]:
        'Cancel an active pairing attempt and wait for it to finish.'
        task = self._task
        if task is None or task.done():
            return self.snapshot()
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task
        if self._task is task:
            self._error = None
            self.console.warn('Pairing cancelled')
            self._finished_at = time.time()
            self._task = None
        return self.snapshot()

    def snapshot(self) -> dict[str, object]:
        'Return a copy of the current pairing state and recorded events.'
        connected = bool(self._is_connected())
        running = self._is_active()
        if connected:
            status = 'connected'
        elif running:
            status = 'pairing'
        elif self._error is not None:
            status = 'error'
        else:
            status = 'idle'
        now = time.time()
        if self._started_at is None:
            elapsed_ms = 0
        elif running:
            elapsed_ms = max(0, int((now - self._started_at) * 1000))
        elif self._finished_at is not None:
            elapsed_ms = max(0, int((self._finished_at - self._started_at) * 1000))
        else:
            elapsed_ms = 0
        return {
            'status': status,
            'running': running,
            'connected': connected,
            'ever_connected': bool(self._ever_connected()),
            'error': self._error,
            'started_at': self._started_at,
            'finished_at': self._finished_at,
            'elapsed_ms': elapsed_ms,
            'events': [dict(event) for event in self._events],
        }
