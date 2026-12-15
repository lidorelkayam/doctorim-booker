"""In-memory synchronization for a single check."""

import asyncio
from typing import Literal


class RunControl:
    def __init__(self) -> None:
        self._cancelled = asyncio.Event()
        self._lock = asyncio.Lock()
        self._phase: Literal["open", "submitting", "finished"] = "open"

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    async def cancel(self) -> bool:
        async with self._lock:
            if self._phase != "open":
                return False
            self._cancelled.set()
            return True

    async def begin_final_submission(self) -> bool:
        """Claim the final submission boundary before dispatching a booking."""
        async with self._lock:
            if self._phase != "open" or self.cancelled:
                return False
            self._phase = "submitting"
            return True

    async def finish(self) -> bool:
        """Close the cancellation window and return whether cancellation won."""
        async with self._lock:
            self._phase = "finished"
            return self.cancelled
