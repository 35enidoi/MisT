"""UI-independent TimelineViewModel supporting note lists and selected_note_id."""

from __future__ import annotations

from dataclasses import dataclass

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.domain import Note, TimelineType, Visibility
from mist.model.errors import ErrorCode, MistError
from mist.model.store import (
    NotesDeletedEvent,
    NotesUpsertedEvent,
    StoreEvent,
    TimelineUpdatedEvent,
)
from mist.model.streaming import StreamStatus, StreamStatusEvent
from mist.viewmodel.base import BaseViewModel


def nyaize(text: str) -> str:
    """Apply Misskey cat-speak conversion for users with isCat=True."""
    return text.replace("な", "にゃ").replace("ナ", "ニャ")


@dataclass(frozen=True, slots=True)
class NoteViewItem:
    """View-friendly structured representation of a Note (no layout/width logic)."""

    note_id: str
    instance: str
    created_at: str
    author_display_name: str
    author_acct: str
    is_bot: bool
    is_cat: bool
    badge_roles: tuple[str, ...]
    cw: str | None
    text: str | None
    visibility: Visibility
    is_pure_renote: bool
    is_quote: bool
    is_reply: bool
    renote: NoteViewItem | None
    reply: NoteViewItem | None
    file_count: int
    renote_count: int
    replies_count: int
    reactions: tuple[tuple[str, int], ...]
    my_reaction: str | None

    @classmethod
    def from_note(cls, note: Note, *, _depth: int = 0) -> NoteViewItem:
        raw_text = note.text
        display_text = (
            nyaize(raw_text) if (raw_text is not None and note.user.is_cat) else raw_text
        )
        display_cw = (
            nyaize(note.cw) if (note.cw is not None and note.user.is_cat) else note.cw
        )
        cleaned_reactions = tuple(
            (key.replace("@.", ""), count) for key, count in note.reactions.items()
        )
        renote_item = (
            cls.from_note(note.renote, _depth=_depth + 1)
            if (note.renote is not None and _depth < 2)
            else None
        )
        reply_item = (
            cls.from_note(note.reply, _depth=_depth + 1)
            if (note.reply is not None and _depth < 2)
            else None
        )
        return cls(
            note_id=note.id,
            instance=note.instance,
            created_at=note.created_at,
            author_display_name=note.user.display_name,
            author_acct=note.user.acct(note.instance),
            is_bot=note.user.is_bot,
            is_cat=note.user.is_cat,
            badge_roles=tuple(r.name for r in note.user.badge_roles if r.name),
            cw=display_cw,
            text=display_text,
            visibility=note.visibility,
            is_pure_renote=note.is_pure_renote,
            is_quote=note.is_quote,
            is_reply=note.is_reply,
            renote=renote_item,
            reply=reply_item,
            file_count=len(note.files),
            renote_count=note.renote_count,
            replies_count=note.replies_count,
            reactions=cleaned_reactions,
            my_reaction=note.my_reaction,
        )


DEFAULT_AUTO_LOAD_THRESHOLD = 5


class TimelineViewModel(BaseViewModel):
    """Manages timeline selection, note list projection, and selected_note_id cursor."""

    def __init__(
        self,
        model: AppModel,
        *,
        auto_load_threshold: int = DEFAULT_AUTO_LOAD_THRESHOLD,
    ) -> None:
        super().__init__()
        self._model = model
        self._auto_load_threshold = max(0, auto_load_threshold)
        self._current_timeline: TimelineType = (
            TimelineType.HOME if model.is_logged_in else TimelineType.LOCAL
        )
        self._selected_note_id: str | None = None
        self._follow_latest: bool = False
        self._is_loading: bool = False
        self._has_more: bool = True
        self._failed_auto_load_until_id: str | None = None
        self._items: list[NoteViewItem] = []

        self._track_subscription(
            model.note_store.events.subscribe(self._on_store_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )
        self._track_subscription(
            model.streaming.events.subscribe(self._on_stream_event)
        )
        self._model.set_streaming_timeline(self._current_timeline)
        self._rebuild_items()

    @property
    def current_timeline(self) -> TimelineType:
        return self._current_timeline

    @property
    def available_timelines(self) -> tuple[TimelineType, ...]:
        return (
            TimelineType.HOME,
            TimelineType.LOCAL,
            TimelineType.HYBRID,
            TimelineType.GLOBAL,
        )

    @property
    def current_instance(self) -> str:
        return self._model.current_instance

    @property
    def is_logged_in(self) -> bool:
        return self._model.is_logged_in

    @property
    def current_account_label(self) -> str | None:
        account = self._model.current_account
        return account.label if account is not None else None

    @property
    def is_loading(self) -> bool:
        return self._is_loading

    @property
    def stream_status(self) -> StreamStatus:
        return self._model.streaming.status

    @property
    def has_more(self) -> bool:
        return self._has_more

    @property
    def auto_load_threshold(self) -> int:
        return self._auto_load_threshold

    @property
    def notes(self) -> list[NoteViewItem]:
        return list(self._items)

    @property
    def selected_note_id(self) -> str | None:
        return self._selected_note_id

    @property
    def follow_latest(self) -> bool:
        return self._follow_latest

    def set_follow_latest(self, enabled: bool) -> None:
        selection_changed = False
        if enabled and self._items and self._selected_note_id != self._items[0].note_id:
            self._selected_note_id = self._items[0].note_id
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
    def selected_note(self) -> NoteViewItem | None:
        if self._selected_note_id is None:
            return None
        for item in self._items:
            if item.note_id == self._selected_note_id:
                return item
        return None

    @property
    def target_note_id(self) -> str | None:
        """Effective note ID for actions (unwraps pure renotes to the original note)."""
        item = self.selected_note
        if item is None:
            return None
        if item.is_pure_renote and item.renote is not None:
            return item.renote.note_id
        return item.note_id

    @property
    def selected_index(self) -> int | None:
        if self._selected_note_id is None:
            return None
        for idx, item in enumerate(self._items):
            if item.note_id == self._selected_note_id:
                return idx
        return None

    def can_select_timeline(self, timeline: TimelineType) -> bool:
        return not timeline.requires_auth or self._model.is_logged_in

    def ensure_logged_in(self) -> bool:
        """Check auth state and emit AUTH_REQUIRED error feedback when logged out."""
        if self._model.is_logged_in:
            return True
        self._notify_error(ErrorCode.AUTH_REQUIRED)
        return False

    def should_auto_load_more(self) -> bool:
        """Return True when selection is near the tail and older notes should be fetched."""
        if not self.can_auto_load_more_from_scroll():
            return False
        idx = self.selected_index
        if idx is None:
            return False
        remaining = len(self._items) - 1 - idx
        return remaining <= self._auto_load_threshold

    def can_auto_load_more_from_scroll(self) -> bool:
        """Return True when scrolling near the bottom can trigger load_more safely."""
        if self._is_loading or not self._has_more or not self._items:
            return False
        if not self.can_select_timeline(self._current_timeline):
            return False
        oldest_id = self._items[-1].note_id
        if self._failed_auto_load_until_id == oldest_id:
            return False
        return True

    async def refresh(self, *, limit: int = 30) -> bool:
        if not self.can_select_timeline(self._current_timeline):
            self._notify_error(
                ErrorCode.AUTH_REQUIRED,
                timeline=self._current_timeline.value,
            )
            return False

        self._has_more = True
        self._failed_auto_load_until_id = None
        self._is_loading = True
        self._notify_state_changed("loading")
        try:
            await self._model.fetch_timeline(self._current_timeline, limit=limit)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def load_more(self, *, limit: int = 30) -> bool:
        if self._is_loading:
            return False
        if not self._items:
            return await self.refresh(limit=limit)
        if not self.can_select_timeline(self._current_timeline):
            self._notify_error(
                ErrorCode.AUTH_REQUIRED,
                timeline=self._current_timeline.value,
            )
            return False

        oldest_id = self._items[-1].note_id
        before_count = len(self._items)
        self._is_loading = True
        self._notify_state_changed("loading")
        try:
            await self._model.fetch_timeline(
                self._current_timeline,
                limit=limit,
                until_id=oldest_id,
            )
            self._failed_auto_load_until_id = None
            if len(self._items) <= before_count:
                self._has_more = False
            return True
        except MistError as exc:
            self._failed_auto_load_until_id = oldest_id
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def switch_timeline(
        self,
        timeline: TimelineType,
        *,
        auto_refresh: bool = True,
    ) -> bool:
        if not self.can_select_timeline(timeline):
            self._notify_error(ErrorCode.AUTH_REQUIRED, timeline=timeline.value)
            return False

        self._current_timeline = timeline
        self._selected_note_id = None
        self._has_more = True
        self._failed_auto_load_until_id = None
        self._model.set_streaming_timeline(timeline)
        self._rebuild_items()
        self._notify_state_changed("timeline")

        if auto_refresh:
            return await self.refresh()
        return True

    def select_note(self, note_id: str | None) -> None:
        if note_id is not None and not any(i.note_id == note_id for i in self._items):
            return
        disabled_follow = False
        if note_id is not None and self._follow_latest:
            self._follow_latest = False
            disabled_follow = True
        selection_changed = self._selected_note_id != note_id
        if not selection_changed and not disabled_follow:
            return
        self._selected_note_id = note_id
        if selection_changed and self._model.streaming.is_active:
            target = self.target_note_id
            captured = self._model.streaming.captured_note_ids
            if (note_id and note_id not in captured) or (target and target not in captured):
                self._sync_captured_notes()
        if disabled_follow:
            self._notify_state_changed("follow_latest")
        if selection_changed:
            self._notify_state_changed("selection")

    def select_next(self) -> None:
        if not self._items:
            return
        idx = self.selected_index
        if idx is None:
            self.select_note(self._items[0].note_id)
        elif idx + 1 < len(self._items):
            self.select_note(self._items[idx + 1].note_id)

    def select_prev(self) -> None:
        if not self._items:
            return
        idx = self.selected_index
        if idx is None:
            self.select_note(self._items[0].note_id)
        elif idx > 0:
            self.select_note(self._items[idx - 1].note_id)

    async def renote_selected(self) -> bool:
        target_id = self.target_note_id
        if target_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False
        try:
            await self._model.renote(target_id)
            self._notify_info("timeline.renote_success")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    async def react_selected(self, reaction: str) -> bool:
        target_id = self.target_note_id
        if target_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False
        return await self.react_to_note(target_id, reaction)

    async def react_to_note(self, note_id: str, reaction: str) -> bool:
        try:
            await self._model.react_to_note(note_id, reaction)
            self._notify_info("timeline.reaction_success", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def _apply_selection_invariant(self) -> None:
        if not self._items:
            self._selected_note_id = None
        elif self._follow_latest:
            self._selected_note_id = self._items[0].note_id
        elif self._selected_note_id is None or not any(
            i.note_id == self._selected_note_id for i in self._items
        ):
            self._selected_note_id = self._items[0].note_id

    def _rebuild_items(self) -> None:
        raw_notes = self._model.note_store.get_timeline_notes(
            self._model.current_instance,
            self._current_timeline,
        )
        self._items = [NoteViewItem.from_note(n) for n in raw_notes]
        self._apply_selection_invariant()
        self._sync_captured_notes()

    def _sync_captured_notes(self) -> None:
        if not self._model.streaming.is_active:
            return
        ordered_ids: list[str] = []
        target = self.target_note_id
        if target:
            ordered_ids.append(target)
        if self._selected_note_id:
            ordered_ids.append(self._selected_note_id)
        for item in self._items:
            ordered_ids.append(item.note_id)
            if item.renote is not None:
                ordered_ids.append(item.renote.note_id)
            if item.reply is not None:
                ordered_ids.append(item.reply.note_id)
            if len(ordered_ids) >= 60:
                break
        self._model.sync_captured_notes(ordered_ids)

    def _on_store_event(self, event: StoreEvent) -> None:
        if isinstance(event, TimelineUpdatedEvent):
            if (
                event.instance != self._model.current_instance
                or event.timeline != self._current_timeline
            ):
                return
            current_ids = tuple(i.note_id for i in self._items)
            if event.note_ids == current_ids:
                return

            delta = len(event.note_ids) - len(current_ids)
            if current_ids and delta > 0 and event.note_ids[delta:] == current_ids:
                # O(k) fast path for live streaming head prepends
                new_items: list[NoteViewItem] = []
                for nid in event.note_ids[:delta]:
                    fetched = self._model.note_store.get_note(event.instance, nid)
                    if fetched is None:
                        new_items = []
                        break
                    new_items.append(NoteViewItem.from_note(fetched))
                if len(new_items) == delta:
                    self._items = new_items + self._items
                    self._apply_selection_invariant()
                    self._sync_captured_notes()
                    scope = "timeline" if self._is_loading else "timeline_stream"
                    self._notify_state_changed(scope)
                    return

            if current_ids and delta > 0 and event.note_ids[: len(current_ids)] == current_ids:
                # O(k) fast path for paginated tail appends (`load_more`)
                tail_items: list[NoteViewItem] = []
                for nid in event.note_ids[len(current_ids) :]:
                    fetched = self._model.note_store.get_note(event.instance, nid)
                    if fetched is None:
                        tail_items = []
                        break
                    tail_items.append(NoteViewItem.from_note(fetched))
                if len(tail_items) == delta:
                    self._items.extend(tail_items)
                    self._apply_selection_invariant()
                    self._sync_captured_notes()
                    self._notify_state_changed("timeline")
                    return

            self._rebuild_items()
            scope = "timeline" if self._is_loading else "timeline_stream"
            self._notify_state_changed(scope)
        elif isinstance(event, NotesUpsertedEvent):
            if event.instance != self._model.current_instance or not self._items:
                return
            changed_ids = set(event.note_ids)
            any_changed = False
            for idx, item in enumerate(self._items):
                matches = (
                    item.note_id in changed_ids
                    or (item.renote is not None and item.renote.note_id in changed_ids)
                    or (item.reply is not None and item.reply.note_id in changed_ids)
                )
                if not matches:
                    continue
                fresh = self._model.note_store.get_note(event.instance, item.note_id)
                if fresh is not None:
                    projected = NoteViewItem.from_note(fresh)
                    if projected != item:
                        self._items[idx] = projected
                        any_changed = True
            if any_changed:
                self._notify_state_changed("items")
        elif isinstance(event, NotesDeletedEvent):
            if event.instance != self._model.current_instance or not self._items:
                return
            deleted_ids = set(event.note_ids)
            any_changed = False
            updated_items: list[NoteViewItem] = []
            for item in self._items:
                if item.note_id in deleted_ids:
                    any_changed = True
                    continue
                nested_hit = (
                    (item.renote is not None and item.renote.note_id in deleted_ids)
                    or (item.reply is not None and item.reply.note_id in deleted_ids)
                )
                if nested_hit:
                    fresh = self._model.note_store.get_note(event.instance, item.note_id)
                    if fresh is not None:
                        updated_items.append(NoteViewItem.from_note(fresh))
                        any_changed = True
                        continue
                updated_items.append(item)
            if any_changed:
                self._items = updated_items
                self._apply_selection_invariant()
                self._sync_captured_notes()
                self._notify_state_changed("timeline_stream")

    def _on_session_event(self, event: SessionChangedEvent) -> None:
        if event.reason in ("instance_changed", "account_changed", "logged_out"):
            if not self._model.is_logged_in and self._current_timeline.requires_auth:
                self._current_timeline = TimelineType.LOCAL
            elif event.reason == "account_changed" and self._model.is_logged_in:
                self._current_timeline = TimelineType.HOME
            self._selected_note_id = None
            self._has_more = True
            self._failed_auto_load_until_id = None
            self._model.set_streaming_timeline(self._current_timeline)
            self._rebuild_items()
            self._notify_state_changed("session")

    def _on_stream_event(self, event: StreamStatusEvent) -> None:
        if event.status in (StreamStatus.CONNECTING, StreamStatus.CONNECTED):
            self._sync_captured_notes()
        self._notify_state_changed("stream")
