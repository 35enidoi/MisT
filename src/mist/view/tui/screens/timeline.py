"""Textual TimelineScreen bound to TimelineViewModel via Observer."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Hashable
from functools import partial
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import TimelineType
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import TIMELINE_SCREEN_CSS
from mist.view.tui.screens.confirm_modal import ConfirmModal
from mist.view.tui.widgets.note_widgets import (
    NoteDetailPanel,
    NoteListItem,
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
from mist.viewmodel.timeline import TimelineViewModel


class TimelineScreen(Screen[None]):
    """Main timeline screen: scrollable note list + selected note detail & actions."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("r", "refresh_tl", "Refresh"),
        Binding("m", "load_more", "More", show=False),
        Binding("n", "new_note", "Post"),
        Binding("f", "open_notifications", "Notif"),
        Binding("c", "open_config", "Config"),
        Binding("b", "renote_selected", "RN", show=False),
        Binding("e", "react_selected", "React", show=False),
        Binding("a", "reply_selected", "Reply", show=False),
        Binding("u", "quote_selected", "Quote", show=False),
        Binding("1", "tl_htl", "HTL", show=False),
        Binding("2", "tl_ltl", "LTL", show=False),
        Binding("3", "tl_stl", "STL", show=False),
        Binding("4", "tl_gtl", "GTL", show=False),
        Binding("j", "cursor_down", "Next", show=False),
        Binding("k", "cursor_up", "Prev", show=False),
        Binding("[", "shrink_split", "Narrow TL", show=False),
        Binding("]", "expand_split", "Widen TL", show=False),
        Binding("t", "toggle_follow_latest", "Follow Top", show=False),
        Binding("q", "quit_app", "Quit"),
    ]

    _BINDING_KEYS: ClassVar[dict[str, str]] = {
        "refresh_tl": "binding.refresh",
        "load_more": "binding.load_more",
        "new_note": "binding.new_note",
        "open_notifications": "binding.notifications",
        "open_config": "binding.config",
        "renote_selected": "binding.renote",
        "react_selected": "binding.react",
        "reply_selected": "binding.reply",
        "quote_selected": "binding.quote",
        "tl_htl": "binding.tl_htl",
        "tl_ltl": "binding.tl_ltl",
        "tl_stl": "binding.tl_stl",
        "tl_gtl": "binding.tl_gtl",
        "cursor_down": "binding.next",
        "cursor_up": "binding.prev",
        "shrink_split": "binding.shrink_split",
        "expand_split": "binding.expand_split",
        "toggle_follow_latest": "binding.follow_latest",
        "quit_app": "binding.quit",
    }

    DEFAULT_CSS = TIMELINE_SCREEN_CSS
    _STREAM_SYNC_COOLDOWN_SECONDS = 0.08

    def __init__(
        self,
        vm: TimelineViewModel,
        translator: Translator,
        *,
        on_open_config: Callable[[], None],
        on_open_create_note: Callable[[str | None, str | None], None],
        on_open_reaction_select: Callable[[str], None],
        on_open_notifications: Callable[[], None],
        initial_split_ratio: float = DEFAULT_SPLIT_RATIO,
        on_split_ratio_changed: Callable[[float], None] | None = None,
        auto_load: bool = True,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_open_config = on_open_config
        self._on_open_create_note = on_open_create_note
        self._on_open_reaction_select = on_open_reaction_select
        self._on_open_notifications = on_open_notifications
        self._split_ratio = clamp_split_ratio(initial_split_ratio)
        self._on_split_ratio_changed = on_split_ratio_changed
        self._auto_load = auto_load
        self._unsub: Callable[[], None] | None = None
        self._rendered_note_signature: tuple[tuple[str, Hashable], ...] = ()
        self._syncing_list = False
        self._list_sync_running = False
        self._list_sync_dirty = False
        self._list_sync_force = False
        self._list_sync_immediate = False
        self._last_stream_sync_at = 0.0
        self._initial_focus_done = False
        self._last_status_text: str | None = None
        self._last_toolbar_state: tuple[bool, TimelineType, str] | None = None
        self._last_follow_btn_state: tuple[bool, str] | None = None
        self._last_can_act: bool | None = None
        self._last_rendered_lang: str = translator.lang
        self._last_highlighted_index: int | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="tl-toolbar"):
            yield Button(self._translator.t("timeline.type.HTL"), id="btn-tl-HTL")
            yield Button(self._translator.t("timeline.type.LTL"), id="btn-tl-LTL")
            yield Button(self._translator.t("timeline.type.STL"), id="btn-tl-STL")
            yield Button(self._translator.t("timeline.type.GTL"), id="btn-tl-GTL")
            yield Button(self._translator.t("timeline.refresh"), id="btn-refresh", variant="primary")
            yield Button(self._translator.t("timeline.new_note"), id="btn-new-note", variant="success")
            yield Button(self._translator.t("timeline.notifications"), id="btn-notifications")
            yield Button(self._translator.t("timeline.config"), id="btn-config")
        yield Static("", id="tl-status", markup=False)
        with Horizontal(id="tl-body"):
            with Vertical(id="note-list-pane"):
                with Horizontal(id="note-list-header"):
                    yield Button(
                        self._translator.t("list.follow_latest_off"),
                        id="btn-tl-follow-latest",
                        compact=True,
                    )
                yield Static(
                    self._translator.t("timeline.empty"),
                    id="note-list-empty",
                    markup=False,
                )
                yield ScrollNotifyListView(
                    on_near_bottom=self._on_list_scrolled_near_bottom,
                    on_near_top=self._on_list_scrolled_near_top,
                    id="note-list",
                )
            yield PaneSplitter(
                on_resize=self._apply_split_ratio,
                on_drag_end=self._persist_split_ratio,
                id="tl-splitter",
            )
            with Vertical(id="note-detail-column"):
                with Horizontal(id="note-actions-bar"):
                    yield Button(self._translator.t("timeline.action_renote"), id="btn-act-rn")
                    yield Button(self._translator.t("timeline.action_react"), id="btn-act-react")
                    yield Button(self._translator.t("timeline.action_reply"), id="btn-act-reply")
                    yield Button(self._translator.t("timeline.action_quote"), id="btn-act-quote")
                yield NoteDetailPanel(self._translator, id="note-detail-pane")
        yield Footer()

    @property
    def split_ratio(self) -> float:
        return self._split_ratio

    def on_mount(self) -> None:
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._apply_split_ratio(self._split_ratio)
        self._render_chrome()
        self._schedule_list_sync(force=True)
        if self._auto_load and not self._vm.notes:
            self.run_worker(self._vm.refresh, exclusive=True, group="tl_fetch")

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        lang_changed = self._translator.lang != self._last_rendered_lang
        if lang_changed:
            self.refresh_translations()
        self._render_chrome()
        self._schedule_list_sync(force=lang_changed)

    def refresh_translations(self) -> None:
        self._last_rendered_lang = self._translator.lang
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self.query_one("#btn-refresh", Button).label = self._translator.t("timeline.refresh")
        self.query_one("#btn-new-note", Button).label = self._translator.t("timeline.new_note")
        self.query_one("#btn-notifications", Button).label = self._translator.t(
            "timeline.notifications"
        )
        self.query_one("#btn-config", Button).label = self._translator.t("timeline.config")
        self.query_one("#btn-act-rn", Button).label = self._translator.t("timeline.action_renote")
        self.query_one("#btn-act-react", Button).label = self._translator.t("timeline.action_react")
        self.query_one("#btn-act-reply", Button).label = self._translator.t("timeline.action_reply")
        self.query_one("#btn-act-quote", Button).label = self._translator.t("timeline.action_quote")
        self.query_one("#note-list-empty", Static).update(self._translator.t("timeline.empty"))
        self.query_one("#note-detail-pane", NoteDetailPanel).refresh_translations()
        self._last_status_text = None
        self._last_toolbar_state = None
        self._last_follow_btn_state = None
        self._render_chrome()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            if event.scope == "selection":
                self._sync_selection_only(scroll_to_selection=True)
            elif event.scope == "follow_latest":
                self._render_follow_latest_button()
                self._sync_selection_only(scroll_to_selection=self._vm.follow_latest)
            elif event.scope in ("timeline_stream", "items"):
                self._schedule_list_sync(stream_burst=True)
            elif event.scope in ("timeline", "session", "state"):
                self._render_chrome()
                self._schedule_list_sync()
            elif event.scope in ("loading", "stream", "window"):
                self._render_status_bar()
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")

    _AUTH_REQUIRED_ACTIONS: frozenset[str] = frozenset(
        {
            "new_note",
            "open_notifications",
            "renote_selected",
            "react_selected",
            "reply_selected",
            "quote_selected",
            "tl_htl",
            "tl_stl",
        }
    )

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return self._vm.is_logged_in or action not in self._AUTH_REQUIRED_ACTIONS

    def _render_status_bar(self) -> None:
        account_str = (
            self._vm.current_account_label
            if self._vm.current_account_label
            else self._translator.t("common.guest")
        )
        loading_str = (
            " | " + self._translator.t("common.loading") if self._vm.is_loading else ""
        )
        stream_badge = self._translator.t(f"timeline.stream.{self._vm.stream_status.value}")
        history_badge = (
            self._translator.t("timeline.history_window_badge")
            if self._vm.has_newer_in_store
            else ""
        )
        extra_parts = [p for p in (history_badge, stream_badge) if p]
        stream_str = " | " + " | ".join(extra_parts) if extra_parts else ""
        tl_label = self._translator.t(f"timeline.type.{self._vm.current_timeline.value}")
        status_text = self._translator.t(
            "timeline.status_bar",
            tl=tl_label,
            instance=self._vm.current_instance,
            account=account_str,
            count=len(self._vm.notes),
            stream=stream_str,
            loading=loading_str,
        )
        if status_text != self._last_status_text:
            self._last_status_text = status_text
            self.query_one("#tl-status", Static).update(status_text)

    def _render_follow_latest_button(self) -> None:
        follow_state = (self._vm.follow_latest, self._translator.lang)
        if follow_state == self._last_follow_btn_state:
            return
        self._last_follow_btn_state = follow_state
        btn = self.query_one("#btn-tl-follow-latest", Button)
        btn.variant = "success" if self._vm.follow_latest else "default"
        btn.label = self._translator.t(
            "list.follow_latest_on" if self._vm.follow_latest else "list.follow_latest_off"
        )

    def _render_chrome(self) -> None:
        self._render_status_bar()
        self._render_follow_latest_button()

        logged_in = self._vm.is_logged_in
        toolbar_state = (logged_in, self._vm.current_timeline, self._translator.lang)
        if toolbar_state != self._last_toolbar_state:
            self._last_toolbar_state = toolbar_state
            for tl in self._vm.available_timelines:
                btn = self.query_one(f"#btn-tl-{tl.value}", Button)
                can_select = self._vm.can_select_timeline(tl)
                btn.variant = "success" if tl == self._vm.current_timeline else "default"
                btn.disabled = not can_select
                lock_prefix = "" if can_select else "🔒"
                btn_label = self._translator.t(f"timeline.type.{tl.value}")
                btn.label = f"{lock_prefix}{btn_label}"

            self.query_one("#btn-new-note", Button).disabled = not logged_in
            self.query_one("#btn-notifications", Button).disabled = not logged_in
            self.refresh_bindings()

        self._update_note_action_buttons()
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)

    def _update_note_action_buttons(self) -> None:
        can_act = self._vm.is_logged_in and self._vm.target_note_id is not None
        if can_act == self._last_can_act:
            return
        self._last_can_act = can_act
        for act_id in ("#btn-act-rn", "#btn-act-react", "#btn-act-reply", "#btn-act-quote"):
            self.query_one(act_id, Button).disabled = not can_act

    def _schedule_list_sync(self, *, force: bool = False, stream_burst: bool = False) -> None:
        """Coalesce list DOM updates without cancelling in-flight mutations."""
        self._list_sync_dirty = True
        self._list_sync_force = self._list_sync_force or force
        if not stream_burst:
            self._list_sync_immediate = True
        if not self._list_sync_running:
            self._list_sync_running = True
            self.run_worker(self._drain_list_sync, exclusive=False, group="list_sync")

    async def _drain_list_sync(self) -> None:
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
                await self._sync_note_list(force=force)
                if was_stream:
                    self._last_stream_sync_at = time.monotonic()
                else:
                    self._last_stream_sync_at = 0.0
        finally:
            self._list_sync_running = False

    async def _sync_note_list(self, *, force: bool = False) -> None:
        if not self.is_attached:
            return
        notes = self._vm.notes
        signatures: tuple[tuple[str, Hashable], ...] = tuple(
            (
                n.note_id,
                (
                    n.reactions,
                    n.my_reaction,
                    n.renote_count,
                    n.replies_count,
                    (
                        n.renote.note_id,
                        n.renote.reactions,
                        n.renote.my_reaction,
                        n.renote.renote_count,
                        n.renote.replies_count,
                    )
                    if n.renote is not None
                    else None,
                ),
            )
            for n in notes
        )
        empty_widget = self.query_one("#note-list-empty", Static)
        list_view = self.query_one("#note-list", ListView)
        if not list_view.is_attached:
            return

        empty_widget.display = len(notes) == 0
        list_view.display = len(notes) > 0

        self._syncing_list = True
        try:
            self._rendered_note_signature = await sync_list_view_incremental(
                list_view,
                notes,
                signatures,
                self._rendered_note_signature,
                make_widget=lambda item: NoteListItem(item, self._translator),
                selected_index=self._vm.selected_index,
                force_refresh_text=force,
                follow_latest=self._vm.follow_latest,
            )
        finally:
            self._syncing_list = False

        if not self.is_attached or not list_view.is_attached:
            return
        self._render_status_bar()
        self._render_follow_latest_button()
        self._update_note_action_buttons()
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)
        if notes and not self._initial_focus_done:
            self._initial_focus_done = True
            list_view.focus()

    def _sync_selection_only(self, *, scroll_to_selection: bool = False) -> None:
        list_view = self.query_one("#note-list", ListView)
        self._syncing_list = True
        try:
            apply_list_selection(
                list_view,
                self._vm.selected_index,
                scroll_to_selection=scroll_to_selection,
            )
        finally:
            self._syncing_list = False
        self._update_note_action_buttons()
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)
        self._last_highlighted_index = self._vm.selected_index

    def _maybe_auto_load_more(self, *, from_scroll: bool = False) -> None:
        should_load = (
            self._vm.can_auto_load_more_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_more()
        )
        if should_load:
            self.run_worker(self._vm.load_more, exclusive=True, group="tl_fetch")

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

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if self._syncing_list or event.item is None:
            return
        if isinstance(event.item, NoteListItem):
            prev_idx = self._last_highlighted_index
            self._vm.select_note(event.item.note_id)
            cur_idx = self._vm.selected_index
            self._last_highlighted_index = cur_idx
            if prev_idx is not None and cur_idx is not None and cur_idx < prev_idx:
                self._maybe_auto_load_newer()
            else:
                self._maybe_auto_load_more()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, NoteListItem):
            self._vm.select_note(event.item.note_id)
            self._last_highlighted_index = self._vm.selected_index
            self._maybe_auto_load_more()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-refresh":
            self.action_refresh_tl()
        elif btn_id == "btn-new-note":
            self.action_new_note()
        elif btn_id == "btn-notifications":
            self.action_open_notifications()
        elif btn_id == "btn-config":
            self.action_open_config()
        elif btn_id == "btn-tl-follow-latest":
            self.action_toggle_follow_latest()
        elif btn_id == "btn-act-rn":
            self.action_renote_selected()
        elif btn_id == "btn-act-react":
            self.action_react_selected()
        elif btn_id == "btn-act-reply":
            self.action_reply_selected()
        elif btn_id == "btn-act-quote":
            self.action_quote_selected()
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

    def action_new_note(self) -> None:
        if not self._vm.ensure_logged_in():
            return
        self._on_open_create_note(None, None)

    def action_open_notifications(self) -> None:
        if not self._vm.ensure_logged_in():
            return
        self._on_open_notifications()

    def action_open_config(self) -> None:
        self._on_open_config()

    def action_renote_selected(self) -> None:
        if not self._vm.ensure_logged_in():
            return
        self.run_worker(self._vm.renote_selected, exclusive=True, group="tl_act")

    def action_react_selected(self) -> None:
        if not self._vm.ensure_logged_in():
            return
        target = self._vm.target_note_id
        if target is not None:
            self._on_open_reaction_select(target)

    def action_reply_selected(self) -> None:
        if not self._vm.ensure_logged_in():
            return
        target = self._vm.target_note_id
        if target is not None:
            self._on_open_create_note(target, None)

    def action_quote_selected(self) -> None:
        if not self._vm.ensure_logged_in():
            return
        target = self._vm.target_note_id
        if target is not None:
            self._on_open_create_note(None, target)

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
        self._maybe_auto_load_more()

    def action_cursor_up(self) -> None:
        self._vm.select_prev()
        self._maybe_auto_load_newer()

    def _apply_split_ratio(self, ratio: float) -> None:
        clamped = clamp_split_ratio(ratio)
        self._split_ratio = clamped
        left_pane = self.query_one("#note-list-pane", Vertical)
        left_pane.styles.width = f"{round(clamped * 100)}%"

    def _persist_split_ratio(self) -> None:
        if self._on_split_ratio_changed is not None:
            self._on_split_ratio_changed(self._split_ratio)

    def action_shrink_split(self) -> None:
        self._apply_split_ratio(self._split_ratio - SPLIT_STEP)
        self._persist_split_ratio()

    def action_expand_split(self) -> None:
        self._apply_split_ratio(self._split_ratio + SPLIT_STEP)
        self._persist_split_ratio()

    def action_toggle_follow_latest(self) -> None:
        self._vm.toggle_follow_latest()

    def action_quit_app(self) -> None:
        modal = ConfirmModal(
            title=self._translator.t("quit.confirm_title"),
            message=self._translator.t("quit.confirm_message"),
            options=[
                ("confirm", self._translator.t("quit.confirm_yes"), "error"),
                ("cancel", self._translator.t("common.cancel"), "default"),
            ],
            cancel_value="cancel",
        )
        self.app.push_screen(modal, callback=self._on_quit_confirm)

    def _on_quit_confirm(self, choice: str | None) -> None:
        if choice == "confirm":
            self.app.exit()
