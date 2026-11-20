"""UI-independent NotificationViewModel with category filters and note actions."""

from __future__ import annotations

from dataclasses import dataclass

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.domain import Notification, NotificationType
from mist.model.errors import ErrorCode, MistError
from mist.model.store import NotesUpsertedEvent, NotificationsUpdatedEvent, StoreEvent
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


class NotificationViewModel(BaseViewModel):
    """Manages notification list, category filtering, selection, and target note actions."""

    def __init__(self, model: AppModel) -> None:
        super().__init__()
        self._model = model
        self._enabled_types: set[NotificationType] = set(NotificationType)
        self._items: list[NotificationViewItem] = []
        self._selected_id: str | None = None
        self._is_loading: bool = False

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
    def enabled_types(self) -> frozenset[NotificationType]:
        return frozenset(self._enabled_types)

    @property
    def notifications(self) -> list[NotificationViewItem]:
        return list(self._items)

    @property
    def selected_notification_id(self) -> str | None:
        return self._selected_id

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

    async def refresh(self, *, limit: int = 50) -> bool:
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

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
        if self._selected_id == notif_id:
            return
        self._selected_id = notif_id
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
        elif self._selected_id is None or not any(
            i.id == self._selected_id for i in self._items
        ):
            self._selected_id = self._items[0].id

    def _on_store_event(self, event: StoreEvent) -> None:
        if isinstance(event, NotificationsUpdatedEvent):
            if event.instance == self._model.current_instance:
                self._rebuild_items()
                self._notify_state_changed("notifications")
        elif isinstance(event, NotesUpsertedEvent):
            if event.instance == self._model.current_instance and self._items:
                tracked = {i.note.note_id for i in self._items if i.note is not None}
                if any(nid in tracked for nid in event.note_ids):
                    self._rebuild_items()
                    self._notify_state_changed("notifications")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        self._selected_id = None
        self._rebuild_items()
        self._notify_state_changed("session")
