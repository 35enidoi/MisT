"""ConfigViewModel と Observer パターンで連携する Textual の設定画面。"""

from __future__ import annotations

import logging
import webbrowser
from collections.abc import Callable
from functools import partial
from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from mist.i18n.translator import Translator
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import CONFIG_SCREEN_CSS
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
    """MiAuth 認証用 URL を既定のグラフィカルブラウザで開く（ヘッドレス端末では失敗させない）。

    Args:
        url: ブラウザで開く認証先 URL。
    """
    try:
        browser = webbrowser.get()

        if type(browser) is webbrowser.GenericBrowser:
            # テキストブラウザ等の汎用ブラウザは TUI 画面を壊すため起動しない
            return

        browser.open(url)
    except webbrowser.Error:
        logger.debug("No graphical browser available to open %s", url)


class ConfigScreen(Screen[None]):
    """インスタンス情報・アカウント管理・リアクションデッキ・言語・テーマ・ストレージを扱う設定画面。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "go_back", "Back"),
    ]

    DEFAULT_CSS = CONFIG_SCREEN_CSS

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
        """設定画面を初期化する。

        Args:
            vm: 設定・アカウント・MiAuth 状態を管理する ViewModel。
            translator: UI 文言の翻訳に使用する Translator。
            on_language_changed: 言語変更時にアプリ全体へ反映するコールバック。
            on_theme_changed: テーマ変更時にアプリへ反映・保存するコールバック。
            on_open_deck_picker: リアクションデッキ追加用の絵文字ピッカーを開くコールバック。
            open_browser: MiAuth URL をブラウザで開くためのハンドラ。
        """
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_language_changed = on_language_changed
        self._on_theme_changed = on_theme_changed
        self._on_open_deck_picker = on_open_deck_picker
        self._open_browser = open_browser
        self._unsub: Optional[Callable[[], None]] = None
        self._account_ids_rendered: list[str] = []
        self._deck_items_rendered: list[str] = []
        self._selected_account_id: Optional[str] = None
        self._selected_deck_reaction: Optional[str] = None
        self._suppress_select_events = False

    def compose(self) -> ComposeResult:
        """設定画面の各セクションと入力ウィジェットを構築する。"""
        yield Header()

        with VerticalScroll(id="config-scroll", can_focus=False):
            with Horizontal(classes="form-row"):
                yield Button(self._translator.t("common.back"), id="btn-back", variant="primary")

            # 現在のセッション・インスタンス情報セクション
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

            # 接続先インスタンス切替セクション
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

            # 保存済みアカウント管理セクション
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
                yield OptionList(id="account-list")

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

            # リアクションデッキ編集セクション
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
                yield OptionList(id="deck-list")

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

            # アクセストークン直接追加セクション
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

            # MiAuth ブラウザ認証セクション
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

            # 表示言語・TUI テーマ・キャッシュストレージ設定セクション
            with Vertical(classes="config-section"):
                yield Static(
                    self._translator.t("config.section_appearance"),
                    id="lbl-sec-appearance",
                    classes="section-title",
                    markup=False,
                )

                lang_options = [
                    (language, language) for language in self._translator.available_languages
                ]

                yield Static(self._translator.t("config.language"), id="lbl-lang", markup=False)
                yield Select(lang_options, value=self._vm.lang, allow_blank=False, id="sel-lang")

                theme_names = sorted(self.app.available_themes.keys())
                theme_options = [(theme_name, theme_name) for theme_name in theme_names]
                current_theme = (
                    self.app.theme
                    if self.app.theme in self.app.available_themes
                    else theme_names[0]
                )

                yield Static(self._translator.t("config.theme"), id="lbl-theme", markup=False)
                yield Select(
                    theme_options,
                    value=current_theme,
                    allow_blank=False,
                    id="sel-theme",
                )

                storage_options = [
                    (self._translator.t(f"config.storage.{storage_mode.value}"), storage_mode.value)
                    for storage_mode in self._vm.available_storage_modes
                ]

                yield Static(
                    self._translator.t("config.storage_mode"),
                    id="lbl-storage",
                    markup=False,
                )
                yield Select(
                    storage_options,
                    value=self._vm.storage_mode.value,
                    allow_blank=False,
                    id="sel-storage",
                )

        yield Footer()

    def on_mount(self) -> None:
        """画面マウント時にキーバインド翻訳・ViewModel 購読・初期描画を行う。"""
        translate_screen_bindings(self, self._translator, {"go_back": "binding.back"})
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_state()
        self._render_accounts()
        self._render_deck()
        self.query_one("#btn-back", Button).focus()

    def on_unmount(self) -> None:
        """画面アンマウント時に ViewModel のイベント購読を解除する。"""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        """絵文字ピッカー等の子画面から戻った際に全セクションの表示を最新化する。"""
        self._render_state()
        self._render_accounts()
        self._render_deck()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        """ViewModel からの設定・アカウント・フィードバックイベントを画面へ反映する。"""
        if isinstance(event, StateChangedEvent):
            if event.scope == "lang_changed":
                # 表示言語が切り替わったためアプリ全体と画面内の翻訳ラベルを更新する
                self._on_language_changed(self._vm.lang)
                self._refresh_translations()
                self._render_accounts()

            self._render_state()

            if event.scope in (
                "accounts_changed",
                "default_account_changed",
                "account_changed",
                "instance_changed",
                "logged_out",
            ):
                # アカウント一覧やログイン先が変わったためアカウント欄とデッキ欄を再描画する
                self._render_accounts()
                self._render_deck()
        elif isinstance(event, ErrorFeedbackEvent):
            # エラーコードを翻訳してエラートーストを表示する
            error_message = self._translator.translate_error(event.code, event.params, event.detail)

            self.notify(error_message, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            # 情報メッセージを翻訳して通知トーストを表示する
            info_message = self._translator.t(event.code, **event.params)

            self.notify(info_message, severity="information")

    def _refresh_translations(self) -> None:
        """現在の言語設定に合わせて設定画面内の全ラベル・選択肢を再翻訳する。"""
        translate_screen_bindings(self, self._translator, {"go_back": "binding.back"})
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
        self.query_one("#lbl-storage", Static).update(self._translator.t("config.storage_mode"))

        # set_options() による非同期 Select.Changed 誤発火を抑止しながら選択肢ラベルを更新する
        storage_select = self.query_one("#sel-storage", Select)
        self._suppress_select_events = True

        try:
            storage_select.set_options(
                [
                    (self._translator.t(f"config.storage.{storage_mode.value}"), storage_mode.value)
                    for storage_mode in self._vm.available_storage_modes
                ]
            )
            storage_select.value = self._vm.storage_mode.value
        finally:
            self._suppress_select_events = False

    def _render_state(self) -> None:
        """セッション情報・インスタンスメタデータ・アイコン・MiAuth 状態を描画する。"""
        account_label = (
            self._vm.current_account.label
            if self._vm.current_account is not None
            else self._translator.t("common.guest")
        )
        summary_lines = [
            self._translator.t("config.current_instance", instance=self._vm.current_instance),
            self._translator.t("config.current_account", account=account_label),
        ]
        instance_meta = self._vm.current_meta

        if instance_meta is not None:
            # 取得済みインスタンスメタデータ（名称・バージョン・説明）をサマリへ追記する
            summary_lines.append(
                self._translator.t(
                    "config.meta_name",
                    name=instance_meta.name or self._translator.t("common.none"),
                )
            )
            summary_lines.append(
                self._translator.t(
                    "config.meta_version",
                    version=instance_meta.version or self._translator.t("common.none"),
                )
            )

            if instance_meta.description:
                short_description = " ".join(instance_meta.description.splitlines()).strip()[:120]

                summary_lines.append(
                    self._translator.t("config.meta_description", description=short_description)
                )

        icon_bytes = self._vm.current_icon_bytes

        if icon_bytes is not None:
            icon_status = self._translator.t("config.meta_icon_loaded", size=len(icon_bytes))
        else:
            icon_status = self._translator.t("config.meta_icon_none")

        summary_lines.append(icon_status)

        self.query_one("#session-summary", Static).update("\n".join(summary_lines))
        self.query_one("#instance-icon", InstanceIconWidget).set_icon_bytes(
            icon_bytes,
            fallback_text=f"[{self._vm.current_instance[:14]}]",
        )

        # ログイン状態に応じてログアウトおよびデッキ編集ボタンの活性を切り替える
        self.query_one("#btn-logout", Button).disabled = not self._vm.is_logged_in
        self.query_one("#btn-deck-add", Button).disabled = not self._vm.is_logged_in
        self.query_one("#btn-deck-search", Button).disabled = not self._vm.is_logged_in

        # 進行中の MiAuth セッション状態に応じて確認・キャンセルボタンと URL 案内を更新する
        pending_session = self._vm.pending_miauth
        miauth_label = self.query_one("#miauth-url", Static)

        self.query_one("#btn-miauth-check", Button).disabled = pending_session is None
        self.query_one("#btn-miauth-cancel", Button).disabled = pending_session is None

        if pending_session is not None:
            miauth_label.update(
                self._translator.t("config.miauth_url_hint", url=pending_session.url)
            )
        else:
            miauth_label.update("")

    def _render_accounts(self) -> None:
        """保存済みアカウント一覧と選択中アカウントに対する操作ボタンを更新する。"""
        accounts = self._vm.accounts
        self._account_ids_rendered = [account.account_id for account in accounts]
        empty_label = self.query_one("#accounts-empty", Static)
        account_option_list = self.query_one("#account-list", OptionList)

        empty_label.display = len(accounts) == 0
        account_option_list.display = len(accounts) > 0
        account_option_list.clear_options()

        if accounts:
            # 現在使用中・既定アカウントのバッジを付与してオプション一覧を構築する
            account_options: list[Option] = []

            for account in accounts:
                account_badges = ""

                if account.account_id == self._vm.current_account_id:
                    account_badges += self._translator.t("config.active_badge")

                if account.account_id == self._vm.default_account_id:
                    account_badges += self._translator.t("config.default_badge")

                account_options.append(Option(Text(f"{account.label}{account_badges}")))

            account_option_list.add_options(account_options)

            if self._selected_account_id not in self._account_ids_rendered:
                self._selected_account_id = self._account_ids_rendered[0]

            account_option_list.highlighted = self._account_ids_rendered.index(
                self._selected_account_id
            )
        else:
            self._selected_account_id = None

        has_selection = self._selected_account_id is not None

        self.query_one("#btn-acc-use", Button).disabled = not has_selection
        self.query_one("#btn-acc-default", Button).disabled = not has_selection
        self.query_one("#btn-acc-delete", Button).disabled = not has_selection

    def _render_deck(self) -> None:
        """現在のリアクションデッキ一覧と削除ボタンの活性状態を更新する。"""
        reaction_deck = self._vm.reaction_deck
        self._deck_items_rendered = list(reaction_deck)
        empty_label = self.query_one("#deck-empty", Static)
        deck_option_list = self.query_one("#deck-list", OptionList)

        empty_label.display = len(reaction_deck) == 0
        deck_option_list.display = len(reaction_deck) > 0
        deck_option_list.clear_options()

        if reaction_deck:
            # 登録済みリアクションを一覧へ追加し既存の選択位置を維持する
            deck_option_list.add_options([Option(Text(reaction)) for reaction in reaction_deck])

            if self._selected_deck_reaction not in self._deck_items_rendered:
                self._selected_deck_reaction = self._deck_items_rendered[0]

            deck_option_list.highlighted = self._deck_items_rendered.index(
                self._selected_deck_reaction
            )
        else:
            self._selected_deck_reaction = None

        self.query_one("#btn-deck-remove", Button).disabled = (
            not self._vm.is_logged_in or self._selected_deck_reaction is None
        )

    def on_option_list_option_highlighted(
        self,
        event: OptionList.OptionHighlighted,
    ) -> None:
        """アカウント一覧またはリアクションデッキ一覧のハイライト変更を記録する。"""
        option_index = event.option_index

        if (
            event.option_list.id == "account-list"
            and 0 <= option_index < len(self._account_ids_rendered)
        ):
            # アカウント一覧のハイライト対象 ID を選択状態として保持する
            self._selected_account_id = self._account_ids_rendered[option_index]
        elif (
            event.option_list.id == "deck-list"
            and 0 <= option_index < len(self._deck_items_rendered)
        ):
            # リアクションデッキ一覧のハイライト対象リアクションを選択状態として保持する
            self._selected_deck_reaction = self._deck_items_rendered[option_index]

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """アカウント一覧で項目が確定された際にそのアカウントへ切り替える。"""
        option_index = event.option_index

        if (
            event.option_list.id == "account-list"
            and 0 <= option_index < len(self._account_ids_rendered)
        ):
            # 有効なアカウント項目が確定されたため非同期でアカウント切替を実行する
            self._selected_account_id = self._account_ids_rendered[option_index]
            self.run_worker(
                partial(self._vm.select_account, self._selected_account_id),
                exclusive=True,
                group="cfg_io",
            )

    def on_select_changed(self, event: Select.Changed) -> None:
        """言語・テーマ・ストレージモードのセレクト変更を現在値との差分があるときだけ反映する。"""
        if self._suppress_select_events or event.value is Select.BLANK:
            return

        if event.select.id == "sel-lang" and isinstance(event.value, str):
            # マウント直後の初回 Select.Changed 誤反応を防ぐため現在言語との差分を確認する
            if event.value != self._vm.lang:
                self._vm.set_lang(event.value)
        elif event.select.id == "sel-theme" and isinstance(event.value, str):
            # 現在適用中のテーマと異なる場合のみテーマ変更コールバックを呼ぶ
            if event.value != self.app.theme:
                self._on_theme_changed(event.value)
        elif (
            event.select.id == "sel-storage"
            and isinstance(event.value, str)
            and event.value != self._vm.storage_mode.value
        ):
            # 現在のキャッシュストレージモードと異なる場合のみ切替を実行する
            self._vm.set_storage_mode(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """設定画面内の各種ボタン押下イベントを対応する操作へ振り分ける。"""
        button_id = event.button.id or ""

        if button_id == "btn-back":
            self.action_go_back()
        elif button_id == "btn-refresh-meta":
            self.run_worker(self._vm.refresh_instance_info, exclusive=True, group="cfg_io")
        elif button_id == "btn-connect":
            # 入力されたホスト名へ接続先インスタンスを切り替える
            instance_host = self.query_one("#inp-instance", Input).value

            self.run_worker(
                partial(self._vm.connect_instance, instance_host),
                exclusive=True,
                group="cfg_io",
            )
        elif button_id == "btn-deck-add":
            # 入力欄のリアクション文字列をデッキへ追加し入力欄をクリアする
            deck_input = self.query_one("#inp-deck-value", Input)
            reaction_value = deck_input.value.strip()

            if reaction_value:
                self._vm.add_reaction_to_deck(reaction_value)
                deck_input.value = ""
        elif button_id == "btn-deck-search":
            self._on_open_deck_picker()
        elif button_id == "btn-deck-remove" and self._selected_deck_reaction is not None:
            # 選択中のリアクションをデッキから削除する
            self._vm.remove_reaction_from_deck(self._selected_deck_reaction)
        elif button_id == "btn-add-token":
            # 入力欄からトークンを読み取り、画面上は即座に消去してからアカウント登録する
            instance_host = self.query_one("#inp-token-instance", Input).value
            token_input = self.query_one("#inp-token-value", Input)
            token_value = token_input.value
            token_input.value = ""

            self.run_worker(
                partial(self._vm.add_account_by_token, instance_host, token_value),
                exclusive=True,
                group="cfg_io",
            )
        elif button_id == "btn-miauth-start":
            # MiAuth セッションを開始し、生成された認証 URL をブラウザで開く
            instance_host = self.query_one("#inp-instance", Input).value.strip() or None
            miauth_session = self._vm.start_miauth(instance_host)

            if miauth_session is not None:
                self._open_browser(miauth_session.url)
        elif button_id == "btn-miauth-check":
            self.run_worker(self._vm.complete_miauth, exclusive=True, group="cfg_io")
        elif button_id == "btn-miauth-cancel":
            self._vm.cancel_miauth()
        elif button_id == "btn-acc-use" and self._selected_account_id is not None:
            # 選択中の保存済みアカウントをアクティブアカウントとして切り替える
            self.run_worker(
                partial(self._vm.select_account, self._selected_account_id),
                exclusive=True,
                group="cfg_io",
            )
        elif button_id == "btn-acc-default" and self._selected_account_id is not None:
            # 選択中のアカウントを次回起動時の既定アカウントに設定する
            self._vm.set_default_account(self._selected_account_id)
        elif button_id == "btn-acc-delete" and self._selected_account_id is not None:
            # 選択中のアカウントを保存リストから削除する
            self._vm.remove_account(self._selected_account_id)
        elif button_id == "btn-logout":
            self._vm.logout()

    def action_go_back(self) -> None:
        """設定画面を閉じて前の画面へ戻る。"""
        self.app.pop_screen()
