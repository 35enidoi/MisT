"""Modal picker for listing, loading, and deleting Misskey server-side note drafts."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from mist.i18n.translator import Translator
from mist.model.domain import NoteDraft, Visibility
from mist.viewmodel.base import (
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.create_note import CreateNoteViewModel


class DraftsModal(ModalScreen[None]):
    """Displays server-side drafts so the user can load or delete one."""

    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False),
    ]

    DEFAULT_CSS = """
    DraftsModal {
        align: center middle;
        background: $background 60%;
    }
    #drafts-dialog {
        width: 80%;
        max-width: 96;
        height: 75%;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    #drafts-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #drafts-list {
        height: 1fr;
        margin-bottom: 1;
    }
    #drafts-empty {
        padding: 2;
        color: $text-muted;
    }
    #drafts-actions {
        height: auto;
        align: right middle;
    }
    #drafts-actions Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        vm: CreateNoteViewModel,
        translator: Translator,
        *,
        auto_fetch: bool = True,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._auto_fetch = auto_fetch
        self._unsub: Callable[[], None] | None = None
        self._draft_ids: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="drafts-dialog"):
            yield Static(
                self._translator.t("create_note.drafts_modal_title"),
                id="drafts-title",
                markup=False,
            )
            yield Static(
                self._translator.t("create_note.drafts_empty"),
                id="drafts-empty",
                markup=False,
            )
            yield OptionList(id="drafts-list")
            with Horizontal(id="drafts-actions"):
                yield Button(
                    self._translator.t("create_note.drafts_refresh"),
                    id="btn-drafts-refresh",
                )
                yield Button(
                    self._translator.t("create_note.drafts_load"),
                    id="btn-drafts-load",
                    variant="success",
                )
                yield Button(
                    self._translator.t("create_note.drafts_delete"),
                    id="btn-drafts-delete",
                    variant="error",
                )
                yield Button(self._translator.t("common.close"), id="btn-drafts-close")

    def on_mount(self) -> None:
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_drafts()
        if self._auto_fetch:
            self.run_worker(self._vm.refresh_drafts, exclusive=True, group="drafts_io")

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            if event.scope in ("drafts", "session"):
                self._render_drafts()
            elif event.scope == "draft_loaded":
                self.dismiss(None)
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")

    def _render_drafts(self) -> None:
        drafts = self._vm.drafts
        self._draft_ids = [d.id for d in drafts]
        empty = self.query_one("#drafts-empty", Static)
        option_list = self.query_one("#drafts-list", OptionList)
        empty.display = len(drafts) == 0
        option_list.display = len(drafts) > 0

        option_list.clear_options()
        if drafts:
            option_list.add_options(
                [Option(Text(self._format_draft(d))) for d in drafts]
            )
            option_list.highlighted = 0
            option_list.focus()

        has_drafts = len(drafts) > 0
        self.query_one("#btn-drafts-load", Button).disabled = not has_drafts
        self.query_one("#btn-drafts-delete", Button).disabled = not has_drafts

    def _selected_draft_id(self) -> str | None:
        option_list = self.query_one("#drafts-list", OptionList)
        idx = option_list.highlighted
        if idx is not None and 0 <= idx < len(self._draft_ids):
            return self._draft_ids[idx]
        return None

    def _format_draft(self, draft: NoteDraft) -> str:
        tags: list[str] = []
        if draft.visibility is not Visibility.PUBLIC:
            tags.append(self._translator.t(f"timeline.vis_badge.{draft.visibility.value}"))
        if draft.reply_id:
            tags.append(self._translator.t("timeline.reply_tag"))
        if draft.renote_id:
            tags.append("❝Quote")
        if draft.cw:
            tags.append(f"CW:{draft.cw[:20]}")

        prefix = f"[{' / '.join(tags)}] " if tags else ""
        body = " ".join((draft.text or "").splitlines()).strip()
        if not body:
            body = "(empty)"
        elif len(body) > 65:
            body = body[:64] + "…"
        timestamp = f" ({draft.created_at[:19]})" if draft.created_at else ""
        return f"{prefix}{body}{timestamp}"

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if 0 <= event.option_index < len(self._draft_ids):
            draft_id = self._draft_ids[event.option_index]
            self.run_worker(partial(self._vm.load_draft, draft_id), exclusive=True, group="drafts_io")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-drafts-close":
            self.action_close_modal()
        elif btn_id == "btn-drafts-refresh":
            self.run_worker(self._vm.refresh_drafts, exclusive=True, group="drafts_io")
        elif btn_id == "btn-drafts-load":
            draft_id = self._selected_draft_id()
            if draft_id is not None:
                self.run_worker(
                    partial(self._vm.load_draft, draft_id),
                    exclusive=True,
                    group="drafts_io",
                )
        elif btn_id == "btn-drafts-delete":
            draft_id = self._selected_draft_id()
            if draft_id is not None:
                self.run_worker(
                    partial(self._vm.delete_draft, draft_id),
                    exclusive=True,
                    group="drafts_io",
                )

    def action_close_modal(self) -> None:
        self.dismiss(None)
