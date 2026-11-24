"""Textual CreateNoteScreen bound to CreateNoteViewModel."""

from __future__ import annotations

from collections.abc import Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, Select, Static, TextArea

from mist.i18n.translator import Translator
from mist.model.domain import Visibility
from mist.viewmodel.base import (
    ActionCompletedEvent,
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.create_note import CreateNoteViewModel


class CreateNoteScreen(Screen[None]):
    """Compose screen with CW, visibility, reply/quote previews, kaomoji, and emoji insertion."""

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

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="create-scroll"):
            with Horizontal(classes="action-row"):
                yield Button(self._translator.t("common.back"), id="btn-back")
                yield Button(
                    self._translator.t("create_note.clear_targets"),
                    id="btn-clear-targets",
                )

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
        elif isinstance(event, ActionCompletedEvent) and event.action == "note_submitted":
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
        finally:
            self._syncing_widgets = False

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

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._syncing_widgets or event.value is Select.BLANK:
            return
        if event.select.id == "sel-visibility" and isinstance(event.value, str):
            self._vm.set_visibility(Visibility.parse(event.value))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-back":
            self.action_go_back()
        elif btn_id == "btn-clear-targets":
            self._vm.set_reply_target(None)
            self._vm.set_renote_target(None)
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
        self.app.pop_screen()


def _snippet(text: str | None, max_len: int = 60) -> str:
    if not text:
        return ""
    compact = " ".join(text.splitlines()).strip()
    return compact if len(compact) <= max_len else compact[: max_len - 1] + "…"
