"""Misskey WebSocket streaming service built on brominecore (`brcore.Bromine`).

Runs natively on the application's asyncio event loop and feeds incoming notes,
notifications, and noteUpdated captures directly into the centralized Stores.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from brcore import Bromine
from brcore.enum import MisskeyChannelNames

from mist.model.domain import Note, Notification, TimelineType
from mist.model.events import EventDispatcher
from mist.model.store import NoteStore, NotificationStore

logger = logging.getLogger(__name__)

_TIMELINE_CHANNELS: dict[TimelineType, str] = {
    TimelineType.HOME: MisskeyChannelNames.HOME_TIMELINE,
    TimelineType.LOCAL: MisskeyChannelNames.LOCAL_TIMELINE,
    TimelineType.HYBRID: MisskeyChannelNames.HYBRID_TIMELINE,
    TimelineType.GLOBAL: MisskeyChannelNames.GLOBAL_TIMELINE,
}

_OPTIMISTIC_DEDUP_TTL_SECONDS = 5.0
DEFAULT_MAX_CAPTURED_NOTES = 50


class StreamStatus(StrEnum):
    """Connection lifecycle states exposed to ViewModels."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class StreamStatusEvent:
    """Emitted whenever the streaming connection status changes."""

    status: StreamStatus
    instance: str
    detail: str | None = None


class BromineLike(Protocol):
    """Minimal protocol implemented by `brcore.Bromine` (allows unit-test fakes)."""

    @property
    def is_running(self) -> bool: ...

    async def main(self) -> Any: ...

    def add_comeback(
        self,
        func: Callable[[], Any],
        block: bool = False,
        id: str | None = None,
    ) -> str: ...

    def ws_connect(
        self,
        channel: str,
        func: Callable[[dict[str, Any]], Any],
        id: str | None = None,
        **params: Any,
    ) -> str: ...

    def ws_disconnect(self, id: str) -> None: ...

    def ws_subnote(
        self,
        noteid: str,
        func: Callable[[dict[str, Any]], Any],
    ) -> None: ...

    def ws_unsubnote(self, noteid: str) -> None: ...


BromineFactory = Callable[[str, str | None], BromineLike]


def _default_bromine_factory(instance: str, token: str | None) -> BromineLike:
    return Bromine(instance, token)


class StreamingService:
    """Manages one active Misskey streaming session and dispatches events into Stores."""

    def __init__(
        self,
        *,
        note_store: NoteStore,
        notification_store: NotificationStore,
        bromine_factory: BromineFactory = _default_bromine_factory,
        max_captured_notes: int = DEFAULT_MAX_CAPTURED_NOTES,
    ) -> None:
        self._note_store = note_store
        self._notification_store = notification_store
        self._bromine_factory = bromine_factory
        self._max_captured_notes = max(1, max_captured_notes)

        self.events = EventDispatcher[StreamStatusEvent]()

        self._brm: BromineLike | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._instance: str | None = None
        self._token: str | None = None
        self._current_user_id: str | None = None
        self._status: StreamStatus = StreamStatus.DISCONNECTED

        self._timeline_channel_id: str | None = None
        self._active_timeline: TimelineType | None = None
        self._main_channel_id: str | None = None
        self._captured_note_ids: set[str] = set()
        self._optimistic_reactions: dict[tuple[str, str], float] = {}

    @property
    def status(self) -> StreamStatus:
        return self._status

    @property
    def instance(self) -> str | None:
        return self._instance

    @property
    def active_timeline(self) -> TimelineType | None:
        return self._active_timeline

    @property
    def captured_note_ids(self) -> frozenset[str]:
        return frozenset(self._captured_note_ids)

    @property
    def is_active(self) -> bool:
        return self._runner_task is not None and not self._runner_task.done()

    def set_current_user_id(self, user_id: str | None) -> None:
        self._current_user_id = user_id

    def mark_optimistic_reaction(self, note_id: str, reaction: str) -> None:
        """Record a recent local reaction so the echoing WS event does not double-count."""
        self._prune_optimistic_reactions()
        self._optimistic_reactions[(note_id, reaction)] = (
            time.monotonic() + _OPTIMISTIC_DEDUP_TTL_SECONDS
        )

    def unmark_optimistic_reaction(self, note_id: str, reaction: str) -> None:
        """Remove a previously recorded optimistic reaction (e.g. if the REST call failed)."""
        self._optimistic_reactions.pop((note_id, reaction), None)

    async def start(
        self,
        instance: str,
        token: str | None = None,
        *,
        timeline: TimelineType | None = None,
        current_user_id: str | None = None,
    ) -> None:
        """Start (or restart) streaming for `(instance, token)` on the current asyncio loop."""
        await self.stop()

        self._instance = instance
        self._token = token
        self._current_user_id = current_user_id
        self._optimistic_reactions.clear()

        brm = self._bromine_factory(instance, token)
        self._brm = brm

        async def _on_connected() -> None:
            if self._brm is brm:
                self._set_status(StreamStatus.CONNECTED, instance)

        brm.add_comeback(_on_connected, block=False)

        if token:
            self._main_channel_id = brm.ws_connect(
                MisskeyChannelNames.MAIN,
                self._handle_main_channel_event,
            )

        if timeline is not None and (not timeline.requires_auth or bool(token)):
            self._connect_timeline_on(brm, timeline)

        self._set_status(StreamStatus.CONNECTING, instance)
        self._runner_task = asyncio.create_task(
            self._run_bromine(brm, instance),
            name=f"mist-stream-{instance}",
        )

    async def stop(self) -> None:
        """Cancel the running Bromine session and reset channel/capture state."""
        task = self._runner_task
        prev_instance = self._instance or ""
        self._runner_task = None
        self._brm = None
        self._timeline_channel_id = None
        self._active_timeline = None
        self._main_channel_id = None
        self._captured_note_ids.clear()

        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("Ignoring error while awaiting cancelled stream task", exc_info=True)

        if self._status is not StreamStatus.DISCONNECTED:
            self._set_status(StreamStatus.DISCONNECTED, prev_instance)

    def subscribe_timeline(self, timeline: TimelineType) -> None:
        """Switch the active timeline streaming channel dynamically."""
        brm = self._brm
        if brm is None:
            return
        if timeline.requires_auth and not self._token:
            self._disconnect_timeline_on(brm)
            return
        if self._active_timeline == timeline and self._timeline_channel_id is not None:
            return
        self._disconnect_timeline_on(brm)
        self._connect_timeline_on(brm, timeline)

    def sync_captured_notes(self, note_ids: Sequence[str]) -> None:
        """Keep `subNote` subscriptions aligned with visible/selected notes (bounded)."""
        brm = self._brm
        if brm is None:
            return

        desired_list: list[str] = []
        seen: set[str] = set()
        for nid in note_ids:
            if nid and nid not in seen:
                desired_list.append(nid)
                seen.add(nid)
            if len(desired_list) >= self._max_captured_notes:
                break
        desired = set(desired_list)

        to_remove = self._captured_note_ids - desired
        for nid in to_remove:
            try:
                brm.ws_unsubnote(nid)
            except ValueError:
                pass
            self._captured_note_ids.discard(nid)

        to_add = desired - self._captured_note_ids
        for nid in to_add:
            try:
                brm.ws_subnote(nid, self._handle_note_updated)
                self._captured_note_ids.add(nid)
            except ValueError:
                self._captured_note_ids.add(nid)

    def _connect_timeline_on(self, brm: BromineLike, timeline: TimelineType) -> None:
        channel_name = _TIMELINE_CHANNELS[timeline]

        async def _on_tl_event(payload: dict[str, Any]) -> None:
            await self._handle_timeline_event(timeline, payload)

        self._timeline_channel_id = brm.ws_connect(channel_name, _on_tl_event)
        self._active_timeline = timeline

    def _disconnect_timeline_on(self, brm: BromineLike) -> None:
        if self._timeline_channel_id is not None:
            try:
                brm.ws_disconnect(self._timeline_channel_id)
            except ValueError:
                pass
            self._timeline_channel_id = None
        self._active_timeline = None

    async def _run_bromine(self, brm: BromineLike, instance: str) -> None:
        try:
            await brm.main()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("WebSocket streaming stopped for %s: %s", instance, exc)
            if self._brm is brm:
                self._set_status(StreamStatus.ERROR, instance, detail=str(exc))

    async def _handle_timeline_event(
        self,
        timeline: TimelineType,
        payload: dict[str, Any],
    ) -> None:
        instance = self._instance
        if not instance or not isinstance(payload, Mapping):
            return
        if payload.get("type") != "note":
            return
        raw_note = payload.get("body")
        if not isinstance(raw_note, Mapping) or not raw_note.get("id"):
            return
        note = Note.from_dict(instance, raw_note)
        self._note_store.prepend_timeline_note(instance, timeline, note)

    async def _handle_main_channel_event(self, payload: dict[str, Any]) -> None:
        instance = self._instance
        if not instance or not isinstance(payload, Mapping):
            return
        event_type = payload.get("type")
        if event_type == "notification":
            raw_notif = payload.get("body")
            if isinstance(raw_notif, Mapping) and raw_notif.get("id"):
                notif = Notification.from_dict(instance, raw_notif)
                self._notification_store.prepend_notification(instance, notif)

    async def _handle_note_updated(self, payload: dict[str, Any]) -> None:
        instance = self._instance
        if not instance or not isinstance(payload, Mapping):
            return
        note_id = payload.get("id")
        update_type = payload.get("type")
        body = payload.get("body")
        if not isinstance(note_id, str) or not note_id:
            return

        if update_type == "deleted":
            self._note_store.delete_note(instance, note_id)
            if note_id in self._captured_note_ids:
                self._captured_note_ids.discard(note_id)
                brm = self._brm
                if brm is not None:
                    try:
                        brm.ws_unsubnote(note_id)
                    except ValueError:
                        pass
            return

        if not isinstance(body, Mapping):
            return

        reaction = body.get("reaction")
        user_id = body.get("userId")
        is_self = (
            isinstance(user_id, str)
            and self._current_user_id is not None
            and user_id == self._current_user_id
        )

        if update_type == "reacted" and isinstance(reaction, str) and reaction:
            if is_self and self._consume_optimistic_reaction(note_id, reaction):
                return
            self._note_store.apply_reaction_delta(
                instance,
                note_id,
                reaction,
                +1,
                my_reaction=reaction if is_self else None,
                update_my_reaction=is_self,
            )
        elif update_type == "unreacted" and isinstance(reaction, str) and reaction:
            self._note_store.apply_reaction_delta(
                instance,
                note_id,
                reaction,
                -1,
                my_reaction=None,
                update_my_reaction=is_self,
            )

    def _consume_optimistic_reaction(self, note_id: str, reaction: str) -> bool:
        self._prune_optimistic_reactions()
        candidates = (reaction, reaction.replace("@.", ""))
        for cand in candidates:
            if (note_id, cand) in self._optimistic_reactions:
                self._optimistic_reactions.pop((note_id, cand), None)
                return True
        return False

    def _prune_optimistic_reactions(self) -> None:
        now = time.monotonic()
        expired = [k for k, exp in self._optimistic_reactions.items() if exp <= now]
        for key in expired:
            self._optimistic_reactions.pop(key, None)

    def _set_status(
        self,
        status: StreamStatus,
        instance: str,
        *,
        detail: str | None = None,
    ) -> None:
        if self._status == status and detail is None:
            return
        self._status = status
        self.events.emit(StreamStatusEvent(status=status, instance=instance, detail=detail))
