"""Textual ReactionSelectScreen bound to ReactionSelectViewModel."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, ListItem, ListView, Static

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


class _EmojiChoiceItem(ListItem):
    def __init__(self, value: str, display: str) -> None:
        super().__init__()
        self.reaction_value = value
        self._display = display

    def compose(self) -> ComposeResult:
        yield Static(self._display, markup=False)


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
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_completed = on_completed
        self._auto_fetch_db = auto_fetch_db
        self._unsub: Callable[[], None] | None = None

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
                yield ListView(id="rx-deck-list")
            with Vertical(id="rx-results-pane"):
                yield Static("", id="rx-results-title", classes="pane-title", markup=False)
                yield Static(
                    self._translator.t("reaction.results_empty"),
                    id="rx-results-empty",
                    markup=False,
                )
                yield ListView(id="rx-results-list")
        yield Footer()

    def on_mount(self) -> None:
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self.run_worker(self._rebuild_deck, exclusive=True, group="rx_deck")
        self.run_worker(self._rebuild_results, exclusive=True, group="rx_results")
        if self._auto_fetch_db and self._vm.total_emoji_count == 0:
            self.run_worker(self._vm.refresh_emojis, exclusive=True, group="rx_fetch")

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            self.query_one("#rx-mode-title", Static).update(
                self._translator.t(f"reaction.mode.{self._vm.mode.value}")
            )
            if event.scope in ("deck", "session", "mode"):
                self.run_worker(self._rebuild_deck, exclusive=True, group="rx_deck")
            if event.scope in ("results", "session", "mode", "loading"):
                self.run_worker(self._rebuild_results, exclusive=True, group="rx_results")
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

    async def _rebuild_deck(self) -> None:
        deck = self._vm.deck
        empty = self.query_one("#rx-deck-empty", Static)
        list_view = self.query_one("#rx-deck-list", ListView)
        empty.display = len(deck) == 0
        list_view.display = len(deck) > 0
        await list_view.clear()
        if deck:
            await list_view.extend([_EmojiChoiceItem(item, item) for item in deck])

    async def _rebuild_results(self) -> None:
        results = self._vm.results
        self.query_one("#rx-results-title", Static).update(
            self._translator.t(
                "reaction.results_section",
                shown=len(results),
                total=self._vm.total_emoji_count,
            )
        )
        empty = self.query_one("#rx-results-empty", Static)
        list_view = self.query_one("#rx-results-list", ListView)
        empty.display = len(results) == 0
        list_view.display = len(results) > 0
        await list_view.clear()
        if results:
            await list_view.extend([_emoji_to_item(e) for e in results])

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "inp-rx-search":
            self._vm.set_query(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "inp-rx-search" and event.value.strip():
            self.run_worker(
                partial(self._vm.choose, event.value.strip()),
                exclusive=True,
                group="rx_choose",
            )

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _EmojiChoiceItem):
            self.run_worker(
                partial(self._vm.choose, event.item.reaction_value),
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
            val = self.query_one("#inp-rx-search", Input).value.strip()
            self.run_worker(partial(self._vm.choose, val), exclusive=True, group="rx_choose")

    def action_go_back(self) -> None:
        self.app.pop_screen()


def _emoji_to_item(emoji: Emoji) -> _EmojiChoiceItem:
    cat = f"  [{emoji.category}]" if emoji.category else ""
    aliases = f"  ({', '.join(emoji.aliases[:3])})" if emoji.aliases else ""
    return _EmojiChoiceItem(emoji.name, f":{emoji.name}:{cat}{aliases}")
