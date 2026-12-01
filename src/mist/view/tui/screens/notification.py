"""Textual NotificationScreen bound to NotificationViewModel."""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, ListItem, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import NotificationType
from mist.view.tui.widgets.note_widgets import NoteDetailPanel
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
    def __init__(self, item: NotificationViewItem, translator: Translator) -> None:
        super().__init__()
        self.notification_id = item.id
        self._item = item
        self._translator = translator

    def compose(self) -> ComposeResult:
        yield Static(self._render_summary(), markup=False)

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
    """Notification center with 6-category filter toggles and target note actions."""

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("r", "refresh_notifications", "Refresh"),
        Binding("j", "cursor_down", "Next", show=False),
        Binding("k", "cursor_up", "Prev", show=False),
    ]

    DEFAULT_CSS = """
    NotificationScreen {
        layout: vertical;
    }
    #ntf-toolbar, #ntf-filters {
        height: auto;
        padding: 0 1;
        background: $surface;
    }
    #ntf-filters {
        border-bottom: solid $primary;
    }
    #ntf-toolbar Button, #ntf-filters Button {
        margin-right: 1;
        min-width: 8;
    }
    #ntf-body {
        height: 1fr;
    }
    #ntf-list-pane {
        width: 45%;
        border-right: solid $primary;
    }
    #ntf-list {
        height: 1fr;
    }
    #ntf-empty {
        padding: 2;
        color: $text-muted;
    }
    #ntf-detail-pane {
        width: 55%;
        padding: 1 2;
    }
    #ntf-note-actions {
        height: auto;
        margin-bottom: 1;
    }
    #ntf-note-actions Button {
        margin-right: 1;
    }
    #ntf-note-detail {
        height: 1fr;
        border: tall transparent;
    }
    #ntf-note-detail:focus {
        border: tall $accent;
    }
    """

    def __init__(
        self,
        vm: NotificationViewModel,
        translator: Translator,
        *,
        on_react_note: Callable[[str], None],
        on_reply_note: Callable[[str], None],
        on_quote_note: Callable[[str], None],
        auto_load: bool = True,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_react_note = on_react_note
        self._on_reply_note = on_reply_note
        self._on_quote_note = on_quote_note
        self._auto_load = auto_load
        self._unsub: Callable[[], None] | None = None
        self._syncing_list = False
        self._list_sync_running = False
        self._list_sync_dirty = False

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
                yield Static(
                    self._translator.t("notification.empty"),
                    id="ntf-empty",
                    markup=False,
                )
                yield ListView(id="ntf-list")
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
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_filter_buttons()
        self._schedule_list_rebuild()
        if self._auto_load and self._vm.is_logged_in and not self._vm.notifications:
            self.run_worker(self._vm.refresh, exclusive=True, group="ntf_fetch")

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            self._render_filter_buttons()
            if event.scope == "selection":
                self._render_selected_detail()
            elif event.scope in ("notifications", "filter", "session"):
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
            btn.variant = "success" if ntype in enabled else "default"

    def _schedule_list_rebuild(self) -> None:
        self._list_sync_dirty = True
        if not self._list_sync_running:
            self._list_sync_running = True
            self.run_worker(self._drain_list_rebuild, exclusive=False, group="ntf_list")

    async def _drain_list_rebuild(self) -> None:
        try:
            while self._list_sync_dirty and self.is_attached:
                self._list_sync_dirty = False
                await self._rebuild_list()
        finally:
            self._list_sync_running = False

    async def _rebuild_list(self) -> None:
        if not self.is_attached:
            return
        items = self._vm.notifications
        empty = self.query_one("#ntf-empty", Static)
        list_view = self.query_one("#ntf-list", ListView)
        if not list_view.is_attached:
            return
        empty.display = len(items) == 0
        list_view.display = len(items) > 0

        self._syncing_list = True
        try:
            await list_view.clear()
            if not self.is_attached or not list_view.is_attached:
                return
            if items:
                await list_view.extend(
                    [_NotificationListItem(item, self._translator) for item in items]
                )
                idx = self._vm.selected_index
                if idx is not None and idx < len(list_view.children):
                    list_view.index = idx
        finally:
            self._syncing_list = False
        if self.is_attached:
            self._render_selected_detail()

    def _render_selected_detail(self) -> None:
        selected = self._vm.selected_notification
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

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if self._syncing_list or event.item is None:
            return
        if isinstance(event.item, _NotificationListItem):
            self._vm.select_notification(event.item.notification_id)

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

    def action_cursor_up(self) -> None:
        self._vm.select_prev()

    def action_go_back(self) -> None:
        self.app.pop_screen()
