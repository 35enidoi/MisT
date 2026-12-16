"""CreateNoteViewModel と連携する Textual のノート作成画面。"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option

from mist.i18n.translator import Translator
from mist.model.domain import User, Visibility
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import CREATE_NOTE_SCREEN_CSS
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
    """下書き・ダイレクト宛先検索・CW・公開範囲・顔文字・絵文字に対応するノート作成画面。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "go_back", "Back"),
        Binding("ctrl+s", "submit_note", "Post"),
    ]

    _BINDING_KEYS: ClassVar[dict[str, str]] = {
        "go_back": "binding.back",
        "submit_note": "binding.post",
    }

    DEFAULT_CSS = CREATE_NOTE_SCREEN_CSS

    def __init__(
        self,
        vm: CreateNoteViewModel,
        translator: Translator,
        *,
        on_open_emoji_picker: Callable[[], None],
    ) -> None:
        """ノート作成画面を初期化する。

        Args:
            vm: ノート作成状態を管理する ViewModel。
            translator: UI 文言の翻訳に使用する Translator。
            on_open_emoji_picker: 絵文字ピッカー画面を開くコールバック。
        """
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_open_emoji_picker = on_open_emoji_picker
        self._unsub: Optional[Callable[[], None]] = None
        self._syncing_widgets = False
        self._visible_user_ids_rendered: list[str] = []
        self._search_users_rendered: list[User] = []

    def compose(self) -> ComposeResult:
        """ノート作成画面のウィジェットツリーを構築する。"""
        yield Header()

        with VerticalScroll(id="create-scroll", can_focus=False):
            # 上部の画面遷移・下書き操作バー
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

            # 下書き編集中バッジおよび返信・引用元プレビュー
            yield Static("", id="draft-badge", markup=False)
            yield Static("", id="reply-preview", classes="preview-box", markup=False)
            yield Static("", id="quote-preview", classes="preview-box", markup=False)

            # CW（注釈）入力欄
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

            # 公開範囲セレクタ
            yield Static(
                self._translator.t("create_note.visibility_label"),
                classes="field-label",
                markup=False,
            )

            visibility_options = [
                (self._translator.t(f"create_note.visibility.{visibility.value}"), visibility.value)
                for visibility in self._vm.available_visibilities
            ]

            yield Select(
                visibility_options,
                value=self._vm.visibility.value,
                allow_blank=False,
                id="sel-visibility",
            )

            # ダイレクト投稿時の宛先ユーザー選択・検索パネル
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

            # ノート本文入力エリア
            yield Static(
                self._translator.t("create_note.text_label"),
                classes="field-label",
                markup=False,
            )
            yield TextArea(self._vm.text, id="ta-note-text")

            # 下部の挿入・クリア・投稿アクションバー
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
        """画面マウント時にキーバインド翻訳・ViewModel 購読・初期同期を行う。"""
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._sync_from_vm()
        self.query_one("#ta-note-text", TextArea).focus()

    def on_unmount(self) -> None:
        """画面アンマウント時に ViewModel のイベント購読を解除する。"""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        """子画面（絵文字ピッカーや下書き一覧など）から復帰した際に表示を最新化する。"""
        self._sync_from_vm()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        """ViewModel から通知されたイベントに応じて表示更新・通知・画面遷移を行う。"""
        if isinstance(event, StateChangedEvent):
            # ViewModel の状態変化を各入力ウィジェットへ反映する
            self._sync_from_vm()
        elif isinstance(event, ErrorFeedbackEvent):
            # エラーコードを翻訳してエラートーストを表示する
            error_message = self._translator.translate_error(event.code, event.params, event.detail)

            self.notify(error_message, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            # 情報メッセージを翻訳して通知トーストを表示する
            info_message = self._translator.t(event.code, **event.params)

            self.notify(info_message, severity="information")
        elif isinstance(event, ActionCompletedEvent) and event.action in (
            "note_submitted",
            "draft_saved",
            "draft_discarded",
        ):
            # 投稿完了・下書き保存・破棄が完了したため作成画面を閉じる
            self.app.pop_screen()

    def _sync_from_vm(self) -> None:
        """ViewModel の現在状態を画面上の全ウィジェットへ一括反映する。"""
        self._syncing_widgets = True

        try:
            note_text_area = self.query_one("#ta-note-text", TextArea)

            if note_text_area.text != self._vm.text:
                note_text_area.text = self._vm.text

            cw_input = self.query_one("#inp-cw", Input)
            expected_cw = self._vm.cw or ""

            if cw_input.value != expected_cw:
                cw_input.value = expected_cw

            visibility_select = self.query_one("#sel-visibility", Select)

            if visibility_select.value != self._vm.visibility.value:
                visibility_select.value = self._vm.visibility.value

            draft_badge = self.query_one("#draft-badge", Static)

            if self._vm.active_draft_id:
                # 既存の下書きを編集中のため下書き ID バッジを表示する
                draft_badge.update(
                    self._translator.t(
                        "create_note.editing_draft_badge",
                        draft_id=self._vm.active_draft_id,
                    )
                )
                draft_badge.display = True
            else:
                draft_badge.display = False

            reply_preview_box = self.query_one("#reply-preview", Static)

            if self._vm.reply_id:
                # 返信先ノートが指定されているため投稿者と本文抜粋を表示する
                reply_preview = self._vm.reply_preview
                author_name = reply_preview.author_display_name if reply_preview else "?"
                preview_snippet = _snippet(reply_preview.text if reply_preview else "")

                reply_preview_box.update(
                    self._translator.t(
                        "create_note.reply_preview",
                        note_id=self._vm.reply_id,
                        author=author_name,
                        text=preview_snippet,
                    )
                )
                reply_preview_box.display = True
            else:
                reply_preview_box.display = False

            quote_preview_box = self.query_one("#quote-preview", Static)

            if self._vm.renote_id:
                # 引用先ノートが指定されているため投稿者と本文抜粋を表示する
                renote_preview = self._vm.renote_preview
                author_name = renote_preview.author_display_name if renote_preview else "?"
                preview_snippet = _snippet(renote_preview.text if renote_preview else "")

                quote_preview_box.update(
                    self._translator.t(
                        "create_note.quote_preview",
                        note_id=self._vm.renote_id,
                        author=author_name,
                        text=preview_snippet,
                    )
                )
                quote_preview_box.display = True
            else:
                quote_preview_box.display = False

            # 返信・引用解除ボタンと投稿・下書きボタンの活性状態を更新する
            has_reply_or_renote_target = bool(self._vm.reply_id or self._vm.renote_id)

            self.query_one("#btn-clear-targets", Button).display = has_reply_or_renote_target
            self.query_one("#btn-submit", Button).disabled = self._vm.is_submitting
            self.query_one("#btn-save-draft", Button).disabled = (
                self._vm.is_submitting or not self._vm.is_logged_in
            )
            self.query_one("#btn-drafts", Button).disabled = not self._vm.is_logged_in

            # ダイレクト投稿（公開範囲が SPECIFIED）の場合のみ宛先ユーザーパネルを表示する
            is_direct_visibility = self._vm.visibility is Visibility.SPECIFIED

            self.query_one("#direct-users-box", Vertical).display = is_direct_visibility

            if is_direct_visibility:
                self._render_direct_users()
        finally:
            self._syncing_widgets = False

    def _render_direct_users(self) -> None:
        """ダイレクト投稿の選択済み宛先一覧とユーザー検索結果一覧を描画する。"""
        current_instance = self._vm.current_instance
        selected_users = self._vm.visible_users
        self._visible_user_ids_rendered = [user.id for user in selected_users]

        selected_empty_label = self.query_one("#direct-users-empty", Static)
        selected_user_list = self.query_one("#direct-selected-list", OptionList)

        selected_empty_label.display = len(selected_users) == 0
        selected_user_list.display = len(selected_users) > 0
        selected_user_list.clear_options()

        if selected_users:
            # 選択済み宛先ユーザーを一覧へ追加し先頭をハイライトする
            selected_user_list.add_options(
                [
                    Option(Text(f"{user.display_name} ({user.acct(current_instance)})"))
                    for user in selected_users
                ]
            )
            selected_user_list.highlighted = 0

        self.query_one("#btn-remove-direct-user", Button).disabled = len(selected_users) == 0

        search_results = self._vm.user_search_results
        self._search_users_rendered = list(search_results)
        search_empty_label = self.query_one("#direct-search-empty", Static)
        search_result_list = self.query_one("#direct-search-results", OptionList)

        search_empty_label.display = len(search_results) == 0
        search_result_list.display = len(search_results) > 0
        search_result_list.clear_options()

        if search_results:
            # 検索結果の候補ユーザーを一覧へ追加し先頭をハイライトする
            search_result_list.add_options(
                [
                    Option(Text(f"{user.display_name} ({user.acct(current_instance)})"))
                    for user in search_results
                ]
            )
            search_result_list.highlighted = 0

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        """ノート本文テキストエリアの変更を ViewModel へ反映する。"""
        if self._syncing_widgets:
            return

        if event.text_area.id == "ta-note-text":
            self._vm.set_text(event.text_area.text)

    def on_input_changed(self, event: Input.Changed) -> None:
        """CW 入力欄の変更を ViewModel へ反映する。"""
        if self._syncing_widgets:
            return

        if event.input.id == "inp-cw":
            self._vm.set_cw(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """ユーザー検索入力欄で Enter が押された際に非同期検索を開始する。"""
        if event.input.id == "inp-user-search":
            self.run_worker(
                partial(self._vm.search_users, event.value),
                exclusive=True,
                group="user_search",
            )

    def on_select_changed(self, event: Select.Changed) -> None:
        """公開範囲セレクトの変更を ViewModel へ反映する。"""
        if self._syncing_widgets or event.value is Select.BLANK:
            return

        if event.select.id == "sel-visibility" and isinstance(event.value, str):
            # プログラム同期以外の有効な選択値変更のみ公開範囲として適用する
            self._vm.set_visibility(Visibility.parse(event.value))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """ユーザー検索結果から項目が確定された際にダイレクト宛先へ追加する。"""
        selected_index = event.option_index

        if (
            event.option_list.id == "direct-search-results"
            and 0 <= selected_index < len(self._search_users_rendered)
        ):
            # 検索結果リストの有効な範囲内であれば該当ユーザーを宛先へ追加する
            self._vm.add_visible_user(self._search_users_rendered[selected_index])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """画面内の各種ボタン押下イベントを対応する処理へ振り分ける。"""
        button_id = event.button.id or ""

        if button_id == "btn-back":
            self.action_go_back()
        elif button_id == "btn-drafts":
            self.app.push_screen(DraftsModal(self._vm, self._translator))
        elif button_id == "btn-save-draft":
            self.run_worker(self._vm.save_as_draft, exclusive=True, group="note_submit")
        elif button_id == "btn-clear-targets":
            # 返信先・引用先ノートの指定をどちらも解除する
            self._vm.set_reply_target(None)
            self._vm.set_renote_target(None)
        elif button_id == "btn-search-users":
            # 入力欄のクエリ文字列を使ってダイレクト宛先候補を検索する
            search_query = self.query_one("#inp-user-search", Input).value

            self.run_worker(
                partial(self._vm.search_users, search_query),
                exclusive=True,
                group="user_search",
            )
        elif button_id == "btn-remove-direct-user":
            # 選択済み宛先リストで現在ハイライト中のユーザーを除外する
            selected_user_list = self.query_one("#direct-selected-list", OptionList)
            highlighted_index = selected_user_list.highlighted

            if (
                highlighted_index is not None
                and 0 <= highlighted_index < len(self._visible_user_ids_rendered)
            ):
                # 有効なインデックスが選択されている場合のみ宛先リストから削除する
                self._vm.remove_visible_user(self._visible_user_ids_rendered[highlighted_index])
        elif button_id == "btn-kaomoji":
            # ランダムな顔文字（kaomoji）を本文末尾へ挿入する
            self._vm.insert_random_kaomoji()
        elif button_id == "btn-emoji":
            self._on_open_emoji_picker()
        elif button_id == "btn-clear":
            self._vm.reset()
        elif button_id == "btn-submit":
            self.action_submit_note()

    def action_submit_note(self) -> None:
        """現在編集中のノートを非同期ワーカーで投稿する。"""
        self.run_worker(self._vm.submit, exclusive=True, group="note_submit")

    def action_go_back(self) -> None:
        """未保存内容がある場合は確認モーダルを表示し、なければ画面を閉じる。"""
        if not self._vm.has_unsaved_content:
            self.app.pop_screen()
            return

        modal_options: list[tuple[str, str, str]] = []

        if self._vm.is_logged_in:
            # ログイン中のみ下書き保存の選択肢を確認モーダルに含める
            modal_options.append(
                ("save_draft", self._translator.t("create_note.leave_save_draft"), "primary")
            )

        modal_options.append(("discard", self._translator.t("create_note.leave_discard"), "error"))
        modal_options.append(
            ("cancel", self._translator.t("create_note.leave_continue"), "default")
        )

        confirm_modal = ConfirmModal(
            title=self._translator.t("create_note.leave_title"),
            message=self._translator.t("create_note.leave_message"),
            options=modal_options,  # type: ignore[arg-type]
            cancel_value="cancel",
        )

        self.app.push_screen(confirm_modal, callback=self._on_leave_confirm)

    def _on_leave_confirm(self, choice: Optional[str]) -> None:
        """画面離脱確認モーダルの選択結果に応じて下書き保存または破棄を実行する。"""
        if choice == "save_draft":
            # 編集内容をサーバーの下書きとして保存してから画面を閉じる
            self.run_worker(self._vm.save_as_draft, exclusive=True, group="note_submit")
        elif choice == "discard":
            # 編集内容を破棄して作成画面を閉じる
            self.run_worker(self._vm.discard_current, exclusive=True, group="note_submit")


def _snippet(text: Optional[str], max_len: int = 60) -> str:
    """複数行テキストを 1 行の短縮プレビュー文字列へ整形する。

    Args:
        text: 短縮対象の元テキスト。未設定の場合は空文字を返す。
        max_len: 返却する最大文字数（省略記号を含む）。

    Returns:
        改行を空白に置換し、必要に応じて末尾へ省略記号を付与した文字列。
    """
    if not text:
        return ""

    single_line_text = " ".join(text.splitlines()).strip()

    return (
        single_line_text
        if len(single_line_text) <= max_len
        else single_line_text[: max_len - 1] + "…"
    )
