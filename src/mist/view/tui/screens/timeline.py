"""Textual TimelineScreen bound to TimelineViewModel via Observer."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import TimelineType
from mist.view.tui.widgets.note_widgets import NoteDetailPanel, NoteListItem
from mist.viewmodel.base import (
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.timeline import TimelineViewModel


class TimelineScreen(Screen[None]):
    """Main timeline screen: scrollable note list + selected note detail panel."""

    BINDINGS = [
        Binding("r", "refresh_tl", "Refresh"),
        Binding("m", "load_more", "More"),
        Binding("c", "open_config", "Config"),
        Binding("1", "tl_htl", "HTL"),
        Binding("2", "tl_ltl", "LTL"),
        Binding("3", "tl_stl", "STL"),
        Binding("4", "tl_gtl", "GTL"),
        Binding("j", "cursor_down", "Next", show=False),
        Binding("k", "cursor_up", "Prev", show=False),
        Binding("q", "quit_app", "Quit"),
    ]

    DEFAULT_CSS = """
    TimelineScreen {
        layout: vertical;
    }
    #tl-toolbar {
        height: auto;
        padding: 0 1;
        background: $surface;
        border-bottom: solid $primary;
    }
    #tl-toolbar Button {
        margin-right: 1;
        min-width: 7;
    }
    #tl-status {
        height: 1;
        padding: 0 1;
        background: $panel;
        color: $text-muted;
    }
    #tl-body {
        height: 1fr;
    }
    #note-list-pane {
        width: 45%;
        border-right: solid $primary;
    }
    #note-list {
        height: 1fr;
    }
    #note-list-empty {
        padding: 2;
        color: $text-muted;
    }
    #note-detail-pane {
        width: 55%;
        padding: 1 2;
    }
    """

    def __init__(
        self,
        vm: TimelineViewModel,
        translator: Translator,
        *,
        on_open_config: Callable[[], None],
        auto_load: bool = True,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_open_config = on_open_config
        self._auto_load = auto_load
        self._unsub: Callable[[], None] | None = None
        self._rendered_note_signature: tuple[tuple[str, int, str | None], ...] = ()
        self._syncing_list = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="tl-toolbar"):
            yield Button("HTL", id="btn-tl-HTL")
            yield Button("LTL", id="btn-tl-LTL")
            yield Button("STL", id="btn-tl-STL")
            yield Button("GTL", id="btn-tl-GTL")
            yield Button(self._translator.t("timeline.refresh"), id="btn-refresh", variant="primary")
            yield Button(self._translator.t("timeline.load_more"), id="btn-load-more")
            yield Button(self._translator.t("timeline.config"), id="btn-config")
        yield Static("", id="tl-status", markup=False)
        with Horizontal(id="tl-body"):
            with Vertical(id="note-list-pane"):
                yield Static(
                    self._translator.t("timeline.empty"),
                    id="note-list-empty",
                    markup=False,
                )
                yield ListView(id="note-list")
            yield NoteDetailPanel(self._translator, id="note-detail-pane")
        yield Footer()

    def on_mount(self) -> None:
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_chrome()
        self.run_worker(partial(self._sync_note_list, force=True), exclusive=True, group="list_sync")
        if self._auto_load and not self._vm.notes:
            self.run_worker(self._vm.refresh, exclusive=True, group="tl_fetch")

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        self.refresh_translations()
        self._render_chrome()
        self.run_worker(partial(self._sync_note_list, force=True), exclusive=True, group="list_sync")

    def refresh_translations(self) -> None:
        self.query_one("#btn-refresh", Button).label = self._translator.t("timeline.refresh")
        self.query_one("#btn-load-more", Button).label = self._translator.t("timeline.load_more")
        self.query_one("#btn-config", Button).label = self._translator.t("timeline.config")
        self.query_one("#note-list-empty", Static).update(self._translator.t("timeline.empty"))
        self.query_one("#note-detail-pane", NoteDetailPanel).refresh_translations()
        self._render_chrome()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            self._render_chrome()
            if event.scope == "selection":
                self._sync_selection_only()
            elif event.scope in ("timeline", "session", "state"):
                self.run_worker(self._sync_note_list, exclusive=True, group="list_sync")
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")

    def _render_chrome(self) -> None:
        account_str = (
            self._vm.current_account_label
            if self._vm.current_account_label
            else self._translator.t("common.guest")
        )
        loading_str = (
            " | " + self._translator.t("common.loading") if self._vm.is_loading else ""
        )
        status_text = self._translator.t(
            "timeline.status_bar",
            tl=self._vm.current_timeline.value,
            instance=self._vm.current_instance,
            account=account_str,
            count=len(self._vm.notes),
            loading=loading_str,
        )
        self.query_one("#tl-status", Static).update(status_text)

        for tl in self._vm.available_timelines:
            btn = self.query_one(f"#btn-tl-{tl.value}", Button)
            btn.variant = "success" if tl == self._vm.current_timeline else "default"
            lock_prefix = "" if self._vm.can_select_timeline(tl) else "🔒"
            btn.label = f"{lock_prefix}{tl.value}"

        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)

    async def _sync_note_list(self, *, force: bool = False) -> None:
        notes = self._vm.notes
        signature = tuple(
            (n.note_id, sum(c for _, c in n.reactions), n.my_reaction) for n in notes
        )
        empty_widget = self.query_one("#note-list-empty", Static)
        list_view = self.query_one("#note-list", ListView)

        empty_widget.display = len(notes) == 0
        list_view.display = len(notes) > 0

        if force or signature != self._rendered_note_signature:
            self._syncing_list = True
            try:
                await list_view.clear()
                if notes:
                    await list_view.extend(
                        [NoteListItem(item, self._translator) for item in notes]
                    )
                self._rendered_note_signature = signature
            finally:
                self._syncing_list = False

        self._sync_selection_only()

    def _sync_selection_only(self) -> None:
        list_view = self.query_one("#note-list", ListView)
        idx = self._vm.selected_index
        if idx is not None and len(list_view.children) > idx and list_view.index != idx:
            self._syncing_list = True
            try:
                list_view.index = idx
            finally:
                self._syncing_list = False
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if self._syncing_list or event.item is None:
            return
        if isinstance(event.item, NoteListItem):
            self._vm.select_note(event.item.note_id)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, NoteListItem):
            self._vm.select_note(event.item.note_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-refresh":
            self.action_refresh_tl()
        elif btn_id == "btn-load-more":
            self.action_load_more()
        elif btn_id == "btn-config":
            self.action_open_config()
        elif btn_id.startswith("btn-tl-"):
            raw = btn_id.removeprefix("btn-tl-")
            try:
                tl = TimelineType(raw)
            except ValueError:
                return
            self.run_worker(partial(self._vm.switch_timeline, tl), exclusive=True, group="tl_fetch")

    def action_refresh_tl(self) -> None:
        self.run_worker(self._vm.refresh, exclusive=True, group="tl_fetch")

    def action_load_more(self) -> None:
        self.run_worker(self._vm.load_more, exclusive=True, group="tl_fetch")

    def action_open_config(self) -> None:
        self._on_open_config()

    def action_tl_htl(self) -> None:
        self.run_worker(partial(self._vm.switch_timeline, TimelineType.HOME), exclusive=True, group="tl_fetch")

    def action_tl_ltl(self) -> None:
        self.run_worker(partial(self._vm.switch_timeline, TimelineType.LOCAL), exclusive=True, group="tl_fetch")

    def action_tl_stl(self) -> None:
        self.run_worker(partial(self._vm.switch_timeline, TimelineType.HYBRID), exclusive=True, group="tl_fetch")

    def action_tl_gtl(self) -> None:
        self.run_worker(partial(self._vm.switch_timeline, TimelineType.GLOBAL), exclusive=True, group="tl_fetch")

    def action_cursor_down(self) -> None:
        self._vm.select_next()

    def action_cursor_up(self) -> None:
        self._vm.select_prev()

    def action_quit_app(self) -> None:
        self.app.exit()
