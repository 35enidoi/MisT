"""Textual CreateNoteScreen bound to CreateNoteViewModel."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option

from mist.i18n.translator import Translator
from mist.model.domain import User, Visibility
from mist.view.tui.screens.confirm_modal import ConfirmModal
from mist.view.tui.screens.drafts_modal import DraftsModal
from mist.viewmodel.base import (
    ActionCompletedEvent,
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.create_note import CreateNoteViewModel


class CreateNoteScreen(Screen[None]):
    """Compose screen with drafts, direct-recipient search, CW, visibility, kaomoji, and emojis."""

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("ctrl+s", "submit_note", "Post"),
    ]

    DEFAULT_CSS = """
    CreateNoteScreen {
        layout: vertical;
    }
    #create-scroll {
        height: 1fr;
        padding: 1 2;
    }
    .field-label {
        text-style: bold;
        margin-top: 1;
    }
    #draft-badge {
        color: $warning;
        text-style: bold;
        margin-top: 1;
    }
    #ta-note-text {
        height: 10;
        margin-bottom: 1;
    }
    .preview-box {
        padding: 0 1;
        margin-bottom: 1;
        border-left: thick $accent;
        color: $text-muted;
    }
    #direct-users-box {
        border: solid $accent;
        padding: 1;
        margin-top: 1;
        height: auto;
    }
    #direct-selected-list, #direct-search-results {
        height: 5;
        margin-top: 1;
    }
    #direct-search-row {
        height: auto;
        margin-top: 1;
    }
    #direct-search-row Input {
        width: 1fr;
        margin-right: 1;
    }
    .action-row {
        height: auto;
        margin-top: 1;
    }
    .action-row Button {
        margin-right: 1;
    }
    """

    def __init__(
        self,
        vm: CreateNoteViewModel,
        translator: Translator,
        *,
        on_open_emoji_picker: Callable[[], None],
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_open_emoji_picker = on_open_emoji_picker
        self._unsub: Callable[[], None] | None = None
        self._syncing_widgets = False
        self._visible_user_ids_rendered: list[str] = []
        self._search_users_rendered: list[User] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="create-scroll"):
            with Horizontal(classes="action-row"):
                yield Button(self._translator.t("common.back"), id="btn-back")
                yield Button(
                    self._translator.t("create_note.drafts_button"),
                    id="btn-drafts",
                    variant="primary",
                )
                yield Button(
                    self._translator.t("create_note.save_draft_button"),
                    id="btn-save-draft",
                )
                yield Button(
                    self._translator.t("create_note.clear_targets"),
                    id="btn-clear-targets",
                )

            yield Static("", id="draft-badge", markup=False)
            yield Static("", id="reply-preview", classes="preview-box", markup=False)
            yield Static("", id="quote-preview", classes="preview-box", markup=False)

            yield Static(
                self._translator.t("create_note.cw_label"),
                classes="field-label",
                markup=False,
            )
            yield Input(
                value=self._vm.cw or "",
                placeholder=self._translator.t("create_note.cw_placeholder"),
                id="inp-cw",
            )

            yield Static(
                self._translator.t("create_note.visibility_label"),
                classes="field-label",
                markup=False,
            )
            vis_options = [
                (self._translator.t(f"create_note.visibility.{v.value}"), v.value)
                for v in self._vm.available_visibilities
            ]
            yield Select(
                vis_options,
                value=self._vm.visibility.value,
                allow_blank=False,
                id="sel-visibility",
            )

            with Vertical(id="direct-users-box"):
                yield Static(
                    self._translator.t("create_note.direct_users_section"),
                    classes="field-label",
                    markup=False,
                )
                yield Static(
                    self._translator.t("create_note.direct_users_empty"),
                    id="direct-users-empty",
                    markup=False,
                )
                yield OptionList(id="direct-selected-list")
                with Horizontal(classes="action-row"):
                    yield Button(
                        self._translator.t("create_note.direct_user_remove_btn"),
                        id="btn-remove-direct-user",
                        variant="error",
                    )
                with Horizontal(id="direct-search-row"):
                    yield Input(
                        placeholder=self._translator.t(
                            "create_note.direct_user_search_placeholder"
                        ),
                        id="inp-user-search",
                    )
                    yield Button(
                        self._translator.t("create_note.direct_user_search_btn"),
                        id="btn-search-users",
                    )
                yield Static(
                    self._translator.t("create_note.direct_user_results_empty"),
                    id="direct-search-empty",
                    markup=False,
                )
                yield OptionList(id="direct-search-results")

            yield Static(
                self._translator.t("create_note.text_label"),
                classes="field-label",
                markup=False,
            )
            yield TextArea(self._vm.text, id="ta-note-text")

            with Horizontal(classes="action-row"):
                yield Button(self._translator.t("create_note.kaomoji"), id="btn-kaomoji")
                yield Button(self._translator.t("create_note.emoji"), id="btn-emoji")
                yield Button(self._translator.t("create_note.clear"), id="btn-clear")
                yield Button(
                    self._translator.t("create_note.submit"),
                    id="btn-submit",
                    variant="success",
                )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#create-scroll", VerticalScroll).can_focus = False
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._sync_from_vm()

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        self._sync_from_vm()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            self._sync_from_vm()
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")
        elif isinstance(event, ActionCompletedEvent) and event.action in (
            "note_submitted",
            "draft_saved",
            "draft_discarded",
        ):
            self.app.pop_screen()

    def _sync_from_vm(self) -> None:
        self._syncing_widgets = True
        try:
            ta = self.query_one("#ta-note-text", TextArea)
            if ta.text != self._vm.text:
                ta.text = self._vm.text

            cw_input = self.query_one("#inp-cw", Input)
            expected_cw = self._vm.cw or ""
            if cw_input.value != expected_cw:
                cw_input.value = expected_cw

            vis_select = self.query_one("#sel-visibility", Select)
            if vis_select.value != self._vm.visibility.value:
                vis_select.value = self._vm.visibility.value

            draft_badge = self.query_one("#draft-badge", Static)
            if self._vm.active_draft_id:
                draft_badge.update(
                    self._translator.t(
                        "create_note.editing_draft_badge",
                        draft_id=self._vm.active_draft_id,
                    )
                )
                draft_badge.display = True
            else:
                draft_badge.display = False

            reply_box = self.query_one("#reply-preview", Static)
            if self._vm.reply_id:
                preview = self._vm.reply_preview
                author = preview.author_display_name if preview else "?"
                snippet = _snippet(preview.text if preview else "")
                reply_box.update(
                    self._translator.t(
                        "create_note.reply_preview",
                        note_id=self._vm.reply_id,
                        author=author,
                        text=snippet,
                    )
                )
                reply_box.display = True
            else:
                reply_box.display = False

            quote_box = self.query_one("#quote-preview", Static)
            if self._vm.renote_id:
                preview = self._vm.renote_preview
                author = preview.author_display_name if preview else "?"
                snippet = _snippet(preview.text if preview else "")
                quote_box.update(
                    self._translator.t(
                        "create_note.quote_preview",
                        note_id=self._vm.renote_id,
                        author=author,
                        text=snippet,
                    )
                )
                quote_box.display = True
            else:
                quote_box.display = False

            has_target = bool(self._vm.reply_id or self._vm.renote_id)
            self.query_one("#btn-clear-targets", Button).display = has_target
            self.query_one("#btn-submit", Button).disabled = self._vm.is_submitting
            self.query_one("#btn-save-draft", Button).disabled = (
                self._vm.is_submitting or not self._vm.is_logged_in
            )
            self.query_one("#btn-drafts", Button).disabled = not self._vm.is_logged_in

            # Direct-post recipient panel (only visible when visibility == SPECIFIED)
            is_direct = self._vm.visibility is Visibility.SPECIFIED
            self.query_one("#direct-users-box", Vertical).display = is_direct
            if is_direct:
                self._render_direct_users()
        finally:
            self._syncing_widgets = False

    def _render_direct_users(self) -> None:
        instance = self._vm.current_instance
        selected = self._vm.visible_users
        self._visible_user_ids_rendered = [u.id for u in selected]

        sel_empty = self.query_one("#direct-users-empty", Static)
        sel_list = self.query_one("#direct-selected-list", OptionList)
        sel_empty.display = len(selected) == 0
        sel_list.display = len(selected) > 0
        sel_list.clear_options()
        if selected:
            sel_list.add_options(
                [Option(Text(f"{u.display_name} ({u.acct(instance)})")) for u in selected]
            )
            sel_list.highlighted = 0
        self.query_one("#btn-remove-direct-user", Button).disabled = len(selected) == 0

        results = self._vm.user_search_results
        self._search_users_rendered = list(results)
        res_empty = self.query_one("#direct-search-empty", Static)
        res_list = self.query_one("#direct-search-results", OptionList)
        res_empty.display = len(results) == 0
        res_list.display = len(results) > 0
        res_list.clear_options()
        if results:
            res_list.add_options(
                [Option(Text(f"{u.display_name} ({u.acct(instance)})")) for u in results]
            )
            res_list.highlighted = 0

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if self._syncing_widgets:
            return
        if event.text_area.id == "ta-note-text":
            self._vm.set_text(event.text_area.text)

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._syncing_widgets:
            return
        if event.input.id == "inp-cw":
            self._vm.set_cw(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "inp-user-search":
            self.run_worker(
                partial(self._vm.search_users, event.value),
                exclusive=True,
                group="user_search",
            )

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._syncing_widgets or event.value is Select.BLANK:
            return
        if event.select.id == "sel-visibility" and isinstance(event.value, str):
            self._vm.set_visibility(Visibility.parse(event.value))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if event.option_list.id == "direct-search-results":
            if 0 <= idx < len(self._search_users_rendered):
                self._vm.add_visible_user(self._search_users_rendered[idx])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-back":
            self.action_go_back()
        elif btn_id == "btn-drafts":
            self.app.push_screen(DraftsModal(self._vm, self._translator))
        elif btn_id == "btn-save-draft":
            self.run_worker(self._vm.save_as_draft, exclusive=True, group="note_submit")
        elif btn_id == "btn-clear-targets":
            self._vm.set_reply_target(None)
            self._vm.set_renote_target(None)
        elif btn_id == "btn-search-users":
            query = self.query_one("#inp-user-search", Input).value
            self.run_worker(
                partial(self._vm.search_users, query),
                exclusive=True,
                group="user_search",
            )
        elif btn_id == "btn-remove-direct-user":
            sel_list = self.query_one("#direct-selected-list", OptionList)
            idx = sel_list.highlighted
            if idx is not None and 0 <= idx < len(self._visible_user_ids_rendered):
                self._vm.remove_visible_user(self._visible_user_ids_rendered[idx])
        elif btn_id == "btn-kaomoji":
            self._vm.insert_random_kaomoji()
        elif btn_id == "btn-emoji":
            self._on_open_emoji_picker()
        elif btn_id == "btn-clear":
            self._vm.reset()
        elif btn_id == "btn-submit":
            self.action_submit_note()

    def action_submit_note(self) -> None:
        self.run_worker(self._vm.submit, exclusive=True, group="note_submit")

    def action_go_back(self) -> None:
        if not self._vm.has_unsaved_content:
            self.app.pop_screen()
            return

        options: list[tuple[str, str, str]] = []
        if self._vm.is_logged_in:
            options.append(
                ("save_draft", self._translator.t("create_note.leave_save_draft"), "primary")
            )
        options.append(("discard", self._translator.t("create_note.leave_discard"), "error"))
        options.append(("cancel", self._translator.t("create_note.leave_continue"), "default"))

        modal = ConfirmModal(
            title=self._translator.t("create_note.leave_title"),
            message=self._translator.t("create_note.leave_message"),
            options=options,  # type: ignore[arg-type]
            cancel_value="cancel",
        )
        self.app.push_screen(modal, callback=self._on_leave_confirm)

    def _on_leave_confirm(self, choice: str | None) -> None:
        if choice == "save_draft":
            self.run_worker(self._vm.save_as_draft, exclusive=True, group="note_submit")
        elif choice == "discard":
            self.run_worker(self._vm.discard_current, exclusive=True, group="note_submit")


def _snippet(text: str | None, max_len: int = 60) -> str:
    if not text:
        return ""
    compact = " ".join(text.splitlines()).strip()
    return compact if len(compact) <= max_len else compact[: max_len - 1] + "…"
