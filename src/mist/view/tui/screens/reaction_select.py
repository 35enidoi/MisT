"""Textual ReactionSelectScreen bound to ReactionSelectViewModel.

Uses OptionList (zero child DOM nodes, synchronous updates) plus a lightweight
input debounce so rapid typing against large custom-emoji catalogs never blocks
or triggers DOM mount/remove race conditions.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Button, Footer, Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from mist.i18n.translator import Translator
from mist.model.domain import Emoji
from mist.viewmodel.base import (
    ActionCompletedEvent,
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.reaction_select import ReactionSelectViewModel

SEARCH_DEBOUNCE_SECONDS = 0.08


class ReactionSelectScreen(Screen[None]):
    """Incremental emoji search and reaction deck picker supporting all 3 modes."""

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
    ]

    DEFAULT_CSS = """
    ReactionSelectScreen {
        layout: vertical;
    }
    #rx-header-row {
        height: auto;
        padding: 1 2 0 2;
    }
    #rx-mode-title {
        text-style: bold;
        padding: 0 1;
    }
    #rx-search-row {
        height: auto;
        padding: 1 2;
    }
    #rx-search-row Input {
        width: 1fr;
        margin-right: 1;
    }
    #rx-search-row Button {
        margin-right: 1;
    }
    #rx-body {
        height: 1fr;
        padding: 0 2 1 2;
    }
    #rx-deck-pane {
        width: 35%;
        border-right: solid $primary;
        padding-right: 1;
    }
    #rx-results-pane {
        width: 65%;
        padding-left: 1;
    }
    .pane-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #rx-deck-list, #rx-results-list {
        height: 1fr;
    }
    """

    def __init__(
        self,
        vm: ReactionSelectViewModel,
        translator: Translator,
        *,
        on_completed: Callable[[str], None] | None = None,
        auto_fetch_db: bool = True,
        search_debounce: float = SEARCH_DEBOUNCE_SECONDS,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_completed = on_completed
        self._auto_fetch_db = auto_fetch_db
        self._search_debounce = max(0.0, search_debounce)
        self._unsub: Callable[[], None] | None = None
        self._debounce_timer: Timer | None = None
        self._pending_query: str = ""
        self._deck_values: list[str] = []
        self._result_values: list[str] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="rx-header-row"):
            yield Button(self._translator.t("common.back"), id="btn-back")
            yield Static(
                self._translator.t(f"reaction.mode.{self._vm.mode.value}"),
                id="rx-mode-title",
                markup=False,
            )
        with Horizontal(id="rx-search-row"):
            yield Input(
                value=self._vm.query,
                placeholder=self._translator.t("reaction.search_placeholder"),
                id="inp-rx-search",
            )
            yield Button(
                self._translator.t("reaction.use_input"),
                id="btn-use-input",
                variant="success",
            )
            yield Button(
                self._translator.t("reaction.refresh_db"),
                id="btn-refresh-db",
                variant="primary",
            )
        with Horizontal(id="rx-body"):
            with Vertical(id="rx-deck-pane"):
                yield Static(
                    self._translator.t("reaction.deck_section"),
                    classes="pane-title",
                    markup=False,
                )
                yield Static(
                    self._translator.t("reaction.deck_empty"),
                    id="rx-deck-empty",
                    markup=False,
                )
                yield OptionList(id="rx-deck-list")
            with Vertical(id="rx-results-pane"):
                yield Static("", id="rx-results-title", classes="pane-title", markup=False)
                yield Static(
                    self._translator.t("reaction.results_empty"),
                    id="rx-results-empty",
                    markup=False,
                )
                yield OptionList(id="rx-results-list")
        yield Footer()

    def on_mount(self) -> None:
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_deck()
        self._render_results()
        self.query_one("#inp-rx-search", Input).focus()
        if self._auto_fetch_db and self._vm.total_emoji_count == 0:
            self.run_worker(self._vm.refresh_emojis, exclusive=True, group="rx_fetch")

    def on_unmount(self) -> None:
        self._cancel_debounce()
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            self.query_one("#rx-mode-title", Static).update(
                self._translator.t(f"reaction.mode.{self._vm.mode.value}")
            )
            if event.scope in ("deck", "session", "mode"):
                self._render_deck()
            if event.scope in ("results", "session", "mode", "loading"):
                self._render_results()
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")
        elif isinstance(event, ActionCompletedEvent) and event.action == "reaction_chosen":
            value = str(event.payload.get("value", ""))
            if self._on_completed is not None:
                self._on_completed(value)
            self.app.pop_screen()

    def _render_deck(self) -> None:
        deck = self._vm.deck
        self._deck_values = list(deck)
        empty = self.query_one("#rx-deck-empty", Static)
        option_list = self.query_one("#rx-deck-list", OptionList)
        empty.display = len(deck) == 0
        option_list.display = len(deck) > 0
        option_list.clear_options()
        if deck:
            option_list.add_options([Option(Text(item)) for item in deck])
            option_list.highlighted = 0

    def _render_results(self) -> None:
        results = self._vm.results
        self._result_values = [emoji.name for emoji in results]
        self.query_one("#rx-results-title", Static).update(
            self._translator.t(
                "reaction.results_section",
                shown=len(results),
                total=self._vm.total_emoji_count,
            )
        )
        empty = self.query_one("#rx-results-empty", Static)
        option_list = self.query_one("#rx-results-list", OptionList)
        empty.display = len(results) == 0
        option_list.display = len(results) > 0
        option_list.clear_options()
        if results:
            option_list.add_options([Option(Text(_format_emoji_label(e))) for e in results])
            option_list.highlighted = 0

    def _cancel_debounce(self) -> None:
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
            self._debounce_timer = None

    def _apply_debounced_query(self) -> None:
        self._debounce_timer = None
        if self.is_mounted:
            self._vm.set_query(self._pending_query)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "inp-rx-search":
            return
        self._pending_query = event.value
        self._cancel_debounce()
        if self._search_debounce <= 0:
            self._vm.set_query(self._pending_query)
        else:
            self._debounce_timer = self.set_timer(
                self._search_debounce,
                self._apply_debounced_query,
            )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "inp-rx-search" and event.value.strip():
            self._cancel_debounce()
            self.run_worker(
                partial(self._vm.choose, event.value.strip()),
                exclusive=True,
                group="rx_choose",
            )

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if event.option_list.id == "rx-deck-list" and 0 <= idx < len(self._deck_values):
            value = self._deck_values[idx]
        elif event.option_list.id == "rx-results-list" and 0 <= idx < len(self._result_values):
            value = self._result_values[idx]
        else:
            return
        self._cancel_debounce()
        self.run_worker(
            partial(self._vm.choose, value),
            exclusive=True,
            group="rx_choose",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-back":
            self.action_go_back()
        elif btn_id == "btn-refresh-db":
            self.run_worker(self._vm.refresh_emojis, exclusive=True, group="rx_fetch")
        elif btn_id == "btn-use-input":
            self._cancel_debounce()
            val = self.query_one("#inp-rx-search", Input).value.strip()
            self.run_worker(partial(self._vm.choose, val), exclusive=True, group="rx_choose")

    def action_go_back(self) -> None:
        self._cancel_debounce()
        self.app.pop_screen()


def _format_emoji_label(emoji: Emoji) -> str:
    cat = f"  [{emoji.category}]" if emoji.category else ""
    aliases = f"  ({', '.join(emoji.aliases[:3])})" if emoji.aliases else ""
    return f":{emoji.name}:{cat}{aliases}"
