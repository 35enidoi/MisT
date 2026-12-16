"""各 ViewModel・Translator・TUI 画面群を結合するルート Textual アプリケーション。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Optional

from textual import events
from textual.app import App
from textual.worker import Worker, WorkerState

from mist.i18n.translator import Translator
from mist.model.app_model import AppModel
from mist.view.tui.navigation import handle_arrow_navigation
from mist.view.tui.screens.config import ConfigScreen, _try_open_browser
from mist.view.tui.screens.create_note import CreateNoteScreen
from mist.view.tui.screens.notification import NotificationScreen
from mist.view.tui.screens.reaction_select import ReactionSelectScreen
from mist.view.tui.screens.timeline import TimelineScreen
from mist.view.tui.widgets.splitter import DEFAULT_SPLIT_RATIO, clamp_split_ratio
from mist.viewmodel.config import ConfigViewModel
from mist.viewmodel.create_note import CreateNoteViewModel
from mist.viewmodel.notification import NotificationViewModel
from mist.viewmodel.reaction_select import ReactionSelectMode, ReactionSelectViewModel
from mist.viewmodel.timeline import TimelineViewModel

logger = logging.getLogger(__name__)

# TUI フロントエンド固有設定の保存名と既定値
TUI_FRONTEND_NAME = "tui"
DEFAULT_TUI_CONFIG = {
    "theme": "textual-dark",
    "timeline_split_ratio": DEFAULT_SPLIT_RATIO,
    "notification_split_ratio": DEFAULT_SPLIT_RATIO,
}


class MistTuiApp(App[None]):
    """MisT の Textual TUI フロントエンド本体（画面遷移・テーマ・分割比率を統括する）。"""

    TITLE = "MisT"

    def __init__(
        self,
        *,
        model: Optional[AppModel] = None,
        auto_load_timeline: bool = True,
        open_browser: Callable[[str], None] = _try_open_browser,
    ) -> None:
        """Model・各種 ViewModel・Translator を初期化して TUI アプリを構築する。"""
        super().__init__()
        self.model = model if model is not None else AppModel()
        self.timeline_vm = TimelineViewModel(self.model)
        self.config_vm = ConfigViewModel(self.model)
        self.create_note_vm = CreateNoteViewModel(self.model)
        self.reaction_vm = ReactionSelectViewModel(self.model)
        self.notification_vm = NotificationViewModel(self.model)
        self.translator = Translator(lang=self.model.config.lang)
        self._auto_load_timeline = auto_load_timeline
        self._open_browser = open_browser
        self._timeline_screen: Optional[TimelineScreen] = None

    async def on_mount(self) -> None:
        """TUI マウント時に保存済みテーマ・分割比率を復元し、タイムライン画面を起動する。"""
        logger.info(
            "TUI mounted (instance=%s, logged_in=%s, lang=%s)",
            self.model.current_instance,
            self.model.is_logged_in,
            self.translator.lang,
        )

        tui_config = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        saved_theme = tui_config.get("theme")

        if isinstance(saved_theme, str) and saved_theme in self.available_themes:
            # 保存済みテーマが現在利用可能なテーマ一覧に含まれる場合のみ適用する
            self.theme = saved_theme

        saved_ratio = tui_config.get("timeline_split_ratio", DEFAULT_SPLIT_RATIO)
        initial_ratio = (
            clamp_split_ratio(saved_ratio)
            if isinstance(saved_ratio, (int, float)) and not isinstance(saved_ratio, bool)
            else DEFAULT_SPLIT_RATIO
        )

        self._timeline_screen = TimelineScreen(
            self.timeline_vm,
            self.translator,
            on_open_config=self.open_config_screen,
            on_open_create_note=self.open_create_note_screen,
            on_open_reaction_select=self.open_note_reaction_screen,
            on_open_notifications=self.open_notification_screen,
            initial_split_ratio=initial_ratio,
            on_split_ratio_changed=self._save_split_ratio,
            auto_load=self._auto_load_timeline,
        )

        await self.push_screen(self._timeline_screen)
        self.run_worker(self._startup_initialize, exclusive=True, group="startup")

    async def on_unmount(self) -> None:
        """アプリ終了時に全 ViewModel の購読を解除し、Model リソースをクローズする。"""
        self.timeline_vm.dispose()
        self.config_vm.dispose()
        self.create_note_vm.dispose()
        self.reaction_vm.dispose()
        self.notification_vm.dispose()

        await self.model.aclose()

    def on_key(self, event: events.Key) -> None:
        """矢印キー入力を空間フォーカス移動へ委譲し、処理済みなら伝搬を止める。"""
        if handle_arrow_navigation(self.screen, event.key):
            event.stop()
            event.prevent_default()

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        """バックグラウンドワーカーの未捕捉例外をログファイルへ記録する。"""
        if event.state == WorkerState.ERROR and event.worker.error is not None:
            # ワーカー失敗時のスタックトレースを診断用ログへ残す
            logger.error(
                "Unhandled worker error in %s (group=%s)",
                event.worker.name,
                event.worker.group,
                exc_info=event.worker.error,
            )

    def _handle_exception(self, error: Exception) -> None:
        """Textual 内部で捕捉された未処理例外をログに記録した上で既定ハンドラへ渡す。"""
        logger.exception("Unhandled Textual exception", exc_info=error)
        super()._handle_exception(error)

    def open_config_screen(self) -> None:
        """設定・アカウント管理画面をプッシュ表示する。"""
        config_screen = ConfigScreen(
            self.config_vm,
            self.translator,
            on_language_changed=self._apply_language,
            on_theme_changed=self._apply_theme,
            on_open_deck_picker=self.open_deck_emoji_picker,
            open_browser=self._open_browser,
        )

        self.push_screen(config_screen)

    def open_create_note_screen(
        self,
        reply_id: Optional[str] = None,
        renote_id: Optional[str] = None,
    ) -> None:
        """ノート作成画面を開く。返信先・引用先 ID が指定されていれば ViewModel に反映する。"""
        if reply_id is not None or renote_id is not None:
            # 返信または引用リノート指定時のみ対象ノート ID を上書きする
            self.create_note_vm.set_reply_target(reply_id)
            self.create_note_vm.set_renote_target(renote_id)

        create_note_screen = CreateNoteScreen(
            self.create_note_vm,
            self.translator,
            on_open_emoji_picker=self.open_draft_emoji_picker,
        )

        self.push_screen(create_note_screen)

    def open_note_reaction_screen(self, note_id: str) -> None:
        """指定ノートへリアクション送信するための絵文字選択画面を開く。"""
        self.reaction_vm.configure(ReactionSelectMode.REACT_NOTE, target_note_id=note_id)
        reaction_screen = ReactionSelectScreen(self.reaction_vm, self.translator)

        self.push_screen(reaction_screen)

    def open_deck_emoji_picker(self) -> None:
        """リアクションデッキへ絵文字を追加するための絵文字選択画面を開く。"""
        self.reaction_vm.configure(ReactionSelectMode.ADD_TO_DECK)
        reaction_screen = ReactionSelectScreen(self.reaction_vm, self.translator)

        self.push_screen(reaction_screen)

    def open_draft_emoji_picker(self) -> None:
        """投稿本文へ絵文字を挿入するための絵文字選択画面を開く。"""
        self.reaction_vm.configure(ReactionSelectMode.INSERT_EMOJI)
        reaction_screen = ReactionSelectScreen(
            self.reaction_vm,
            self.translator,
            on_completed=self.create_note_vm.insert_emoji,
        )

        self.push_screen(reaction_screen)

    def open_notification_screen(self) -> None:
        """保存済みのペイン分割比率を復元して通知画面をプッシュ表示する。"""
        tui_config = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        saved_ratio = tui_config.get("notification_split_ratio", DEFAULT_SPLIT_RATIO)
        initial_ratio = (
            clamp_split_ratio(saved_ratio)
            if isinstance(saved_ratio, (int, float)) and not isinstance(saved_ratio, bool)
            else DEFAULT_SPLIT_RATIO
        )

        notification_screen = NotificationScreen(
            self.notification_vm,
            self.translator,
            on_react_note=self.open_note_reaction_screen,
            on_reply_note=lambda note_id: self.open_create_note_screen(reply_id=note_id),
            on_quote_note=lambda note_id: self.open_create_note_screen(renote_id=note_id),
            initial_split_ratio=initial_ratio,
            on_split_ratio_changed=self._save_notification_split_ratio,
        )

        self.push_screen(notification_screen)

    def _apply_language(self, lang: str) -> None:
        """表示言語を切り替え、マウント済みタイムライン画面の翻訳表示を再描画する。"""
        self.translator.set_language(lang)

        if self._timeline_screen is not None and self._timeline_screen.is_mounted:
            # 既に表示中のタイムライン画面にも新しい言語設定を即時反映する
            self._timeline_screen.refresh_translations()

    def _apply_theme(self, theme: str) -> None:
        """指定された Textual テーマを適用し、TUI フロントエンド設定へ永続化する。"""
        if theme not in self.available_themes or theme == self.theme:
            return

        self.theme = theme

        current_config = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        current_config["theme"] = theme
        self.config_vm.save_frontend_config(TUI_FRONTEND_NAME, current_config)

    def _save_split_ratio(self, ratio: float) -> None:
        """タイムライン画面のペイン分割比率を保存する。"""
        self._save_tui_ratio("timeline_split_ratio", ratio)

    def _save_notification_split_ratio(self, ratio: float) -> None:
        """通知画面のペイン分割比率を保存する。"""
        self._save_tui_ratio("notification_split_ratio", ratio)

    def _save_tui_ratio(self, key: str, ratio: float) -> None:
        """指定キーのペイン分割比率を許容範囲に収めて通知なしで保存する。"""
        current_config = self.config_vm.get_frontend_config(
            TUI_FRONTEND_NAME,
            DEFAULT_TUI_CONFIG,
        )
        current_config[key] = round(clamp_split_ratio(ratio), 3)

        self.config_vm.save_frontend_config(
            TUI_FRONTEND_NAME,
            current_config,
            notify=False,
        )

    async def _startup_initialize(self) -> None:
        """起動時の非同期初期化（セッション検証・ストリーミング開始など）を実行する。"""
        await self.model.initialize()
