"""Instance-scoped Observer / EventDispatcher (no global singletons)."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import Any, Generic, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")
EventCallback = Callable[[T], Any]


class EventDispatcher(Generic[T]):
    """Lightweight per-instance observer dispatcher with safe unsubscribe."""

    def __init__(self) -> None:
        self._listeners: list[EventCallback[T]] = []

    @property
    def listener_count(self) -> int:
        return len(self._listeners)

    def subscribe(self, callback: EventCallback[T]) -> Callable[[], None]:
        """Register a listener and return an unsubscribe closure."""
        if not callable(callback):
            raise TypeError("Event listener must be callable")
        if callback not in self._listeners:
            self._listeners.append(callback)

        def _unsubscribe() -> None:
            self.unsubscribe(callback)

        return _unsubscribe

    def unsubscribe(self, callback: EventCallback[T]) -> None:
        """Remove a listener if currently registered."""
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    def clear(self) -> None:
        """Remove all registered listeners."""
        self._listeners.clear()

    def emit(self, event: T) -> None:
        """Dispatch an event synchronously to all registered listeners."""
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception:
                logger.exception(
                    "Unhandled exception in event listener %r for event %r",
                    listener,
                    event,
                )

    async def emit_async(self, event: T) -> None:
        """Dispatch an event to sync or async listeners."""
        for listener in tuple(self._listeners):
            try:
                result = listener(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception(
                    "Unhandled exception in async event listener %r for event %r",
                    listener,
                    event,
                )
