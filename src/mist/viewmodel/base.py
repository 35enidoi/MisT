"""UI-independent ViewModel base class and structured feedback events."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mist.model.errors import ErrorCode, MistError
from mist.model.events import EventCallback, EventDispatcher


@dataclass(frozen=True, slots=True)
class StateChangedEvent:
    """Signals that the View should re-read ViewModel state and re-render."""

    scope: str = "state"


@dataclass(frozen=True, slots=True)
class ErrorFeedbackEvent:
    """Structured error notification; the View translates `code` + `params`."""

    code: ErrorCode
    params: dict[str, Any] = field(default_factory=dict)
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class InfoFeedbackEvent:
    """Structured info/success notification; `code` maps to a translation key."""

    code: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ActionCompletedEvent:
    """Signals completion of a flow so the View can decide navigation/modal closing."""

    action: str
    payload: dict[str, Any] = field(default_factory=dict)


ViewModelEvent = (
    StateChangedEvent
    | ErrorFeedbackEvent
    | InfoFeedbackEvent
    | ActionCompletedEvent
)


class BaseViewModel:
    """Common Observer plumbing and subscription lifecycle management."""

    def __init__(self) -> None:
        self.events = EventDispatcher[ViewModelEvent]()
        self._model_unsubscribers: list[Callable[[], None]] = []

    def subscribe(self, callback: EventCallback[ViewModelEvent]) -> Callable[[], None]:
        """Subscribe to ViewModel events; returns an unsubscribe closure."""
        return self.events.subscribe(callback)

    def unsubscribe(self, callback: EventCallback[ViewModelEvent]) -> None:
        self.events.unsubscribe(callback)

    def dispose(self) -> None:
        """Detach all upstream Model subscriptions and View listeners."""
        for unsub in self._model_unsubscribers:
            unsub()
        self._model_unsubscribers.clear()
        self.events.clear()

    def _track_subscription(self, unsub: Callable[[], None]) -> None:
        self._model_unsubscribers.append(unsub)

    def _notify_state_changed(self, scope: str = "state") -> None:
        self.events.emit(StateChangedEvent(scope=scope))

    def _notify_info(self, code: str, **params: Any) -> None:
        self.events.emit(InfoFeedbackEvent(code=code, params=params))

    def _notify_action_completed(self, action: str, **payload: Any) -> None:
        self.events.emit(ActionCompletedEvent(action=action, payload=payload))

    def _notify_error(
        self,
        code: ErrorCode,
        detail: str | None = None,
        **params: Any,
    ) -> None:
        self.events.emit(ErrorFeedbackEvent(code=code, params=params, detail=detail))

    def _notify_exception(self, exc: MistError) -> None:
        self.events.emit(
            ErrorFeedbackEvent(
                code=exc.code,
                params=dict(exc.params),
                detail=exc.detail,
            )
        )
