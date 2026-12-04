"""UI-independent NotificationViewModel with category filters and note actions."""

from __future__ import annotations

from dataclasses import dataclass, replace

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.domain import Notification, NotificationType
from mist.model.errors import ErrorCode, MistError
from mist.model.store import (
    NotesDeletedEvent,
    NotesUpsertedEvent,
    NotificationsUpdatedEvent,
    StoreEvent,
)
from mist.viewmodel.base import BaseViewModel
from mist.viewmodel.timeline import NoteViewItem

FILTERABLE_NOTIFICATION_TYPES: tuple[NotificationType, ...] = (
    NotificationType.FOLLOW,
    NotificationType.MENTION,
    NotificationType.REPLY,
    NotificationType.QUOTE,
    NotificationType.RENOTE,
    NotificationType.REACTION,
)


@dataclass(frozen=True, slots=True)
class NotificationViewItem:
    """View-friendly projection of a Misskey notification."""

    id: str
    created_at: str
    type: NotificationType
    raw_type: str
    actor_display_name: str
    actor_acct: str
    reaction: str | None
    note: NoteViewItem | None

    @classmethod
    def from_notification(cls, notif: Notification) -> NotificationViewItem:
        if notif.user is not None:
            actor_name = notif.user.display_name
            actor_acct = notif.user.acct(notif.instance)
        else:
            actor_name = "unknown"
            actor_acct = ""
        reaction = notif.reaction.replace("@.", "") if notif.reaction else None
        note_item = NoteViewItem.from_note(notif.note) if notif.note is not None else None
        return cls(
            id=notif.id,
            created_at=notif.created_at,
            type=notif.type,
            raw_type=notif.raw_type,
            actor_display_name=actor_name,
            actor_acct=actor_acct,
            reaction=reaction,
            note=note_item,
        )


DEFAULT_NOTIFICATION_AUTO_LOAD_THRESHOLD = 5


class NotificationViewModel(BaseViewModel):
    """Manages notification list, category filtering, selection, pagination, and note actions."""

    def __init__(
        self,
        model: AppModel,
        *,
        auto_load_threshold: int = DEFAULT_NOTIFICATION_AUTO_LOAD_THRESHOLD,
    ) -> None:
        super().__init__()
        self._model = model
        self._auto_load_threshold = max(0, auto_load_threshold)
        self._enabled_types: set[NotificationType] = set(NotificationType)
        self._items: list[NotificationViewItem] = []
        self._selected_id: str | None = None
        self._follow_latest: bool = False
        self._is_loading: bool = False
        self._has_more: bool = True
        self._failed_auto_load_until_id: str | None = None

        self._track_subscription(
            model.notification_store.events.subscribe(self._on_store_event)
        )
        self._track_subscription(
            model.note_store.events.subscribe(self._on_store_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )
        self._rebuild_items()

    @property
    def is_logged_in(self) -> bool:
        return self._model.is_logged_in

    @property
    def is_loading(self) -> bool:
        return self._is_loading

    @property
    def has_more(self) -> bool:
        return self._has_more

    @property
    def auto_load_threshold(self) -> int:
        return self._auto_load_threshold

    @property
    def enabled_types(self) -> frozenset[NotificationType]:
        return frozenset(self._enabled_types)

    @property
    def notifications(self) -> list[NotificationViewItem]:
        return list(self._items)

    @property
    def selected_notification_id(self) -> str | None:
        return self._selected_id

    @property
    def follow_latest(self) -> bool:
        return self._follow_latest

    def set_follow_latest(self, enabled: bool) -> None:
        selection_changed = False
        if enabled and self._items and self._selected_id != self._items[0].id:
            self._selected_id = self._items[0].id
            selection_changed = True
        if self._follow_latest == enabled:
            if selection_changed:
                self._notify_state_changed("selection")
            return
        self._follow_latest = enabled
        self._notify_state_changed("follow_latest")
        if selection_changed:
            self._notify_state_changed("selection")

    def toggle_follow_latest(self) -> bool:
        self.set_follow_latest(not self._follow_latest)
        return self._follow_latest

    @property
    def selected_notification(self) -> NotificationViewItem | None:
        if self._selected_id is None:
            return None
        for item in self._items:
            if item.id == self._selected_id:
                return item
        return None

    @property
    def selected_index(self) -> int | None:
        if self._selected_id is None:
            return None
        for idx, item in enumerate(self._items):
            if item.id == self._selected_id:
                return idx
        return None

    @property
    def target_note_id(self) -> str | None:
        selected = self.selected_notification
        if selected is None or selected.note is None:
            return None
        return selected.note.note_id

    def _oldest_raw_id(self) -> str | None:
        raw = self._model.notification_store.get_notifications(
            self._model.current_instance
        )
        return raw[-1].id if raw else None

    def should_auto_load_more(self) -> bool:
        """Return True when selection is near the tail and older notifications should load."""
        if not self.can_auto_load_more_from_scroll():
            return False
        idx = self.selected_index
        if idx is None:
            return False
        remaining = len(self._items) - 1 - idx
        return remaining <= self._auto_load_threshold

    def can_auto_load_more_from_scroll(self) -> bool:
        """Return True when scrolling near the bottom can safely trigger load_more."""
        if self._is_loading or not self._has_more or not self._model.is_logged_in:
            return False
        oldest_id = self._oldest_raw_id()
        if oldest_id is None or oldest_id == self._failed_auto_load_until_id:
            return False
        return True

    async def refresh(self, *, limit: int = 50) -> bool:
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        self._has_more = True
        self._failed_auto_load_until_id = None
        self._is_loading = True
        self._notify_state_changed("loading")
        try:
            await self._model.fetch_notifications(limit=limit)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def load_more(self, *, limit: int = 50) -> bool:
        if self._is_loading:
            return False
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        raw_before = self._model.notification_store.get_notifications(
            self._model.current_instance
        )
        if not raw_before:
            return await self.refresh(limit=limit)

        oldest_id = raw_before[-1].id
        before_count = len(raw_before)
        self._is_loading = True
        self._notify_state_changed("loading")
        try:
            after = await self._model.fetch_notifications(
                limit=limit,
                until_id=oldest_id,
            )
            self._failed_auto_load_until_id = None
            if len(after) <= before_count:
                self._has_more = False
            return True
        except MistError as exc:
            self._failed_auto_load_until_id = oldest_id
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    def toggle_filter(self, notif_type: NotificationType) -> None:
        if notif_type in self._enabled_types:
            self._enabled_types.remove(notif_type)
        else:
            self._enabled_types.add(notif_type)
        self._rebuild_items()
        self._notify_state_changed("filter")

    def enable_all_filters(self) -> None:
        self._enabled_types = set(NotificationType)
        self._rebuild_items()
        self._notify_state_changed("filter")

    def select_notification(self, notif_id: str | None) -> None:
        if notif_id is not None and not any(i.id == notif_id for i in self._items):
            return
        disabled_follow = False
        if notif_id is not None and self._follow_latest:
            self._follow_latest = False
            disabled_follow = True
        selection_changed = self._selected_id != notif_id
        if not selection_changed and not disabled_follow:
            return
        self._selected_id = notif_id
        if disabled_follow:
            self._notify_state_changed("follow_latest")
        if selection_changed:
            self._notify_state_changed("selection")

    def select_next(self) -> None:
        if not self._items:
            return
        idx = self.selected_index
        if idx is None:
            self.select_notification(self._items[0].id)
        elif idx + 1 < len(self._items):
            self.select_notification(self._items[idx + 1].id)

    def select_prev(self) -> None:
        if not self._items:
            return
        idx = self.selected_index
        if idx is None:
            self.select_notification(self._items[0].id)
        elif idx > 0:
            self.select_notification(self._items[idx - 1].id)

    async def renote_selected(self) -> bool:
        note_id = self.target_note_id
        if note_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False
        try:
            await self._model.renote(note_id)
            self._notify_info("timeline.renote_success")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    async def react_selected(self, reaction: str) -> bool:
        note_id = self.target_note_id
        if note_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False
        try:
            await self._model.react_to_note(note_id, reaction)
            self._notify_info("timeline.reaction_success", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def _rebuild_items(self) -> None:
        raw = self._model.notification_store.get_notifications(
            self._model.current_instance
        )
        filtered = [n for n in raw if n.type in self._enabled_types]
        self._items = [NotificationViewItem.from_notification(n) for n in filtered]
        if not self._items:
            self._selected_id = None
        elif self._follow_latest:
            self._selected_id = self._items[0].id
        elif self._selected_id is None or not any(
            i.id == self._selected_id for i in self._items
        ):
            self._selected_id = self._items[0].id

    def _on_store_event(self, event: StoreEvent) -> None:
        if isinstance(event, NotificationsUpdatedEvent):
            if event.instance == self._model.current_instance:
                self._rebuild_items()
                scope = "notifications" if self._is_loading else "notifications_stream"
                self._notify_state_changed(scope)
        elif isinstance(event, NotesUpsertedEvent):
            if event.instance != self._model.current_instance or not self._items:
                return
            changed_ids = set(event.note_ids)
            any_changed = False
            for idx, item in enumerate(self._items):
                if item.note is None:
                    continue
                matches = (
                    item.note.note_id in changed_ids
                    or (item.note.renote is not None and item.note.renote.note_id in changed_ids)
                    or (item.note.reply is not None and item.note.reply.note_id in changed_ids)
                )
                if not matches:
                    continue
                fresh = self._model.note_store.get_note(event.instance, item.note.note_id)
                if fresh is not None:
                    projected_note = NoteViewItem.from_note(fresh)
                    if projected_note != item.note:
                        self._items[idx] = replace(item, note=projected_note)
                        any_changed = True
            if any_changed:
                self._notify_state_changed("items")
        elif isinstance(event, NotesDeletedEvent):
            if event.instance == self._model.current_instance and self._items:
                tracked = {i.note.note_id for i in self._items if i.note is not None}
                if any(nid in tracked for nid in event.note_ids):
                    self._rebuild_items()
                    self._notify_state_changed("notifications_stream")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        self._selected_id = None
        self._has_more = True
        self._failed_auto_load_until_id = None
        self._rebuild_items()
        self._notify_state_changed("session")
