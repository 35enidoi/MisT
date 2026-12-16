"""Misskey サーバー上のノート下書きを一覧表示・読み込み・削除するモーダル画面。"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from mist.i18n.translator import Translator
from mist.model.domain import NoteDraft, Visibility
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import DRAFTS_MODAL_CSS
from mist.viewmodel.base import (
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.create_note import CreateNoteViewModel


class DraftsModal(ModalScreen[None]):
    """サーバー保存済みの下書きを選択して投稿画面へ読み込む、または削除するモーダル。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "close_modal", "Close", show=False),
    ]

    DEFAULT_CSS = DRAFTS_MODAL_CSS

    def __init__(
        self,
        vm: CreateNoteViewModel,
        translator: Translator,
        *,
        auto_fetch: bool = True,
    ) -> None:
        """CreateNoteViewModel と Translator を紐付けて下書きモーダルを初期化する。"""
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._auto_fetch = auto_fetch
        self._unsub: Optional[Callable[[], None]] = None
        self._draft_ids: list[str] = []

    def compose(self) -> ComposeResult:
        """タイトル・空メッセージ・下書き一覧 OptionList・操作ボタン群を配置する。"""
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
        """マウント時にイベント購読と初期描画を行い、必要なら最新の下書き一覧を取得する。"""
        translate_screen_bindings(
            self,
            self._translator,
            {"close_modal": "binding.close"},
        )
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._render_drafts()

        if self._auto_fetch:
            self.run_worker(self._vm.refresh_drafts, exclusive=True, group="drafts_io")

    def on_unmount(self) -> None:
        """アンマウント時に ViewModel 購読を確実に解除する。"""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        """ViewModel からの状態変更・通知イベントに応じて一覧再描画やモーダル終了を行う。"""
        if isinstance(event, StateChangedEvent):
            # 下書き一覧またはセッション変更時は再描画し、読み込み完了時は自動でモーダルを閉じる
            if event.scope in ("drafts", "session"):
                self._render_drafts()
            elif event.scope == "draft_loaded":
                self.dismiss(None)
        elif isinstance(event, ErrorFeedbackEvent):
            error_message = self._translator.translate_error(event.code, event.params, event.detail)
            self.notify(error_message, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            info_message = self._translator.t(event.code, **event.params)
            self.notify(info_message, severity="information")

    def _render_drafts(self) -> None:
        """ViewModel が保持する下書き一覧を OptionList とボタン有効状態へ同期する。"""
        drafts = self._vm.drafts
        self._draft_ids = [draft.id for draft in drafts]
        empty_label = self.query_one("#drafts-empty", Static)
        draft_option_list = self.query_one("#drafts-list", OptionList)
        has_drafts = len(drafts) > 0

        empty_label.display = not has_drafts
        draft_option_list.display = has_drafts

        draft_option_list.clear_options()

        if drafts:
            # 1 件以上の下書きがある場合は選択肢を構築し、先頭項目をハイライトしてフォーカスする
            draft_option_list.add_options(
                [Option(Text(self._format_draft(draft))) for draft in drafts]
            )
            draft_option_list.highlighted = 0
            draft_option_list.focus()

        self.query_one("#btn-drafts-load", Button).disabled = not has_drafts
        self.query_one("#btn-drafts-delete", Button).disabled = not has_drafts

    def _selected_draft_id(self) -> Optional[str]:
        """OptionList で現在ハイライトされている下書きの ID を返す（未選択時は `None`）。"""
        draft_option_list = self.query_one("#drafts-list", OptionList)
        highlighted_index = draft_option_list.highlighted

        if highlighted_index is not None and 0 <= highlighted_index < len(self._draft_ids):
            return self._draft_ids[highlighted_index]

        return None

    def _format_draft(self, draft: NoteDraft) -> str:
        """下書き 1 件をタグ・本文 1 行抜粋・作成日時のラベル文字列へ整形する。"""
        draft_tags: list[str] = []

        if draft.visibility is not Visibility.PUBLIC:
            draft_tags.append(self._translator.t(f"timeline.vis_badge.{draft.visibility.value}"))
        if draft.reply_id:
            draft_tags.append(self._translator.t("timeline.reply_tag"))
        if draft.renote_id:
            draft_tags.append("❝Quote")
        if draft.cw:
            draft_tags.append(f"CW:{draft.cw[:20]}")

        tag_prefix = f"[{' / '.join(draft_tags)}] " if draft_tags else ""
        body_preview = " ".join((draft.text or "").splitlines()).strip()

        if not body_preview:
            body_preview = "(empty)"
        elif len(body_preview) > 65:
            body_preview = body_preview[:64] + "…"

        created_timestamp = f" ({draft.created_at[:19]})" if draft.created_at else ""

        return f"{tag_prefix}{body_preview}{created_timestamp}"

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """下書き項目が決定（Enter / クリック）されたら対象下書きを非同期で読み込む。"""
        if 0 <= event.option_index < len(self._draft_ids):
            # 選択インデックスに対応する下書き ID を取得して読み込みワーカーを起動する
            draft_id = self._draft_ids[event.option_index]
            self.run_worker(partial(self._vm.load_draft, draft_id), exclusive=True, group="drafts_io")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """閉じる・再取得・読み込み・削除の各ボタン押下を処理する。"""
        button_id = event.button.id or ""

        if button_id == "btn-drafts-close":
            self.action_close_modal()
        elif button_id == "btn-drafts-refresh":
            self.run_worker(self._vm.refresh_drafts, exclusive=True, group="drafts_io")
        elif button_id == "btn-drafts-load":
            # 選択中の下書きが存在する場合のみ読み込みワーカーを実行する
            draft_id = self._selected_draft_id()
            if draft_id is not None:
                self.run_worker(
                    partial(self._vm.load_draft, draft_id),
                    exclusive=True,
                    group="drafts_io",
                )
        elif button_id == "btn-drafts-delete":
            # 選択中の下書きが存在する場合のみ削除ワーカーを実行する
            draft_id = self._selected_draft_id()
            if draft_id is not None:
                self.run_worker(
                    partial(self._vm.delete_draft, draft_id),
                    exclusive=True,
                    group="drafts_io",
                )

    def action_close_modal(self) -> None:
        """下書きモーダルを閉じる。"""
        self.dismiss(None)
