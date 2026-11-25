"""Reusable modal confirmation dialog for quit and compose-leave prompts."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

ButtonVariant = Literal["default", "primary", "success", "warning", "error"]
ConfirmOption = tuple[str, str, ButtonVariant]


class ConfirmModal(ModalScreen[str]):
    """Displays a centered dialog with arbitrary action buttons and Escape cancel."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    DEFAULT_CSS = """
    ConfirmModal {
        align: center middle;
        background: $background 60%;
    }
    #confirm-dialog {
        width: auto;
        min-width: 44;
        max-width: 76;
        height: auto;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    #confirm-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #confirm-message {
        margin-bottom: 1;
    }
    #confirm-buttons {
        height: auto;
        align: right middle;
    }
    #confirm-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        *,
        title: str,
        message: str,
        options: Sequence[ConfirmOption],
        cancel_value: str = "cancel",
    ) -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._options = tuple(options)
        self._cancel_value = cancel_value

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self._title, id="confirm-title", markup=False)
            yield Static(self._message, id="confirm-message", markup=False)
            with Horizontal(id="confirm-buttons"):
                for action_id, label, variant in self._options:
                    yield Button(label, id=f"confirm-{action_id}", variant=variant)

    def on_mount(self) -> None:
        if self._options:
            first_id = self._options[0][0]
            self.query_one(f"#confirm-{first_id}", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id.startswith("confirm-"):
            self.dismiss(btn_id.removeprefix("confirm-"))

    def action_cancel(self) -> None:
        self.dismiss(self._cancel_value)
