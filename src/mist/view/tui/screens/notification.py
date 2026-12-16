"""NotificationViewModel と連携する Textual の通知センター画面。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Hashable
from typing import ClassVar, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, ListItem, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import NotificationType
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import NOTIFICATION_LIST_ITEM_CSS, NOTIFICATION_SCREEN_CSS
from mist.view.tui.widgets.note_widgets import (
    NoteDetailPanel,
    ScrollNotifyListView,
    apply_list_selection,
    sync_list_view_incremental,
)
from mist.view.tui.widgets.splitter import (
    DEFAULT_SPLIT_RATIO,
    SPLIT_STEP,
    PaneSplitter,
    clamp_split_ratio,
)
from mist.viewmodel.base import (
    ErrorFeedbackEvent,
    InfoFeedbackEvent,
    StateChangedEvent,
    ViewModelEvent,
)
from mist.viewmodel.notification import (
    FILTERABLE_NOTIFICATION_TYPES,
    NotificationViewItem,
    NotificationViewModel,
)


class _NotificationListItem(ListItem):
    """通知一覧リストの 1 件分を表示する ListItem ウィジェット。"""

    DEFAULT_CSS = NOTIFICATION_LIST_ITEM_CSS

    def __init__(self, item: NotificationViewItem, translator: Translator) -> None:
        """通知リスト項目を初期化する。

        Args:
            item: 表示対象となる通知ビュー項目。
            translator: 通知種別やサマリ文言の翻訳に使用する Translator。
        """
        super().__init__()
        self.notification_id = item.id
        self._item = item
        self._translator = translator
        self._label: Optional[Static] = None

    def compose(self) -> ComposeResult:
        """通知サマリ表示用のラベルウィジェットを生成する。"""
        self._label = Static(self._render_summary(), markup=False)

        yield self._label

    def update_item(self, item: NotificationViewItem) -> None:
        """保持している通知データを差し替え、マウント済みであれば表示を再描画する。"""
        self._item = item
        self.notification_id = item.id

        if self._label is not None and self._label.is_mounted:
            # 既に画面へマウント済みのラベルのみ差分更新する
            self._label.update(self._render_summary())

    def _render_summary(self) -> Text:
        """通知種別・実行ユーザー・関連ノート抜粋からサマリ用 Rich Text を組み立てる。"""
        notification = self._item
        notification_label = self._translator.t(f"notification.type.{notification.type.value}")
        summary_text = Text()

        summary_text.append(f"[{notification_label}] ", style="bold cyan")

        if notification.type is NotificationType.FOLLOW:
            # フォロー通知ではフォローしたユーザー名を表示する
            summary_text.append(
                self._translator.t(
                    "notification.summary_follow",
                    actor=notification.actor_display_name,
                )
            )
        elif notification.type is NotificationType.REACTION:
            # リアクション通知では実行ユーザー名と付与されたリアクションを表示する
            summary_text.append(
                self._translator.t(
                    "notification.summary_reaction",
                    actor=notification.actor_display_name,
                    reaction=notification.reaction or "?",
                )
            )
        else:
            # 返信・メンション・リノート等のノート系通知では実行者と種別を表示する
            summary_text.append(
                self._translator.t(
                    "notification.summary_note",
                    actor=notification.actor_display_name,
                    kind=notification_label,
                )
            )

        if notification.note and notification.note.text:
            # 関連ノートに本文がある場合は 1 行 60 文字以内の抜粋を 2 行目に添える
            single_line_text = " ".join(notification.note.text.splitlines()).strip()
            note_preview = (
                single_line_text
                if len(single_line_text) <= 60
                else single_line_text[:59] + "…"
            )

            summary_text.append(f"\n{note_preview}", style="dim")

        return summary_text


class NotificationScreen(Screen[None]):
    """種別フィルタ・可変スプリッタ・区切り線・無限スクロールを備えた通知センター画面。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "go_back", "Back"),
        Binding("r", "refresh_notifications", "Refresh"),
        Binding("j", "cursor_down", "Next", show=False),
        Binding("k", "cursor_up", "Prev", show=False),
        Binding("[", "shrink_split", "Narrow Left", show=False),
        Binding("]", "expand_split", "Widen Left", show=False),
        Binding("t", "toggle_follow_latest", "Follow Top", show=False),
    ]

    _BINDING_KEYS: ClassVar[dict[str, str]] = {
        "go_back": "binding.back",
        "refresh_notifications": "binding.refresh",
        "cursor_down": "binding.next",
        "cursor_up": "binding.prev",
        "shrink_split": "binding.shrink_split",
        "expand_split": "binding.expand_split",
        "toggle_follow_latest": "binding.follow_latest",
    }

    DEFAULT_CSS = NOTIFICATION_SCREEN_CSS
    _STREAM_SYNC_COOLDOWN_SECONDS = 0.08

    def __init__(
        self,
        vm: NotificationViewModel,
        translator: Translator,
        *,
        on_react_note: Callable[[str], None],
        on_reply_note: Callable[[str], None],
        on_quote_note: Callable[[str], None],
        initial_split_ratio: float = DEFAULT_SPLIT_RATIO,
        on_split_ratio_changed: Optional[Callable[[float], None]] = None,
        auto_load: bool = True,
    ) -> None:
        """通知センター画面を初期化する。

        Args:
            vm: 通知一覧と選択状態を管理する ViewModel。
            translator: UI 文言の翻訳に使用する Translator。
            on_react_note: 選択中ノートへのリアクション画面を開くコールバック。
            on_reply_note: 選択中ノートへの返信画面を開くコールバック。
            on_quote_note: 選択中ノートの引用投稿画面を開くコールバック。
            initial_split_ratio: 左ペイン幅の初期分割比率。
            on_split_ratio_changed: 分割比率が確定した際に永続化するコールバック。
            auto_load: マウント時に通知が空なら自動読み込みを行うかどうか。
        """
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_react_note = on_react_note
        self._on_reply_note = on_reply_note
        self._on_quote_note = on_quote_note
        self._split_ratio = clamp_split_ratio(initial_split_ratio)
        self._on_split_ratio_changed = on_split_ratio_changed
        self._auto_load = auto_load
        self._unsub: Optional[Callable[[], None]] = None
        self._rendered_signature: tuple[tuple[str, Hashable], ...] = ()
        self._syncing_list = False
        self._list_sync_running = False
        self._list_sync_dirty = False
        self._list_sync_force = False
        self._list_sync_immediate = False
        self._last_stream_sync_at = 0.0
        self._initial_focus_done = False
        self._last_follow_btn_state: Optional[tuple[bool, str]] = None
        self._last_rendered_selected: Optional[NotificationViewItem] = None
        self._has_rendered_detail = False
        self._last_highlighted_index: Optional[int] = None

    @property
    def split_ratio(self) -> float:
        """現在の左右ペイン分割比率を返す。"""
        return self._split_ratio

    def compose(self) -> ComposeResult:
        """通知センター画面のツールバー・フィルタ・2 ペイン領域を構築する。"""
        yield Header()

        # 上部ツールバー（戻る・更新・全フィルタ有効化）
        with Horizontal(id="ntf-toolbar"):
            yield Button(self._translator.t("common.back"), id="btn-back")
            yield Button(
                self._translator.t("notification.refresh"),
                id="btn-ntf-refresh",
                variant="primary",
            )
            yield Button(self._translator.t("common.all"), id="btn-filter-all")

        # 通知種別ごとのトグルフィルタ行
        with Horizontal(id="ntf-filters"):
            for notification_type in FILTERABLE_NOTIFICATION_TYPES:
                yield Button(
                    self._translator.t(f"notification.type.{notification_type.value}"),
                    id=f"btn-filter-{notification_type.value}",
                )

        # 左ペイン（通知リスト）と右ペイン（関連ノート詳細・操作）の 2 分割ボディ
        with Horizontal(id="ntf-body"):
            with Vertical(id="ntf-list-pane"):
                with Horizontal(id="ntf-list-header"):
                    yield Button(
                        self._translator.t("list.follow_latest_off"),
                        id="btn-ntf-follow-latest",
                        compact=True,
                    )

                yield Static(
                    self._translator.t("notification.empty"),
                    id="ntf-empty",
                    markup=False,
                )
                yield ScrollNotifyListView(
                    on_near_bottom=self._on_list_scrolled_near_bottom,
                    on_near_top=self._on_list_scrolled_near_top,
                    id="ntf-list",
                )

            yield PaneSplitter(
                on_resize=self._apply_split_ratio,
                on_drag_end=self._persist_split_ratio,
                id="ntf-splitter",
            )

            with Vertical(id="ntf-detail-pane"):
                yield Static("", id="ntf-header-summary", markup=False)

                with Horizontal(id="ntf-note-actions"):
                    yield Button(
                        self._translator.t("timeline.action_renote"),
                        id="btn-ntf-rn",
                    )
                    yield Button(
                        self._translator.t("timeline.action_react"),
                        id="btn-ntf-react",
                    )
                    yield Button(
                        self._translator.t("timeline.action_reply"),
                        id="btn-ntf-reply",
                    )
                    yield Button(
                        self._translator.t("timeline.action_quote"),
                        id="btn-ntf-quote",
                    )

                yield NoteDetailPanel(self._translator, id="ntf-note-detail")

        yield Footer()

    def on_mount(self) -> None:
        """画面マウント時に購読開始・初期描画・必要に応じた通知取得を行う。"""
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._apply_split_ratio(self._split_ratio)
        self._render_filter_buttons()
        self._render_follow_latest_button()
        self._schedule_list_rebuild(force=True)

        if self._auto_load and self._vm.is_logged_in and not self._vm.notifications:
            # 自動読み込み有効かつログイン済みでキャッシュが空のため初回通知一覧を取得する
            self.run_worker(self._vm.refresh, exclusive=True, group="ntf_fetch")

    def on_unmount(self) -> None:
        """画面アンマウント時に ViewModel のイベント購読を解除する。"""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        """ViewModel からの通知イベントを解釈して一覧・詳細・フィードバックを更新する。"""
        if isinstance(event, StateChangedEvent):
            if event.scope == "selection":
                # 選択通知のみ変化したためリスト全体は再構築せず選択位置と詳細だけ同期する
                self._sync_selection_only(scroll_to_selection=True)
            elif event.scope == "follow_latest":
                # 最新追従モードの切替をボタン表示と選択位置へ反映する
                self._render_follow_latest_button()
                self._sync_selection_only(scroll_to_selection=self._vm.follow_latest)
            elif event.scope in ("notifications_stream", "items"):
                # ストリーミング新着や個別項目更新はクールダウン付きでまとめて再描画する
                self._schedule_list_rebuild(stream_burst=True)
            elif event.scope == "filter":
                # フィルタ条件変更時はフィルタボタン表示を更新して即座に一覧を再構築する
                self._render_filter_buttons()
                self._schedule_list_rebuild()
            elif event.scope in ("notifications", "session"):
                # 通知一覧全体の再取得やセッション変化時は全ヘッダと一覧を再同期する
                self._render_filter_buttons()
                self._render_follow_latest_button()
                self._schedule_list_rebuild()
        elif isinstance(event, ErrorFeedbackEvent):
            # エラー情報を翻訳してエラートーストを表示する
            error_message = self._translator.translate_error(event.code, event.params, event.detail)

            self.notify(error_message, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            # 情報通知を翻訳して情報トーストを表示する
            info_message = self._translator.t(event.code, **event.params)

            self.notify(info_message, severity="information")

    def _render_filter_buttons(self) -> None:
        """有効になっている通知種別に応じて各フィルタボタンの強調表示を更新する。"""
        enabled_types = self._vm.enabled_types

        for notification_type in FILTERABLE_NOTIFICATION_TYPES:
            filter_button = self.query_one(f"#btn-filter-{notification_type.value}", Button)
            target_variant = "success" if notification_type in enabled_types else "default"

            if filter_button.variant != target_variant:
                filter_button.variant = target_variant

    def _render_follow_latest_button(self) -> None:
        """最新通知への自動追従トグルボタンの表示状態とラベルを更新する。"""
        follow_state = (self._vm.follow_latest, self._translator.lang)

        if follow_state == self._last_follow_btn_state:
            return

        self._last_follow_btn_state = follow_state
        follow_button = self.query_one("#btn-ntf-follow-latest", Button)

        follow_button.variant = "success" if self._vm.follow_latest else "default"
        follow_button.label = self._translator.t(
            "list.follow_latest_on" if self._vm.follow_latest else "list.follow_latest_off"
        )

    def _schedule_list_rebuild(self, *, force: bool = False, stream_burst: bool = False) -> None:
        """実行中の DOM 更新をキャンセルせずに通知一覧の再同期をコアレス予約する。"""
        self._list_sync_dirty = True
        self._list_sync_force = self._list_sync_force or force

        if not stream_burst:
            # ユーザー操作や全件再取得などバースト以外の更新は即時反映フラグを立てる
            self._list_sync_immediate = True

        if not self._list_sync_running:
            # 既に同期ループが動いていない場合のみ非排他ワーカーを起動する
            self._list_sync_running = True
            self.run_worker(self._drain_list_rebuild, exclusive=False, group="ntf_list")

    async def _drain_list_rebuild(self) -> None:
        """予約された通知一覧の再同期要求をクールダウン付きで順次消化する。"""
        try:
            while self._list_sync_dirty and self.is_attached:
                is_immediate = self._list_sync_immediate or self._list_sync_force

                if not is_immediate:
                    # ストリーミング連打時の描画負荷を抑えるため短いクールダウンを待つ
                    elapsed_seconds = time.monotonic() - self._last_stream_sync_at
                    remaining_seconds = self._STREAM_SYNC_COOLDOWN_SECONDS - elapsed_seconds

                    if remaining_seconds > 0:
                        await asyncio.sleep(remaining_seconds)

                        if not self.is_attached:
                            break

                force_refresh = self._list_sync_force
                is_stream_update = not (self._list_sync_immediate or force_refresh)
                self._list_sync_dirty = False
                self._list_sync_force = False
                self._list_sync_immediate = False

                await self._rebuild_list(force=force_refresh)

                if is_stream_update:
                    self._last_stream_sync_at = time.monotonic()
                else:
                    self._last_stream_sync_at = 0.0
        finally:
            self._list_sync_running = False

    async def _rebuild_list(self, *, force: bool = False) -> None:
        """通知一覧の差分を計算し ListView と選択中詳細パネルを安全に同期する。"""
        if not self.is_attached:
            return

        notifications = self._vm.notifications
        signatures: tuple[tuple[str, Hashable], ...] = tuple(
            (
                notification.id,
                (
                    notification.type,
                    notification.reaction,
                    (
                        notification.note.note_id,
                        notification.note.reactions,
                        notification.note.my_reaction,
                        notification.note.text,
                    )
                    if notification.note is not None
                    else None,
                ),
            )
            for notification in notifications
        )
        empty_label = self.query_one("#ntf-empty", Static)
        list_view = self.query_one("#ntf-list", ListView)

        if not list_view.is_attached:
            return

        empty_label.display = len(notifications) == 0
        list_view.display = len(notifications) > 0

        self._syncing_list = True

        try:
            self._rendered_signature = await sync_list_view_incremental(
                list_view,
                notifications,
                signatures,
                self._rendered_signature,
                make_widget=lambda notification: _NotificationListItem(
                    notification,
                    self._translator,
                ),
                selected_index=self._vm.selected_index,
                force_refresh_text=force,
                follow_latest=self._vm.follow_latest,
            )
        finally:
            self._syncing_list = False

        if not self.is_attached or not list_view.is_attached:
            return

        self._render_follow_latest_button()
        self._render_selected_detail()

        if notifications and not self._initial_focus_done:
            # 初回データ表示時のみ通知リストへキーボードフォーカスを移す
            self._initial_focus_done = True
            list_view.focus()

    def _sync_selection_only(self, *, scroll_to_selection: bool = False) -> None:
        """リスト項目を再構築せずハイライト位置と右ペイン詳細のみを同期する。"""
        list_view = self.query_one("#ntf-list", ListView)

        self._syncing_list = True

        try:
            apply_list_selection(
                list_view,
                self._vm.selected_index,
                scroll_to_selection=scroll_to_selection,
            )
        finally:
            self._syncing_list = False

        self._render_selected_detail()

    def _render_selected_detail(self) -> None:
        """現在選択中の通知サマリヘッダと関連ノート詳細パネルを描画する。"""
        selected_notification = self._vm.selected_notification

        if self._has_rendered_detail and selected_notification == self._last_rendered_selected:
            return

        self._has_rendered_detail = True
        self._last_rendered_selected = selected_notification

        header_summary = self.query_one("#ntf-header-summary", Static)
        detail_panel = self.query_one("#ntf-note-detail", NoteDetailPanel)
        action_bar = self.query_one("#ntf-note-actions", Horizontal)

        if selected_notification is None:
            # 選択通知がない場合は案内文を表示しノート操作ボタンを隠す
            header_summary.update(self._translator.t("notification.select_prompt"))
            detail_panel.show_note(None)
            action_bar.display = False
            return

        notification_label = self._translator.t(
            f"notification.type.{selected_notification.type.value}"
        )
        summary_line = (
            f"[{notification_label}] "
            f"{selected_notification.actor_display_name} "
            f"{selected_notification.actor_acct}"
        )

        if selected_notification.reaction:
            summary_line += f"  ({selected_notification.reaction})"

        header_summary.update(summary_line)
        detail_panel.show_note(selected_notification.note)
        action_bar.display = selected_notification.note is not None

    def _maybe_auto_load_more(self, *, from_scroll: bool = False) -> None:
        """下端付近への到達判定を満たす場合に過去の通知を追加読み込みする。"""
        should_load = (
            self._vm.can_auto_load_more_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_more()
        )

        if should_load:
            self.run_worker(self._vm.load_more, exclusive=True, group="ntf_fetch")

    def _maybe_auto_load_newer(self, *, from_scroll: bool = False) -> None:
        """上端付近への到達判定を満たす場合に新しい通知ウィンドウへ戻す。"""
        should_load = (
            self._vm.can_auto_load_newer_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_newer()
        )

        if should_load:
            self._vm.load_newer()

    def _on_list_scrolled_near_bottom(self) -> None:
        """通知リストが下端付近までスクロールされた際に過去通知の自動読み込みを試みる。"""
        if not self._syncing_list:
            self._maybe_auto_load_more(from_scroll=True)

    def _on_list_scrolled_near_top(self) -> None:
        """通知リストが上端付近までスクロールされた際に新着通知側の自動読み込みを試みる。"""
        if not self._syncing_list:
            self._maybe_auto_load_newer(from_scroll=True)

    def _apply_split_ratio(self, ratio: float) -> None:
        """左右ペインの分割比率を安全な範囲に丸めて左ペイン幅へ適用する。"""
        clamped_ratio = clamp_split_ratio(ratio)
        self._split_ratio = clamped_ratio
        left_pane = self.query_one("#ntf-list-pane", Vertical)

        left_pane.styles.width = f"{round(clamped_ratio * 100)}%"

    def _persist_split_ratio(self) -> None:
        """確定した左右ペイン分割比率をコールバック経由で設定へ保存する。"""
        if self._on_split_ratio_changed is not None:
            self._on_split_ratio_changed(self._split_ratio)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        """通知リストのハイライト移動を ViewModel へ伝え、移動方向に応じた自動読み込みを行う。"""
        if self._syncing_list or event.item is None:
            return

        if isinstance(event.item, _NotificationListItem):
            previous_index = self._last_highlighted_index

            self._vm.select_notification(event.item.notification_id)
            current_index = self._vm.selected_index
            self._last_highlighted_index = current_index

            if (
                previous_index is not None
                and current_index is not None
                and current_index < previous_index
            ):
                # 上方向へ移動しているため新しい側のウィンドウ読み込みを判定する
                self._maybe_auto_load_newer()
            else:
                # 下方向または初回選択のため過去側の追加読み込みを判定する
                self._maybe_auto_load_more()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """通知リスト項目が確定選択された際に選択状態を同期する。"""
        if isinstance(event.item, _NotificationListItem):
            self._vm.select_notification(event.item.notification_id)
            self._last_highlighted_index = self._vm.selected_index
            self._maybe_auto_load_more()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """ツールバー・フィルタ・関連ノート操作の各ボタン押下イベントを処理する。"""
        button_id = event.button.id or ""

        if button_id == "btn-back":
            self.action_go_back()
        elif button_id == "btn-ntf-refresh":
            self.action_refresh_notifications()
        elif button_id == "btn-filter-all":
            self._vm.enable_all_filters()
        elif button_id.startswith("btn-filter-"):
            # ボタン ID の接尾辞から通知種別を復元してフィルタの有効・無効を切り替える
            raw_notification_type = button_id.removeprefix("btn-filter-")

            self._vm.toggle_filter(NotificationType.parse(raw_notification_type))
        elif button_id == "btn-ntf-follow-latest":
            self.action_toggle_follow_latest()
        elif button_id == "btn-ntf-rn":
            self.run_worker(self._vm.renote_selected, exclusive=True, group="ntf_act")
        elif button_id == "btn-ntf-react" and self._vm.target_note_id:
            # 関連ノートが存在するためリアクション選択画面を開く
            self._on_react_note(self._vm.target_note_id)
        elif button_id == "btn-ntf-reply" and self._vm.target_note_id:
            # 関連ノートが存在するため返信作成画面を開く
            self._on_reply_note(self._vm.target_note_id)
        elif button_id == "btn-ntf-quote" and self._vm.target_note_id:
            # 関連ノートが存在するため引用投稿作成画面を開く
            self._on_quote_note(self._vm.target_note_id)

    def action_refresh_notifications(self) -> None:
        """通知一覧をサーバーから再取得する。"""
        self.run_worker(self._vm.refresh, exclusive=True, group="ntf_fetch")

    def action_cursor_down(self) -> None:
        """選択中の通知を 1 件下へ移動し、必要に応じて過去通知を読み込む。"""
        self._vm.select_next()
        self._maybe_auto_load_more()

    def action_cursor_up(self) -> None:
        """選択中の通知を 1 件上へ移動し、必要に応じて新しい通知を読み込む。"""
        self._vm.select_prev()
        self._maybe_auto_load_newer()

    def action_shrink_split(self) -> None:
        """左ペイン幅を 1 ステップ狭めて設定へ保存する。"""
        self._apply_split_ratio(self._split_ratio - SPLIT_STEP)
        self._persist_split_ratio()

    def action_expand_split(self) -> None:
        """左ペイン幅を 1 ステップ広げて設定へ保存する。"""
        self._apply_split_ratio(self._split_ratio + SPLIT_STEP)
        self._persist_split_ratio()

    def action_toggle_follow_latest(self) -> None:
        """最新通知への自動追従モードを切り替える。"""
        self._vm.toggle_follow_latest()

    def action_go_back(self) -> None:
        """通知センター画面を閉じて前の画面へ戻る。"""
        self.app.pop_screen()
