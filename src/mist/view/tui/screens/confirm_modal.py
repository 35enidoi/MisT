"""アプリ終了時や投稿破棄時などに再利用できる汎用確認ダイアログモーダル。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar, Literal

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from mist.view.tui.css import CONFIRM_MODAL_CSS

# 確認ボタンの見た目バリエーションと (アクション ID, ボタン文言, バリエーション) タプル型
ButtonVariant = Literal["default", "primary", "success", "warning", "error"]
ConfirmOption = tuple[str, str, ButtonVariant]


class ConfirmModal(ModalScreen[str]):
    """任意の選択肢ボタンと Escape キャンセルを備えた中央配置の確認ダイアログ。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    DEFAULT_CSS = CONFIRM_MODAL_CSS

    def __init__(
        self,
        *,
        title: str,
        message: str,
        options: Sequence[ConfirmOption],
        cancel_value: str = "cancel",
    ) -> None:
        """ダイアログの見出し・本文・選択肢ボタン一覧・キャンセル戻り値を初期化する。"""
        super().__init__()
        self._title = title
        self._message = message
        self._options = tuple(options)
        self._cancel_value = cancel_value

    def compose(self) -> ComposeResult:
        """タイトル・メッセージ・各アクションボタンを縦に配置してダイアログを構築する。"""
        with Vertical(id="confirm-dialog"):
            yield Static(self._title, id="confirm-title", markup=False)
            yield Static(self._message, id="confirm-message", markup=False)
            with Horizontal(id="confirm-buttons"):
                for action_id, button_label, button_variant in self._options:
                    yield Button(button_label, id=f"confirm-{action_id}", variant=button_variant)

    def on_mount(self) -> None:
        """マウント直後に最初の選択肢ボタンへ初期フォーカスを当てる。"""
        if self._options:
            # キーボードだけで即座に確認操作できるよう先頭ボタンをフォーカスする
            first_action_id = self._options[0][0]
            self.query_one(f"#confirm-{first_action_id}", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """押下されたボタンに対応するアクション ID を結果としてモーダルを閉じる。"""
        button_id = event.button.id or ""

        if button_id.startswith("confirm-"):
            self.dismiss(button_id.removeprefix("confirm-"))

    def action_cancel(self) -> None:
        """Escape キー押下時にキャンセル戻り値でモーダルを閉じる。"""
        self.dismiss(self._cancel_value)
