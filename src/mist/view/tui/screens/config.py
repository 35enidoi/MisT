"""Textual ConfigScreen bound to ConfigViewModel via Observer."""

from __future__ import annotations

import logging
import webbrowser
from collections.abc import Callable
from functools import partial

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, ListItem, ListView, Select, Static

from mist.i18n.translator import Translator
from mist.model.domain import AccountConfig
from mist.view.tui.widgets.icon_widget import InstanceIconWidget
from mist.viewmodel.base import (
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.config import ConfigViewModel

logger = logging.getLogger(__name__)


def _try_open_browser(url: str) -> None:
    """Best-effort browser launch for MiAuth URLs; never fails on headless terminals."""
    try:
        browser = webbrowser.get()
        if type(browser) is webbrowser.GenericBrowser:
            return
        browser.open(url)
    except webbrowser.Error:
        logger.debug("No graphical browser available to open %s", url)


class _AccountListItem(ListItem):
    def __init__(self, account: AccountConfig, label_text: str) -> None:
        super().__init__()
        self.account_id = account.account_id
        self._label_text = label_text

    def compose(self) -> ComposeResult:
        yield Static(self._label_text, markup=False)


class _DeckListItem(ListItem):
    def __init__(self, reaction: str) -> None:
        super().__init__()
        self.reaction = reaction

    def compose(self) -> ComposeResult:
        yield Static(self.reaction, markup=False)


class ConfigScreen(Screen[None]):
    """Settings screen: instance info/icon, accounts, reaction deck, language, and TUI theme."""

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
    ]

    DEFAULT_CSS = """
    ConfigScreen {
        layout: vertical;
    }
    #config-scroll {
        height: 1fr;
        padding: 1 2;
    }
    .config-section {
        border: solid $primary;
        padding: 1;
        margin-bottom: 1;
        height: auto;
    }
    .section-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #session-row {
        height: auto;
    }
    #instance-icon {
        width: 18;
        height: auto;
        margin-right: 2;
    }
    #session-summary {
        width: 1fr;
    }
    .form-row {
        height: auto;
        margin-top: 1;
    }
    .form-row Input {
        width: 1fr;
        margin-right: 1;
    }
    .form-row Button {
        margin-right: 1;
    }
    #account-list, #deck-list {
        height: 6;
        border: tall $panel;
        margin-bottom: 1;
    }
    #miauth-url {
        margin-top: 1;
        color: $warning;
    }
    """

    def __init__(
        self,
        vm: ConfigViewModel,
        translator: Translator,
        *,
        on_language_changed: Callable[[str], None],
        on_theme_changed: Callable[[str], None],
        on_open_deck_picker: Callable[[], None],
        open_browser: Callable[[str], None] = _try_open_browser,
    ) -> None:
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_language_changed = on_language_changed
        self._on_theme_changed = on_theme_changed
        self._on_open_deck_picker = on_open_deck_picker
        self._open_browser = open_browser
        self._unsub: Callable[[], None] | None = None
        self._selected_account_id: str | None = None
        self._selected_deck_reaction: str | None = None
        self._suppress_select_events = False
        self._acc_sync_running = False
        self._acc_sync_dirty = False
        self._deck_sync_running = False
        self._deck_sync_dirty = False

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="config-scroll"):
            with Horizontal(classes="form-row"):
                yield Button(self._translator.t("common.back"), id="btn-back", variant="primary")

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_session"),
                    id="lbl-sec-session",
                    classes="section-title",
                    markup=False,
                )
                with Horizontal(id="session-row"):
                    yield InstanceIconWidget("", id="instance-icon")
                    yield Static("", id="session-summary", markup=False)
                with Horizontal(classes="form-row"):
                    yield Button(
                        self._translator.t("config.refresh_meta"),
                        id="btn-refresh-meta",
                    )

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_instance"),
                    id="lbl-sec-instance",
                    classes="section-title",
                    markup=False,
                )
                with Horizontal(classes="form-row"):
                    yield Input(
                        value=self._vm.current_instance,
                        placeholder=self._translator.t("config.instance_placeholder"),
                        id="inp-instance",
                    )
                    yield Button(self._translator.t("config.connect"), id="btn-connect")

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_accounts"),
                    id="lbl-sec-accounts",
                    classes="section-title",
                    markup=False,
                )
                yield Static(
                    self._translator.t("config.accounts_empty"),
                    id="accounts-empty",
                    markup=False,
                )
                yield ListView(id="account-list")
                with Horizontal(classes="form-row"):
                    yield Button(self._translator.t("config.account_use"), id="btn-acc-use")
                    yield Button(
                        self._translator.t("config.account_default"),
                        id="btn-acc-default",
                    )
                    yield Button(
                        self._translator.t("config.account_delete"),
                        id="btn-acc-delete",
                        variant="error",
                    )
                    yield Button(self._translator.t("config.logout"), id="btn-logout")

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_deck"),
                    id="lbl-sec-deck",
                    classes="section-title",
                    markup=False,
                )
                yield Static(
                    self._translator.t("reaction.deck_empty"),
                    id="deck-empty",
                    markup=False,
                )
                yield ListView(id="deck-list")
                with Horizontal(classes="form-row"):
                    yield Input(
                        placeholder=self._translator.t("config.deck_placeholder"),
                        id="inp-deck-value",
                    )
                    yield Button(self._translator.t("config.deck_add"), id="btn-deck-add")
                    yield Button(
                        self._translator.t("config.deck_search_add"),
                        id="btn-deck-search",
                    )
                    yield Button(
                        self._translator.t("config.deck_remove"),
                        id="btn-deck-remove",
                        variant="error",
                    )

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_add_token"),
                    id="lbl-sec-token",
                    classes="section-title",
                    markup=False,
                )
                with Horizontal(classes="form-row"):
                    yield Input(
                        value=self._vm.current_instance,
                        placeholder=self._translator.t("config.instance_placeholder"),
                        id="inp-token-instance",
                    )
                    yield Input(
                        placeholder=self._translator.t("config.token_placeholder"),
                        password=True,
                        id="inp-token-value",
                    )
                    yield Button(
                        self._translator.t("config.add_token"),
                        id="btn-add-token",
                        variant="success",
                    )

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_miauth"),
                    id="lbl-sec-miauth",
                    classes="section-title",
                    markup=False,
                )
                with Horizontal(classes="form-row"):
                    yield Button(self._translator.t("config.miauth_start"), id="btn-miauth-start")
                    yield Button(
                        self._translator.t("config.miauth_check"),
                        id="btn-miauth-check",
                        variant="success",
                        disabled=True,
                    )
                    yield Button(
                        self._translator.t("config.miauth_cancel"),
                        id="btn-miauth-cancel",
                        disabled=True,
                    )
                yield Static("", id="miauth-url", markup=False)

            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_appearance"),
                    id="lbl-sec-appearance",
                    classes="section-title",
                    markup=False,
                )
                lang_options = [(lang, lang) for lang in self._translator.available_languages]
                yield Static(self._translator.t("config.language"), id="lbl-lang", markup=False)
                yield Select(lang_options, value=self._vm.lang, allow_blank=False, id="sel-lang")

                theme_names = sorted(self.app.available_themes.keys())
                theme_options = [(name, name) for name in theme_names]
                current_theme = (
                    self.app.theme if self.app.theme in self.app.available_themes else theme_names[0]
                )
                yield Static(self._translator.t("config.theme"), id="lbl-theme", markup=False)
                yield Select(
                    theme_options,
                    value=current_theme,
                    allow_blank=False,
                    id="sel-theme",
                )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#config-scroll", VerticalScroll).can_focus = False
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_state()
        self._schedule_accounts_rebuild()
        self._schedule_deck_rebuild()

    def on_unmount(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        self._render_state()
        self._schedule_deck_rebuild()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        if isinstance(event, StateChangedEvent):
            if event.scope == "lang_changed":
                self._on_language_changed(self._vm.lang)
                self._refresh_translations()
            self._render_state()
            if event.scope in (
                "accounts_changed",
                "default_account_changed",
                "account_changed",
                "logged_out",
            ):
                self._schedule_accounts_rebuild()
                self._schedule_deck_rebuild()
        elif isinstance(event, ErrorFeedbackEvent):
            msg = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(msg, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            msg = self._translator.t(event.code, **event.params)
            self.notify(msg, severity="information")

    def _refresh_translations(self) -> None:
        self.query_one("#btn-back", Button).label = self._translator.t("common.back")
        self.query_one("#lbl-sec-session", Static).update(
            self._translator.t("config.section_session")
        )
        self.query_one("#btn-refresh-meta", Button).label = self._translator.t(
            "config.refresh_meta"
        )
        self.query_one("#lbl-sec-instance", Static).update(
            self._translator.t("config.section_instance")
        )
        self.query_one("#btn-connect", Button).label = self._translator.t("config.connect")
        self.query_one("#lbl-sec-accounts", Static).update(
            self._translator.t("config.section_accounts")
        )
        self.query_one("#accounts-empty", Static).update(
            self._translator.t("config.accounts_empty")
        )
        self.query_one("#btn-acc-use", Button).label = self._translator.t("config.account_use")
        self.query_one("#btn-acc-default", Button).label = self._translator.t(
            "config.account_default"
        )
        self.query_one("#btn-acc-delete", Button).label = self._translator.t(
            "config.account_delete"
        )
        self.query_one("#btn-logout", Button).label = self._translator.t("config.logout")
        self.query_one("#lbl-sec-deck", Static).update(self._translator.t("config.section_deck"))
        self.query_one("#deck-empty", Static).update(self._translator.t("reaction.deck_empty"))
        self.query_one("#btn-deck-add", Button).label = self._translator.t("config.deck_add")
        self.query_one("#btn-deck-search", Button).label = self._translator.t(
            "config.deck_search_add"
        )
        self.query_one("#btn-deck-remove", Button).label = self._translator.t("config.deck_remove")
        self.query_one("#lbl-sec-token", Static).update(
            self._translator.t("config.section_add_token")
        )
        self.query_one("#btn-add-token", Button).label = self._translator.t("config.add_token")
        self.query_one("#lbl-sec-miauth", Static).update(
            self._translator.t("config.section_miauth")
        )
        self.query_one("#btn-miauth-start", Button).label = self._translator.t(
            "config.miauth_start"
        )
        self.query_one("#btn-miauth-check", Button).label = self._translator.t(
            "config.miauth_check"
        )
        self.query_one("#btn-miauth-cancel", Button).label = self._translator.t(
            "config.miauth_cancel"
        )
        self.query_one("#lbl-sec-appearance", Static).update(
            self._translator.t("config.section_appearance")
        )
        self.query_one("#lbl-lang", Static).update(self._translator.t("config.language"))
        self.query_one("#lbl-theme", Static).update(self._translator.t("config.theme"))

    def _render_state(self) -> None:
        acc_label = (
            self._vm.current_account.label
            if self._vm.current_account is not None
            else self._translator.t("common.guest")
        )
        lines = [
            self._translator.t("config.current_instance", instance=self._vm.current_instance),
            self._translator.t("config.current_account", account=acc_label),
        ]
        meta = self._vm.current_meta
        if meta is not None:
            lines.append(
                self._translator.t(
                    "config.meta_name",
                    name=meta.name or self._translator.t("common.none"),
                )
            )
            lines.append(
                self._translator.t(
                    "config.meta_version",
                    version=meta.version or self._translator.t("common.none"),
                )
            )
            if meta.description:
                short_desc = " ".join(meta.description.splitlines()).strip()[:120]
                lines.append(
                    self._translator.t("config.meta_description", description=short_desc)
                )
        icon_bytes = self._vm.current_icon_bytes
        if icon_bytes is not None:
            icon_status = self._translator.t("config.meta_icon_loaded", size=len(icon_bytes))
        else:
            icon_status = self._translator.t("config.meta_icon_none")
        lines.append(icon_status)

        self.query_one("#session-summary", Static).update("\n".join(lines))
        self.query_one("#instance-icon", InstanceIconWidget).set_icon_bytes(
            icon_bytes,
            fallback_text=f"[{self._vm.current_instance[:14]}]",
        )

        self.query_one("#btn-logout", Button).disabled = not self._vm.is_logged_in
        self.query_one("#btn-deck-add", Button).disabled = not self._vm.is_logged_in
        self.query_one("#btn-deck-search", Button).disabled = not self._vm.is_logged_in

        pending = self._vm.pending_miauth
        self.query_one("#btn-miauth-check", Button).disabled = pending is None
        self.query_one("#btn-miauth-cancel", Button).disabled = pending is None
        miauth_label = self.query_one("#miauth-url", Static)
        if pending is not None:
            miauth_label.update(
                self._translator.t("config.miauth_url_hint", url=pending.url)
            )
        else:
            miauth_label.update("")

    def _schedule_accounts_rebuild(self) -> None:
        self._acc_sync_dirty = True
        if not self._acc_sync_running:
            self._acc_sync_running = True
            self.run_worker(self._drain_accounts_rebuild, exclusive=False, group="acc_list")

    async def _drain_accounts_rebuild(self) -> None:
        try:
            while self._acc_sync_dirty and self.is_mounted:
                self._acc_sync_dirty = False
                await self._rebuild_accounts()
        finally:
            self._acc_sync_running = False

    def _schedule_deck_rebuild(self) -> None:
        self._deck_sync_dirty = True
        if not self._deck_sync_running:
            self._deck_sync_running = True
            self.run_worker(self._drain_deck_rebuild, exclusive=False, group="deck_list")

    async def _drain_deck_rebuild(self) -> None:
        try:
            while self._deck_sync_dirty and self.is_mounted:
                self._deck_sync_dirty = False
                await self._rebuild_deck()
        finally:
            self._deck_sync_running = False

    async def _rebuild_accounts(self) -> None:
        if not self.is_mounted:
            return
        accounts = self._vm.accounts
        empty_widget = self.query_one("#accounts-empty", Static)
        list_view = self.query_one("#account-list", ListView)
        if not list_view.is_attached:
            return
        empty_widget.display = len(accounts) == 0
        list_view.display = len(accounts) > 0

        await list_view.clear()
        if not self.is_mounted or not list_view.is_attached:
            return
        items: list[_AccountListItem] = []
        for acc in accounts:
            badges = ""
            if acc.account_id == self._vm.current_account_id:
                badges += self._translator.t("config.active_badge")
            if acc.account_id == self._vm.default_account_id:
                badges += self._translator.t("config.default_badge")
            items.append(_AccountListItem(acc, f"{acc.label}{badges}"))
        if items:
            await list_view.extend(items)
            if self._selected_account_id not in {a.account_id for a in accounts}:
                self._selected_account_id = accounts[0].account_id
            for idx, acc in enumerate(accounts):
                if acc.account_id == self._selected_account_id:
                    list_view.index = idx
                    break
        else:
            self._selected_account_id = None

        has_selection = self._selected_account_id is not None
        self.query_one("#btn-acc-use", Button).disabled = not has_selection
        self.query_one("#btn-acc-default", Button).disabled = not has_selection
        self.query_one("#btn-acc-delete", Button).disabled = not has_selection

    async def _rebuild_deck(self) -> None:
        if not self.is_mounted:
            return
        deck = self._vm.reaction_deck
        empty_widget = self.query_one("#deck-empty", Static)
        list_view = self.query_one("#deck-list", ListView)
        if not list_view.is_attached:
            return
        empty_widget.display = len(deck) == 0
        list_view.display = len(deck) > 0

        await list_view.clear()
        if not self.is_mounted or not list_view.is_attached:
            return
        if deck:
            await list_view.extend([_DeckListItem(item) for item in deck])
            if self._selected_deck_reaction not in deck:
                self._selected_deck_reaction = deck[0]
            list_view.index = deck.index(self._selected_deck_reaction)
        else:
            self._selected_deck_reaction = None

        self.query_one("#btn-deck-remove", Button).disabled = (
            not self._vm.is_logged_in or self._selected_deck_reaction is None
        )

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, _AccountListItem):
            self._selected_account_id = event.item.account_id
        elif isinstance(event.item, _DeckListItem):
            self._selected_deck_reaction = event.item.reaction

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._suppress_select_events or event.value is Select.BLANK:
            return
        if event.select.id == "sel-lang" and isinstance(event.value, str):
            if event.value != self._vm.lang:
                self._vm.set_lang(event.value)
        elif event.select.id == "sel-theme" and isinstance(event.value, str):
            self._on_theme_changed(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-back":
            self.action_go_back()
        elif btn_id == "btn-refresh-meta":
            self.run_worker(self._vm.refresh_instance_info, exclusive=True, group="cfg_io")
        elif btn_id == "btn-connect":
            host = self.query_one("#inp-instance", Input).value
            self.run_worker(partial(self._vm.connect_instance, host), exclusive=True, group="cfg_io")
        elif btn_id == "btn-deck-add":
            inp = self.query_one("#inp-deck-value", Input)
            val = inp.value.strip()
            if val:
                self._vm.add_reaction_to_deck(val)
                inp.value = ""
        elif btn_id == "btn-deck-search":
            self._on_open_deck_picker()
        elif btn_id == "btn-deck-remove" and self._selected_deck_reaction is not None:
            self._vm.remove_reaction_from_deck(self._selected_deck_reaction)
        elif btn_id == "btn-add-token":
            host = self.query_one("#inp-token-instance", Input).value
            token_input = self.query_one("#inp-token-value", Input)
            token = token_input.value
            token_input.value = ""
            self.run_worker(
                partial(self._vm.add_account_by_token, host, token),
                exclusive=True,
                group="cfg_io",
            )
        elif btn_id == "btn-miauth-start":
            host = self.query_one("#inp-instance", Input).value.strip() or None
            session = self._vm.start_miauth(host)
            if session is not None:
                self._open_browser(session.url)
        elif btn_id == "btn-miauth-check":
            self.run_worker(self._vm.complete_miauth, exclusive=True, group="cfg_io")
        elif btn_id == "btn-miauth-cancel":
            self._vm.cancel_miauth()
        elif btn_id == "btn-acc-use" and self._selected_account_id is not None:
            self.run_worker(
                partial(self._vm.select_account, self._selected_account_id),
                exclusive=True,
                group="cfg_io",
            )
        elif btn_id == "btn-acc-default" and self._selected_account_id is not None:
            self._vm.set_default_account(self._selected_account_id)
        elif btn_id == "btn-acc-delete" and self._selected_account_id is not None:
            self._vm.remove_account(self._selected_account_id)
        elif btn_id == "btn-logout":
            self._vm.logout()

    def action_go_back(self) -> None:
        self.app.pop_screen()
