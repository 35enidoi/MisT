"""ReactionSelectViewModel と連動する Textual のリアクション・絵文字選択画面。

子 DOM ノードを生成せず同期更新できる OptionList と軽量な入力デバウンスを組み合わせ、
大規模なカスタム絵文字一覧に対する高速なインクリメンタル検索でも描画ブロックや
DOM のマウント・削除競合が発生しない設計としている。
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import ClassVar, Optional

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
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import REACTION_SELECT_SCREEN_CSS
from mist.viewmodel.base import (
    ActionCompletedEvent,
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.reaction_select import ReactionSelectViewModel

# 検索クエリ入力時の既定デバウンス待ち時間（秒）
SEARCH_DEBOUNCE_SECONDS = 0.08


class ReactionSelectScreen(Screen[None]):
    """3 モード（ノートへのリアクション・デッキ追加・本文挿入）共通の絵文字選択画面。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "go_back", "Back"),
    ]

    DEFAULT_CSS = REACTION_SELECT_SCREEN_CSS

    def __init__(
        self,
        vm: ReactionSelectViewModel,
        translator: Translator,
        *,
        on_completed: Optional[Callable[[str], None]] = None,
        auto_fetch_db: bool = True,
        search_debounce: float = SEARCH_DEBOUNCE_SECONDS,
    ) -> None:
        """ViewModel・Translator・完了コールバック・デバウンス設定を初期化する。"""
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_completed = on_completed
        self._auto_fetch_db = auto_fetch_db
        self._search_debounce = max(0.0, search_debounce)
        self._unsub: Optional[Callable[[], None]] = None
        self._debounce_timer: Optional[Timer] = None
        self._pending_query: str = ""
        self._deck_values: list[str] = []
        self._result_values: list[str] = []

    def compose(self) -> ComposeResult:
        """ヘッダー・検索バー・左デッキ一覧・右検索結果一覧・フッターを構築する。"""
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
        """マウント時に購読開始・初期描画・検索欄フォーカスを行い、未取得なら絵文字 DB を取得する。"""
        translate_screen_bindings(self, self._translator, {"go_back": "binding.back"})
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_deck()
        self._render_results()
        self.query_one("#inp-rx-search", Input).focus()

        if self._auto_fetch_db and self._vm.total_emoji_count == 0:
            # 絵文字キャッシュが空の初回表示時のみサーバーから一覧を自動取得する
            self.run_worker(self._vm.refresh_emojis, exclusive=True, group="rx_fetch")

    def on_unmount(self) -> None:
        """アンマウント時にデバウンスタイマー停止と ViewModel 購読解除を行う。"""
        self._cancel_debounce()

        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        """ViewModel からの状態変更・通知・選択完了イベントを画面へ反映する。"""
        if isinstance(event, StateChangedEvent):
            # モード見出しを更新し、影響スコープに応じてデッキ欄・検索結果欄を再描画する
            self.query_one("#rx-mode-title", Static).update(
                self._translator.t(f"reaction.mode.{self._vm.mode.value}")
            )
            if event.scope in ("deck", "session", "mode"):
                self._render_deck()
            if event.scope in ("results", "session", "mode", "loading"):
                self._render_results()
        elif isinstance(event, ErrorFeedbackEvent):
            error_message = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(error_message, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            info_message = self._translator.t(event.code, **event.params)
            self.notify(info_message, severity="information")
        elif isinstance(event, ActionCompletedEvent) and event.action == "reaction_chosen":
            # 絵文字・リアクション決定完了時は完了コールバックへ値を渡してから前画面へ戻る
            selected_reaction = str(event.payload.get("value", ""))
            if self._on_completed is not None:
                self._on_completed(selected_reaction)
            self.app.pop_screen()

    def _render_deck(self) -> None:
        """リアクションデッキ一覧を左ペインの OptionList へ再描画する。"""
        deck_reactions = self._vm.deck
        self._deck_values = list(deck_reactions)
        empty_label = self.query_one("#rx-deck-empty", Static)
        deck_option_list = self.query_one("#rx-deck-list", OptionList)

        empty_label.display = len(deck_reactions) == 0
        deck_option_list.display = len(deck_reactions) > 0
        deck_option_list.clear_options()

        if deck_reactions:
            deck_option_list.add_options([Option(Text(reaction_name)) for reaction_name in deck_reactions])
            deck_option_list.highlighted = 0

    def _render_results(self) -> None:
        """現在の検索結果絵文字リストと件数タイトルを右ペインへ再描画する。"""
        matched_emojis = self._vm.results
        self._result_values = [emoji.name for emoji in matched_emojis]

        self.query_one("#rx-results-title", Static).update(
            self._translator.t(
                "reaction.results_section",
                shown=len(matched_emojis),
                total=self._vm.total_emoji_count,
            )
        )

        empty_label = self.query_one("#rx-results-empty", Static)
        results_option_list = self.query_one("#rx-results-list", OptionList)

        empty_label.display = len(matched_emojis) == 0
        results_option_list.display = len(matched_emojis) > 0
        results_option_list.clear_options()

        if matched_emojis:
            results_option_list.add_options(
                [Option(Text(_format_emoji_label(emoji))) for emoji in matched_emojis]
            )
            results_option_list.highlighted = 0

    def _cancel_debounce(self) -> None:
        """待機中の検索デバウンスタイマーがあれば停止して破棄する。"""
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
            self._debounce_timer = None

    def _apply_debounced_query(self) -> None:
        """デバウンス経過後に保留中の検索クエリを ViewModel へ反映する。"""
        self._debounce_timer = None

        if self.is_mounted:
            self._vm.set_query(self._pending_query)

    def on_input_changed(self, event: Input.Changed) -> None:
        """検索ボックス入力変化時にデバウンス経由でインクリメンタル検索を実行する。"""
        if event.input.id != "inp-rx-search":
            return

        self._pending_query = event.value
        self._cancel_debounce()

        if self._search_debounce <= 0:
            # デバウンス無効設定（テスト時など）は即時フィルタリングする
            self._vm.set_query(self._pending_query)
        else:
            # 連続打鍵時の過剰な再描画を抑えるため一定時間後にクエリを適用する
            self._debounce_timer = self.set_timer(
                self._search_debounce,
                self._apply_debounced_query,
            )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """検索欄で Enter が押されたとき、入力文字列をそのまま選択値として確定する。"""
        submitted_query = event.value.strip()

        if event.input.id == "inp-rx-search" and submitted_query:
            # Unicode 絵文字や手入力のショートコードをそのまま確定する
            self._cancel_debounce()
            self.run_worker(
                partial(self._vm.choose, submitted_query),
                exclusive=True,
                group="rx_choose",
            )

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """デッキ一覧または検索結果一覧で選択された絵文字・リアクションを確定する。"""
        option_index = event.option_index

        if event.option_list.id == "rx-deck-list" and 0 <= option_index < len(self._deck_values):
            # リアクションデッキから選択された項目を取り出す
            selected_reaction = self._deck_values[option_index]
        elif event.option_list.id == "rx-results-list" and 0 <= option_index < len(self._result_values):
            # カスタム絵文字検索結果から選択された絵文字名を取り出す
            selected_reaction = self._result_values[option_index]
        else:
            return

        self._cancel_debounce()
        self.run_worker(
            partial(self._vm.choose, selected_reaction),
            exclusive=True,
            group="rx_choose",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """戻る・絵文字 DB 再取得・入力値使用の各ボタン押下を処理する。"""
        button_id = event.button.id or ""

        if button_id == "btn-back":
            self.action_go_back()
        elif button_id == "btn-refresh-db":
            self.run_worker(self._vm.refresh_emojis, exclusive=True, group="rx_fetch")
        elif button_id == "btn-use-input":
            # 検索入力欄の現在値を直接リアクション・絵文字候補として確定する
            self._cancel_debounce()
            input_value = self.query_one("#inp-rx-search", Input).value.strip()
            self.run_worker(partial(self._vm.choose, input_value), exclusive=True, group="rx_choose")

    def action_go_back(self) -> None:
        """デバウンスを停止して前の画面へ戻る。"""
        self._cancel_debounce()
        self.app.pop_screen()


def _format_emoji_label(emoji: Emoji) -> str:
    """カスタム絵文字 1 件をショートコード・カテゴリ・エイリアス付きの表示文字列へ整形する。"""
    category_suffix = f"  [{emoji.category}]" if emoji.category else ""
    aliases_suffix = f"  ({', '.join(emoji.aliases[:3])})" if emoji.aliases else ""

    return f":{emoji.name}:{category_suffix}{aliases_suffix}"
