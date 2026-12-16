"""Textual NotificationScreen bound to NotificationViewModel."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Hashable
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, ListItem, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import NotificationType
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import NOTIFICATION_LIST_ITEM_CSS, NOTIFICATION_SCREEN_CSS
from mist.view.tui.widgets.note_widgets import (
    NoteDetailPanel,
    ScrollNotifyListView,
    apply_list_selection,
    sync_list_view_incremental,
)
from mist.view.tui.widgets.splitter import (
    DEFAULT_SPLIT_RATIO,
    SPLIT_STEP,
    PaneSplitter,
    clamp_split_ratio,
)
from mist.viewmodel.base import (
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.notification import (
    FILTERABLE_NOTIFICATION_TYPES,
    NotificationViewItem,
    NotificationViewModel,
)


class _NotificationListItem(ListItem):
    DEFAULT_CSS = NOTIFICATION_LIST_ITEM_CSS

    def __init__(self, item: NotificationViewItem, translator: Translator) -> None:
        super().__init__()
        self.notification_id = item.id
        self._item = item
        self._translator = translator
        self._label: Static | None = None

    def compose(self) -> ComposeResult:
        self._label = Static(self._render_summary(), markup=False)
        yield self._label

    def update_item(self, item: NotificationViewItem) -> None:
        self._item = item
        self.notification_id = item.id
        if self._label is not None and self._label.is_mounted:
            self._label.update(self._render_summary())

    def _render_summary(self) -> Text:
        item = self._item
        kind = self._translator.t(f"notification.type.{item.type.value}")
        out = Text()
        out.append(f"[{kind}] ", style="bold cyan")
        if item.type is NotificationType.FOLLOW:
            out.append(
                self._translator.t("notification.summary_follow", actor=item.actor_display_name)
            )
        elif item.type is NotificationType.REACTION:
            out.append(
                self._translator.t(
                    "notification.summary_reaction",
                    actor=item.actor_display_name,
                    reaction=item.reaction or "?",
                )
            )
        else:
            out.append(
                self._translator.t(
                    "notification.summary_note",
                    actor=item.actor_display_name,
                    kind=kind,
                )
            )
        if item.note and item.note.text:
            compact = " ".join(item.note.text.splitlines()).strip()
            preview = compact if len(compact) <= 60 else compact[:59] + "…"
            out.append(f"\n{preview}", style="dim")
        return out


class NotificationScreen(Screen[None]):
    """Notification center with filters, resizable splitter, dividers, and infinite scroll."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "go_back", "Back"),
        Binding("r", "refresh_notifications", "Refresh"),
        Binding("j", "cursor_down", "Next", show=False),
        Binding("k", "cursor_up", "Prev", show=False),
        Binding("[", "shrink_split", "Narrow Left", show=False),
        Binding("]", "expand_split", "Widen Left", show=False),
        Binding("t", "toggle_follow_latest", "Follow Top", show=False),
    ]

    _BINDING_KEYS: ClassVar[dict[str, str]] = {
        "go_back": "binding.back",
        "refresh_notifications": "binding.refresh",
        "cursor_down": "binding.next",
        "cursor_up": "binding.prev",
        "shrink_split": "binding.shrink_split",
        "expand_split": "binding.expand_split",
        "toggle_follow_latest": "binding.follow_latest",
    }

    DEFAULT_CSS = NOTIFICATION_SCREEN_CSS
    _STREAM_SYNC_COOLDOWN_SECONDS = 0.08

    def __init__(
        self,
        vm: NotificationViewModel,
        translator: Translator,
        *,
        on_react_note: Callable[[str], None],
        on_reply_note: Callable[[str], None],
        on_quote_note: Callable[[str], None],
        initial_split_ratio: float = DEFAULT_SPLIT_RATIO,
        on_split_ratio_changed: Callable[[float], None] | None = None,
        auto_load: bool = True,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_react_note = on_react_note
        self._on_reply_note = on_reply_note
        self._on_quote_note = on_quote_note
        self._split_ratio = clamp_split_ratio(initial_split_ratio)
        self._on_split_ratio_changed = on_split_ratio_changed
        self._auto_load = auto_load
        self._unsub: Callable[[], None] | None = None
        self._rendered_signature: tuple[tuple[str, Hashable], ...] = ()
        self._syncing_list = False
        self._list_sync_running = False
        self._list_sync_dirty = False
        self._list_sync_force = False
        self._list_sync_immediate = False
        self._last_stream_sync_at = 0.0
        self._initial_focus_done = False
        self._last_follow_btn_state: tuple[bool, str] | None = None
        self._last_rendered_selected: NotificationViewItem | None = None
        self._has_rendered_detail = False
        self._last_highlighted_index: int | None = None

    @property
    def split_ratio(self) -> float:
        return self._split_ratio

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="ntf-toolbar"):
            yield Button(self._translator.t("common.back"), id="btn-back")
            yield Button(
                self._translator.t("notification.refresh"),
                id="btn-ntf-refresh",
                variant="primary",
            )
            yield Button(self._translator.t("common.all"), id="btn-filter-all")
        with Horizontal(id="ntf-filters"):
            for ntype in FILTERABLE_NOTIFICATION_TYPES:
                yield Button(
                    self._translator.t(f"notification.type.{ntype.value}"),
                    id=f"btn-filter-{ntype.value}",
                )
        with Horizontal(id="ntf-body"):
            with Vertical(id="ntf-list-pane"):
                with Horizontal(id="ntf-list-header"):
                    yield Button(
                        self._translator.t("list.follow_latest_off"),
                        id="btn-ntf-follow-latest",
                        compact=True,
                    )
                yield Static(
                    self._translator.t("notification.empty"),
                    id="ntf-empty",
                    markup=False,
                )
                yield ScrollNotifyListView(
                    on_near_bottom=self._on_list_scrolled_near_bottom,
                    on_near_top=self._on_list_scrolled_near_top,
                    id="ntf-list",
                )
            yield PaneSplitter(
                on_resize=self._apply_split_ratio,
                on_drag_end=self._persist_split_ratio,
                id="ntf-splitter",
            )
            with Vertical(id="ntf-detail-pane"):
                yield Static("", id="ntf-header-summary", markup=False)
                with Horizontal(id="ntf-note-actions"):
                    yield Button(
                        self._translator.t("timeline.action_renote"),
                        id="btn-ntf-rn",
                    )
                    yield Button(
                        self._translator.t("timeline.action_react"),
                        id="btn-ntf-react",
                    )
                    yield Button(
                        self._translator.t("timeline.action_reply"),
                        id="btn-ntf-reply",
                    )
                    yield Button(
                        self._translator.t("timeline.action_quote"),
                        id="btn-ntf-quote",
                    )
                yield NoteDetailPanel(self._translator, id="ntf-note-detail")
        yield Footer()

    def on_mount(self) -> None:
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._apply_split_ratio(self._split_ratio)
        self._render_filter_buttons()
        self._render_follow_latest_button()
        self._schedule_list_rebuild(force=True)
        if self._auto_load and self._vm.is_logged_in and not self._vm.notifications:
            self.run_worker(self._vm.refresh, exclusive=True, group="ntf_fetch")

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            if event.scope == "selection":
                self._sync_selection_only(scroll_to_selection=True)
            elif event.scope == "follow_latest":
                self._render_follow_latest_button()
                self._sync_selection_only(scroll_to_selection=self._vm.follow_latest)
            elif event.scope in ("notifications_stream", "items"):
                self._schedule_list_rebuild(stream_burst=True)
            elif event.scope == "filter":
                self._render_filter_buttons()
                self._schedule_list_rebuild()
            elif event.scope in ("notifications", "session"):
                self._render_filter_buttons()
                self._render_follow_latest_button()
                self._schedule_list_rebuild()
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")

    def _render_filter_buttons(self) -> None:
        enabled = self._vm.enabled_types
        for ntype in FILTERABLE_NOTIFICATION_TYPES:
            btn = self.query_one(f"#btn-filter-{ntype.value}", Button)
            want_variant = "success" if ntype in enabled else "default"
            if btn.variant != want_variant:
                btn.variant = want_variant

    def _render_follow_latest_button(self) -> None:
        follow_state = (self._vm.follow_latest, self._translator.lang)
        if follow_state == self._last_follow_btn_state:
            return
        self._last_follow_btn_state = follow_state
        btn = self.query_one("#btn-ntf-follow-latest", Button)
        btn.variant = "success" if self._vm.follow_latest else "default"
        btn.label = self._translator.t(
            "list.follow_latest_on" if self._vm.follow_latest else "list.follow_latest_off"
        )

    def _schedule_list_rebuild(self, *, force: bool = False, stream_burst: bool = False) -> None:
        self._list_sync_dirty = True
        self._list_sync_force = self._list_sync_force or force
        if not stream_burst:
            self._list_sync_immediate = True
        if not self._list_sync_running:
            self._list_sync_running = True
            self.run_worker(self._drain_list_rebuild, exclusive=False, group="ntf_list")

    async def _drain_list_rebuild(self) -> None:
        try:
            while self._list_sync_dirty and self.is_attached:
                immediate = self._list_sync_immediate or self._list_sync_force
                if not immediate:
                    elapsed = time.monotonic() - self._last_stream_sync_at
                    remaining = self._STREAM_SYNC_COOLDOWN_SECONDS - elapsed
                    if remaining > 0:
                        await asyncio.sleep(remaining)
                        if not self.is_attached:
                            break
                force = self._list_sync_force
                was_stream = not (self._list_sync_immediate or force)
                self._list_sync_dirty = False
                self._list_sync_force = False
                self._list_sync_immediate = False
                await self._rebuild_list(force=force)
                if was_stream:
                    self._last_stream_sync_at = time.monotonic()
                else:
                    self._last_stream_sync_at = 0.0
        finally:
            self._list_sync_running = False

    async def _rebuild_list(self, *, force: bool = False) -> None:
        if not self.is_attached:
            return
        items = self._vm.notifications
        signatures: tuple[tuple[str, Hashable], ...] = tuple(
            (
                item.id,
                (
                    item.type,
                    item.reaction,
                    (item.note.note_id, item.note.reactions, item.note.my_reaction, item.note.text)
                    if item.note is not None
                    else None,
                ),
            )
            for item in items
        )
        empty = self.query_one("#ntf-empty", Static)
        list_view = self.query_one("#ntf-list", ListView)
        if not list_view.is_attached:
            return
        empty.display = len(items) == 0
        list_view.display = len(items) > 0

        self._syncing_list = True
        try:
            self._rendered_signature = await sync_list_view_incremental(
                list_view,
                items,
                signatures,
                self._rendered_signature,
                make_widget=lambda item: _NotificationListItem(item, self._translator),
                selected_index=self._vm.selected_index,
                force_refresh_text=force,
                follow_latest=self._vm.follow_latest,
            )
        finally:
            self._syncing_list = False

        if not self.is_attached or not list_view.is_attached:
            return
        self._render_follow_latest_button()
        self._render_selected_detail()
        if items and not self._initial_focus_done:
            self._initial_focus_done = True
            list_view.focus()

    def _sync_selection_only(self, *, scroll_to_selection: bool = False) -> None:
        list_view = self.query_one("#ntf-list", ListView)
        self._syncing_list = True
        try:
            apply_list_selection(
                list_view,
                self._vm.selected_index,
                scroll_to_selection=scroll_to_selection,
            )
        finally:
            self._syncing_list = False
        self._render_selected_detail()

    def _render_selected_detail(self) -> None:
        selected = self._vm.selected_notification
        if self._has_rendered_detail and selected == self._last_rendered_selected:
            return
        self._has_rendered_detail = True
        self._last_rendered_selected = selected

        header = self.query_one("#ntf-header-summary", Static)
        detail = self.query_one("#ntf-note-detail", NoteDetailPanel)
        actions = self.query_one("#ntf-note-actions", Horizontal)

        if selected is None:
            header.update(self._translator.t("notification.select_prompt"))
            detail.show_note(None)
            actions.display = False
            return

        kind = self._translator.t(f"notification.type.{selected.type.value}")
        summary = f"[{kind}] {selected.actor_display_name} {selected.actor_acct}"
        if selected.reaction:
            summary += f"  ({selected.reaction})"
        header.update(summary)
        detail.show_note(selected.note)
        actions.display = selected.note is not None

    def _maybe_auto_load_more(self, *, from_scroll: bool = False) -> None:
        should_load = (
            self._vm.can_auto_load_more_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_more()
        )
        if should_load:
            self.run_worker(self._vm.load_more, exclusive=True, group="ntf_fetch")

    def _maybe_auto_load_newer(self, *, from_scroll: bool = False) -> None:
        should_load = (
            self._vm.can_auto_load_newer_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_newer()
        )
        if should_load:
            self._vm.load_newer()

    def _on_list_scrolled_near_bottom(self) -> None:
        if not self._syncing_list:
            self._maybe_auto_load_more(from_scroll=True)

    def _on_list_scrolled_near_top(self) -> None:
        if not self._syncing_list:
            self._maybe_auto_load_newer(from_scroll=True)

    def _apply_split_ratio(self, ratio: float) -> None:
        clamped = clamp_split_ratio(ratio)
        self._split_ratio = clamped
        left_pane = self.query_one("#ntf-list-pane", Vertical)
        left_pane.styles.width = f"{round(clamped * 100)}%"

    def _persist_split_ratio(self) -> None:
        if self._on_split_ratio_changed is not None:
            self._on_split_ratio_changed(self._split_ratio)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if self._syncing_list or event.item is None:
            return
        if isinstance(event.item, _NotificationListItem):
            prev_idx = self._last_highlighted_index
            self._vm.select_notification(event.item.notification_id)
            cur_idx = self._vm.selected_index
            self._last_highlighted_index = cur_idx
            if prev_idx is not None and cur_idx is not None and cur_idx < prev_idx:
                self._maybe_auto_load_newer()
            else:
                self._maybe_auto_load_more()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _NotificationListItem):
            self._vm.select_notification(event.item.notification_id)
            self._last_highlighted_index = self._vm.selected_index
            self._maybe_auto_load_more()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-back":
            self.action_go_back()
        elif btn_id == "btn-ntf-refresh":
            self.action_refresh_notifications()
        elif btn_id == "btn-filter-all":
            self._vm.enable_all_filters()
        elif btn_id.startswith("btn-filter-"):
            raw = btn_id.removeprefix("btn-filter-")
            self._vm.toggle_filter(NotificationType.parse(raw))
        elif btn_id == "btn-ntf-follow-latest":
            self.action_toggle_follow_latest()
        elif btn_id == "btn-ntf-rn":
            self.run_worker(self._vm.renote_selected, exclusive=True, group="ntf_act")
        elif btn_id == "btn-ntf-react" and self._vm.target_note_id:
            self._on_react_note(self._vm.target_note_id)
        elif btn_id == "btn-ntf-reply" and self._vm.target_note_id:
            self._on_reply_note(self._vm.target_note_id)
        elif btn_id == "btn-ntf-quote" and self._vm.target_note_id:
            self._on_quote_note(self._vm.target_note_id)

    def action_refresh_notifications(self) -> None:
        self.run_worker(self._vm.refresh, exclusive=True, group="ntf_fetch")

    def action_cursor_down(self) -> None:
        self._vm.select_next()
        self._maybe_auto_load_more()

    def action_cursor_up(self) -> None:
        self._vm.select_prev()
        self._maybe_auto_load_newer()

    def action_shrink_split(self) -> None:
        self._apply_split_ratio(self._split_ratio - SPLIT_STEP)
        self._persist_split_ratio()

    def action_expand_split(self) -> None:
        self._apply_split_ratio(self._split_ratio + SPLIT_STEP)
        self._persist_split_ratio()

    def action_toggle_follow_latest(self) -> None:
        self._vm.toggle_follow_latest()

    def action_go_back(self) -> None:
        self.app.pop_screen()
