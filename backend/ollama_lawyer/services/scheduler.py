from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator


class MLResourceScheduler:
    """Coordinates heavy ML stages (LLM, Vision, Whisper, Embeddings) with foreground priority.

    Guarantees at most one heavy ML job runs at a time, and any waiting or active
    foreground user request immediately takes priority over background ingestion jobs.
    """

    def __init__(self) -> None:
        self._cond = asyncio.Condition()
        self._busy = False
        self._foreground_waiting = 0
        self._foreground_active = 0

    @property
    def is_foreground_active(self) -> bool:
        return self._foreground_active > 0 or self._foreground_waiting > 0

    @asynccontextmanager
    async def foreground_slot(self) -> AsyncIterator[None]:
        async with self._cond:
            self._foreground_waiting += 1
            try:
                while self._busy:
                    await self._cond.wait()
                self._busy = True
                self._foreground_active += 1
            finally:
                self._foreground_waiting -= 1
        try:
            yield
        finally:
            async with self._cond:
                self._busy = False
                self._foreground_active -= 1
                self._cond.notify_all()

    @asynccontextmanager
    async def background_slot(self) -> AsyncIterator[None]:
        async with self._cond:
            while self._busy or self._foreground_waiting > 0 or self._foreground_active > 0:
                await self._cond.wait()
            self._busy = True
        try:
            yield
        finally:
            async with self._cond:
                self._busy = False
                self._cond.notify_all()
