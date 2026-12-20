'Server-side audio processing for the live preview stream.'

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import ctypes.util
import socket
from typing import Any

_ZMQ_REQ = 3
_ZMQ_SNDTIMEO = 28
_ZMQ_RCVTIMEO = 27
_ZMQ_LINGER = 17


def _load_zmq() -> ctypes.CDLL | None:
    name = ctypes.util.find_library('zmq') or 'libzmq.so.5'
    try:
        lib = ctypes.CDLL(name)
    except OSError:
        return None
    lib.zmq_ctx_new.restype = ctypes.c_void_p
    lib.zmq_socket.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.zmq_socket.restype = ctypes.c_void_p
    lib.zmq_connect.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.zmq_connect.restype = ctypes.c_int
    lib.zmq_setsockopt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    lib.zmq_setsockopt.restype = ctypes.c_int
    lib.zmq_send.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
    lib.zmq_send.restype = ctypes.c_int
    lib.zmq_recv.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    lib.zmq_recv.restype = ctypes.c_int
    lib.zmq_close.argtypes = [ctypes.c_void_p]
    lib.zmq_close.restype = ctypes.c_int
    lib.zmq_ctx_term.argtypes = [ctypes.c_void_p]
    lib.zmq_ctx_term.restype = ctypes.c_int
    return lib


_ZMQ = _load_zmq()


def send_zmq_commands(port: int, messages: list[str], *, timeout_ms: int = 600) -> bool:
    'Send filter commands to ffmpeg azmq; return False when the endpoint is unavailable.'
    if _ZMQ is None:
        return False
    lib = _ZMQ
    ctx = lib.zmq_ctx_new()
    if not ctx:
        return False
    sock = None
    ok = True
    try:
        sock = lib.zmq_socket(ctx, _ZMQ_REQ)
        if not sock:
            return False
        value = ctypes.c_int(timeout_ms)
        lib.zmq_setsockopt(sock, _ZMQ_SNDTIMEO, ctypes.byref(value), ctypes.sizeof(value))
        lib.zmq_setsockopt(sock, _ZMQ_RCVTIMEO, ctypes.byref(value), ctypes.sizeof(value))
        linger = ctypes.c_int(0)
        lib.zmq_setsockopt(sock, _ZMQ_LINGER, ctypes.byref(linger), ctypes.sizeof(linger))
        if lib.zmq_connect(sock, f'tcp://127.0.0.1:{port}'.encode()) != 0:
            return False
        for message in messages:
            payload = message.encode()
            if lib.zmq_send(sock, payload, len(payload), 0) < 0:
                ok = False
                break
            reply = ctypes.create_string_buffer(512)
            if lib.zmq_recv(sock, reply, len(reply), 0) < 0:
                ok = False
                break
        return ok
    finally:
        if sock:
            lib.zmq_close(sock)
        lib.zmq_ctx_term(ctx)


class AudioProcessor:
    'Run ffmpeg to republish the camera stream with denoise and rumble filtering.'

    def __init__(
        self,
        rtmp_url: str | None,
        *,
        source_path: str = 'live/gopro',
        target_path: str = 'live/processed',
        ffmpeg: str = 'ffmpeg',
    ) -> None:
        self.rtmp_url = rtmp_url.rstrip('/') if rtmp_url else None
        self.source_path = source_path
        self.target_path = target_path
        self.ffmpeg = ffmpeg
        self._denoise = 0
        self._rumble_hz = 0
        self._rumble_amount = 50
        self._task: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._port = 0
        self._closed = False

    @property
    def available(self) -> bool:
        return bool(self.rtmp_url)

    @property
    def enabled(self) -> bool:
        return self._denoise > 0 or (self._rumble_hz > 0 and self._rumble_amount > 0)

    @property
    def _noise_reduction(self) -> float:
        if self._denoise <= 0:
            return 0.01
        return round(0.1 + (self._denoise / 100) * 20.0, 1)

    @property
    def _rumble_gain(self) -> float:
        if self._rumble_hz < 20 or self._rumble_amount <= 0:
            return 0.0
        return round(-0.36 * self._rumble_amount, 1)

    @property
    def _rumble_width(self) -> float:
        return float(max(40, min(500, self._rumble_hz or 40)))

    def snapshot(self) -> dict[str, Any]:
        return {
            'available': self.available,
            'denoise': self._denoise,
            'rumble_hz': self._rumble_hz,
            'rumble_amount': self._rumble_amount,
            'enabled': self.enabled,
            'running': self._task is not None and not self._task.done(),
        }

    def _filter_graph(self, port: int) -> str:
        hz = self._rumble_hz if self._rumble_hz >= 20 else 20
        width = self._rumble_width
        gain = self._rumble_gain
        eq = f'c0 f={hz} w={width} g={gain}|c1 f={hz} w={width} g={gain}'
        bind = r'b=tcp\\://127.0.0.1\\:' + str(port)
        return (
            f'afftdn@denoise=nr={self._noise_reduction}:nf=-30,'
            f"anequalizer@rumble=params='{eq}',"
            f'azmq@ctrl={bind}'
        )

    def _command(self) -> list[str]:
        assert self.rtmp_url is not None
        return [
            self.ffmpeg,
            '-hide_banner',
            '-loglevel',
            'warning',
            '-nostdin',
            '-i',
            f'{self.rtmp_url}/{self.source_path}',
            '-map',
            '0:v?',
            '-map',
            '0:a?',
            '-c:v',
            'copy',
            '-af',
            self._filter_graph(self._port),
            '-c:a',
            'aac',
            '-b:a',
            '128k',
            '-ar',
            '48000',
            '-f',
            'flv',
            f'{self.rtmp_url}/{self.target_path}',
        ]

    def _live_commands(self) -> list[str]:
        hz = self._rumble_hz if self._rumble_hz >= 20 else 20
        width = self._rumble_width
        gain = self._rumble_gain
        return [
            f'afftdn@denoise noise_reduction {self._noise_reduction}',
            f'anequalizer@rumble change 0|f={hz}|w={width}|g={gain}',
            f'anequalizer@rumble change 1|f={hz}|w={width}|g={gain}',
        ]

    @staticmethod
    def _reserve_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            return int(sock.getsockname()[1])

    async def configure(self, denoise: int, rumble_hz: int, rumble_amount: int) -> dict[str, Any]:
        if self._closed:
            raise ValueError('audio processor is closed')
        if isinstance(denoise, bool) or not isinstance(denoise, int) or denoise < 0 or denoise > 100:
            raise ValueError('denoise must be an integer from 0 to 100')
        if isinstance(rumble_hz, bool) or not isinstance(rumble_hz, int) or rumble_hz < 0 or rumble_hz > 300:
            raise ValueError('rumble_hz must be an integer from 0 to 300')
        if (
            isinstance(rumble_amount, bool)
            or not isinstance(rumble_amount, int)
            or rumble_amount < 0
            or rumble_amount > 100
        ):
            raise ValueError('rumble_amount must be an integer from 0 to 100')
        if (denoise, rumble_hz, rumble_amount) == (self._denoise, self._rumble_hz, self._rumble_amount):
            return self.snapshot()
        was_enabled = self.enabled
        self._denoise = denoise
        self._rumble_hz = rumble_hz
        self._rumble_amount = rumble_amount
        now_enabled = self.enabled
        process_live = self._process is not None and self._process.returncode is None and self._port > 0
        if was_enabled and now_enabled and process_live:
            sent = await asyncio.to_thread(send_zmq_commands, self._port, self._live_commands())
            if sent:
                return self.snapshot()
        await self._restart()
        return self.snapshot()

    async def _stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
                await asyncio.wait_for(process.wait(), timeout=2)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()

    async def _restart(self) -> None:
        await self._stop()
        if self._closed or not self.available or not self.enabled:
            return
        self._port = self._reserve_port()
        self._task = asyncio.create_task(self._run_loop(self._port))

    async def _run_loop(self, port: int) -> None:
        while not self._closed and self.enabled and self.available:
            if self._port != port:
                return
            try:
                process = await asyncio.create_subprocess_exec(
                    *self._command(),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except OSError:
                await asyncio.sleep(1.0)
                continue
            self._process = process
            try:
                await process.wait()
            except asyncio.CancelledError:
                if process.returncode is None:
                    process.terminate()
                    with contextlib.suppress(Exception):
                        await process.wait()
                raise
            finally:
                if self._process is process:
                    self._process = None
            if not self._closed and self.enabled and self.available and self._port == port:
                await asyncio.sleep(1.0)

    async def close(self) -> None:
        self._closed = True
        await self._stop()
