'Server-side audio processing for the live preview stream.'

from __future__ import annotations

import asyncio
import contextlib
from typing import Any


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
        self._closed = False

    @property
    def available(self) -> bool:
        return bool(self.rtmp_url)

    @property
    def enabled(self) -> bool:
        return self._denoise > 0 or (self._rumble_hz > 0 and self._rumble_amount > 0)

    def snapshot(self) -> dict[str, Any]:
        return {
            'available': self.available,
            'denoise': self._denoise,
            'rumble_hz': self._rumble_hz,
            'rumble_amount': self._rumble_amount,
            'enabled': self.enabled,
            'running': self._task is not None and not self._task.done(),
        }

    def _audio_filter(self) -> str:
        filters: list[str] = []
        if self._rumble_hz >= 20 and self._rumble_amount > 0:
            gain_db = round(-0.36 * self._rumble_amount, 1)
            filters.append(f'bass=g={gain_db}:f={self._rumble_hz}:t=q:w=0.7')
        if self._denoise > 0:
            nr = round(0.1 + (self._denoise / 100) * 20.0, 1)
            filters.append(f'afftdn=nr={nr}:nf=-30')
        return ','.join(filters)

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
            self._audio_filter(),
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
        self._denoise = denoise
        self._rumble_hz = rumble_hz
        self._rumble_amount = rumble_amount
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
        self._task = asyncio.create_task(self._run_loop())

    async def _run_loop(self) -> None:
        while not self._closed and self.enabled and self.available:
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
            if not self._closed and self.enabled and self.available:
                await asyncio.sleep(1.0)

    async def close(self) -> None:
        self._closed = True
        await self._stop()
