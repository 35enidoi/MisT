"""TimelineViewModel と Observer パターンで連携する Textual のメインタイムライン画面。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Hashable
from functools import partial
from typing import ClassVar, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import TimelineType
from mist.view.tui.bindings import translate_screen_bindings
from mist.view.tui.css import TIMELINE_SCREEN_CSS
from mist.view.tui.screens.confirm_modal import ConfirmModal
from mist.view.tui.widgets.note_widgets import (
    NoteDetailPanel,
    NoteListItem,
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
from mist.viewmodel.timeline import TimelineViewModel


class TimelineScreen(Screen[None]):
    """スクロール可能なノート一覧と選択中ノート詳細・操作バーを備えるメインタイムライン画面。"""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("r", "refresh_tl", "Refresh"),
        Binding("m", "load_more", "More", show=False),
        Binding("n", "new_note", "Post"),
        Binding("f", "open_notifications", "Notif"),
        Binding("c", "open_config", "Config"),
        Binding("b", "renote_selected", "RN", show=False),
        Binding("e", "react_selected", "React", show=False),
        Binding("a", "reply_selected", "Reply", show=False),
        Binding("u", "quote_selected", "Quote", show=False),
        Binding("1", "tl_htl", "HTL", show=False),
        Binding("2", "tl_ltl", "LTL", show=False),
        Binding("3", "tl_stl", "STL", show=False),
        Binding("4", "tl_gtl", "GTL", show=False),
        Binding("j", "cursor_down", "Next", show=False),
        Binding("k", "cursor_up", "Prev", show=False),
        Binding("[", "shrink_split", "Narrow TL", show=False),
        Binding("]", "expand_split", "Widen TL", show=False),
        Binding("t", "toggle_follow_latest", "Follow Top", show=False),
        Binding("q", "quit_app", "Quit"),
    ]

    _BINDING_KEYS: ClassVar[dict[str, str]] = {
        "refresh_tl": "binding.refresh",
        "load_more": "binding.load_more",
        "new_note": "binding.new_note",
        "open_notifications": "binding.notifications",
        "open_config": "binding.config",
        "renote_selected": "binding.renote",
        "react_selected": "binding.react",
        "reply_selected": "binding.reply",
        "quote_selected": "binding.quote",
        "tl_htl": "binding.tl_htl",
        "tl_ltl": "binding.tl_ltl",
        "tl_stl": "binding.tl_stl",
        "tl_gtl": "binding.tl_gtl",
        "cursor_down": "binding.next",
        "cursor_up": "binding.prev",
        "shrink_split": "binding.shrink_split",
        "expand_split": "binding.expand_split",
        "toggle_follow_latest": "binding.follow_latest",
        "quit_app": "binding.quit",
    }

    DEFAULT_CSS = TIMELINE_SCREEN_CSS
    _STREAM_SYNC_COOLDOWN_SECONDS = 0.08

    def __init__(
        self,
        vm: TimelineViewModel,
        translator: Translator,
        *,
        on_open_config: Callable[[], None],
        on_open_create_note: Callable[[Optional[str], Optional[str]], None],
        on_open_reaction_select: Callable[[str], None],
        on_open_notifications: Callable[[], None],
        initial_split_ratio: float = DEFAULT_SPLIT_RATIO,
        on_split_ratio_changed: Optional[Callable[[float], None]] = None,
        auto_load: bool = True,
    ) -> None:
        """タイムライン画面を初期化する。

        Args:
            vm: タイムラインのノート一覧と選択状態を管理する ViewModel。
            translator: UI 文言の翻訳に使用する Translator。
            on_open_config: 設定画面を開くコールバック。
            on_open_create_note: ノート作成画面を開くコールバック（reply_id, renote_id）。
            on_open_reaction_select: リアクション選択画面を開くコールバック。
            on_open_notifications: 通知センター画面を開くコールバック。
            initial_split_ratio: 左ペイン幅の初期分割比率。
            on_split_ratio_changed: 分割比率が確定した際に永続化するコールバック。
            auto_load: マウント時にノートが空なら自動読み込みを行うかどうか。
        """
        super().__init__()
        self._vm = vm
        self._translator = translator
        self._on_open_config = on_open_config
        self._on_open_create_note = on_open_create_note
        self._on_open_reaction_select = on_open_reaction_select
        self._on_open_notifications = on_open_notifications
        self._split_ratio = clamp_split_ratio(initial_split_ratio)
        self._on_split_ratio_changed = on_split_ratio_changed
        self._auto_load = auto_load
        self._unsub: Optional[Callable[[], None]] = None
        self._rendered_note_signature: tuple[tuple[str, Hashable], ...] = ()
        self._syncing_list = False
        self._list_sync_running = False
        self._list_sync_dirty = False
        self._list_sync_force = False
        self._list_sync_immediate = False
        self._last_stream_sync_at = 0.0
        self._initial_focus_done = False
        self._last_status_text: Optional[str] = None
        self._last_toolbar_state: Optional[tuple[bool, TimelineType, str]] = None
        self._last_follow_btn_state: Optional[tuple[bool, str]] = None
        self._last_can_act: Optional[bool] = None
        self._last_rendered_lang: str = translator.lang
        self._last_highlighted_index: Optional[int] = None

    def compose(self) -> ComposeResult:
        """タイムライン画面のツールバー・ステータス行・2 ペイン領域を構築する。"""
        yield Header()

        # 上部ツールバー（タイムライン切替・更新・投稿・通知・設定）
        with Horizontal(id="tl-toolbar"):
            yield Button(self._translator.t("timeline.type.HTL"), id="btn-tl-HTL")
            yield Button(self._translator.t("timeline.type.LTL"), id="btn-tl-LTL")
            yield Button(self._translator.t("timeline.type.STL"), id="btn-tl-STL")
            yield Button(self._translator.t("timeline.type.GTL"), id="btn-tl-GTL")
            yield Button(
                self._translator.t("timeline.refresh"),
                id="btn-refresh",
                variant="primary",
            )
            yield Button(
                self._translator.t("timeline.new_note"),
                id="btn-new-note",
                variant="success",
            )
            yield Button(self._translator.t("timeline.notifications"), id="btn-notifications")
            yield Button(self._translator.t("timeline.config"), id="btn-config")

        # 現在の接続先・アカウント・ストリーム状態を示すステータスバー
        yield Static("", id="tl-status", markup=False)

        # 左ペイン（ノート一覧）と右ペイン（ノート詳細・アクション）の 2 分割ボディ
        with Horizontal(id="tl-body"):
            with Vertical(id="note-list-pane"):
                with Horizontal(id="note-list-header"):
                    yield Button(
                        self._translator.t("list.follow_latest_off"),
                        id="btn-tl-follow-latest",
                        compact=True,
                    )

                yield Static(
                    self._translator.t("timeline.empty"),
                    id="note-list-empty",
                    markup=False,
                )
                yield ScrollNotifyListView(
                    on_near_bottom=self._on_list_scrolled_near_bottom,
                    on_near_top=self._on_list_scrolled_near_top,
                    id="note-list",
                )

            yield PaneSplitter(
                on_resize=self._apply_split_ratio,
                on_drag_end=self._persist_split_ratio,
                id="tl-splitter",
            )

            with Vertical(id="note-detail-column"):
                with Horizontal(id="note-actions-bar"):
                    yield Button(self._translator.t("timeline.action_renote"), id="btn-act-rn")
                    yield Button(self._translator.t("timeline.action_react"), id="btn-act-react")
                    yield Button(self._translator.t("timeline.action_reply"), id="btn-act-reply")
                    yield Button(self._translator.t("timeline.action_quote"), id="btn-act-quote")

                yield NoteDetailPanel(self._translator, id="note-detail-pane")

        yield Footer()

    @property
    def split_ratio(self) -> float:
        """現在の左右ペイン分割比率を返す。"""
        return self._split_ratio

    def on_mount(self) -> None:
        """画面マウント時に購読開始・初期描画・必要に応じたタイムライン取得を行う。"""
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self._unsub = self._vm.subscribe(self._on_vm_event)
        self._apply_split_ratio(self._split_ratio)
        self._render_chrome()
        self._schedule_list_sync(force=True)

        if self._auto_load and not self._vm.notes:
            # 自動読み込み有効かつキャッシュが空のため初回タイムラインを取得する
            self.run_worker(self._vm.refresh, exclusive=True, group="tl_fetch")

    def on_unmount(self) -> None:
        """画面アンマウント時に ViewModel のイベント購読を解除する。"""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def on_screen_resume(self) -> None:
        """別画面から戻った際に言語変更の有無を確認し、UI とノート一覧を再同期する。"""
        lang_changed = self._translator.lang != self._last_rendered_lang

        if lang_changed:
            # 設定画面で言語が変更されていたため画面全体の翻訳を再適用する
            self.refresh_translations()

        self._render_chrome()
        self._schedule_list_sync(force=lang_changed)

    def refresh_translations(self) -> None:
        """現在の言語設定に合わせてタイムライン画面内の全固定文言を再翻訳する。"""
        self._last_rendered_lang = self._translator.lang
        translate_screen_bindings(self, self._translator, self._BINDING_KEYS)
        self.query_one("#btn-refresh", Button).label = self._translator.t("timeline.refresh")
        self.query_one("#btn-new-note", Button).label = self._translator.t("timeline.new_note")
        self.query_one("#btn-notifications", Button).label = self._translator.t(
            "timeline.notifications"
        )
        self.query_one("#btn-config", Button).label = self._translator.t("timeline.config")
        self.query_one("#btn-act-rn", Button).label = self._translator.t("timeline.action_renote")
        self.query_one("#btn-act-react", Button).label = self._translator.t("timeline.action_react")
        self.query_one("#btn-act-reply", Button).label = self._translator.t("timeline.action_reply")
        self.query_one("#btn-act-quote", Button).label = self._translator.t("timeline.action_quote")
        self.query_one("#note-list-empty", Static).update(self._translator.t("timeline.empty"))
        self.query_one("#note-detail-pane", NoteDetailPanel).refresh_translations()

        # キャッシュ済みの描画状態をリセットしてステータス・ツールバーを強制再描画する
        self._last_status_text = None
        self._last_toolbar_state = None
        self._last_follow_btn_state = None
        self._render_chrome()

    def _on_vm_event(self, event: ViewModelEvent) -> None:
        """ViewModel からのイベント種別・スコープに応じて UI の該当部分のみを更新する。"""
        if isinstance(event, StateChangedEvent):
            if event.scope == "selection":
                # 選択中ノートのみ変化したため一覧 DOM は触らず選択位置と詳細だけ更新する
                self._sync_selection_only(scroll_to_selection=True)
            elif event.scope == "follow_latest":
                # 最新追従モードの切替をボタン表示と選択位置へ反映する
                self._render_follow_latest_button()
                self._sync_selection_only(scroll_to_selection=self._vm.follow_latest)
            elif event.scope in ("timeline_stream", "items"):
                # ストリーミング新着やリアクション等の項目更新はクールダウン付きでまとめる
                self._schedule_list_sync(stream_burst=True)
            elif event.scope in ("timeline", "session", "state"):
                # タイムライン切替やアカウント変更時はツールバー一式とノート一覧を再同期する
                self._render_chrome()
                self._schedule_list_sync()
            elif event.scope in ("loading", "stream", "window"):
                # 読み込み中フラグやストリーム接続状態・履歴バッジのみステータス行へ反映する
                self._render_status_bar()
        elif isinstance(event, ErrorFeedbackEvent):
            # エラーコードを翻訳してエラートーストを表示する
            error_message = self._translator.translate_error(event.code, event.params, event.detail)

            self.notify(error_message, severity="error")
        elif isinstance(event, InfoFeedbackEvent):
            # 情報メッセージを翻訳して情報トーストを表示する
            info_message = self._translator.t(event.code, **event.params)

            self.notify(info_message, severity="information")

    _AUTH_REQUIRED_ACTIONS: frozenset[str] = frozenset(
        {
            "new_note",
            "open_notifications",
            "renote_selected",
            "react_selected",
            "reply_selected",
            "quote_selected",
            "tl_htl",
            "tl_stl",
        }
    )

    def check_action(self, action: str, parameters: tuple[object, ...]) -> Optional[bool]:
        """ログインが必要なキーバインドアクションの実行可否を返す。"""
        return self._vm.is_logged_in or action not in self._AUTH_REQUIRED_ACTIONS

    def _render_status_bar(self) -> None:
        """タイムライン種別・接続先・アカウント・ストリーム状態からステータス行を更新する。"""
        account_label = (
            self._vm.current_account_label
            if self._vm.current_account_label
            else self._translator.t("common.guest")
        )
        loading_suffix = (
            " | " + self._translator.t("common.loading") if self._vm.is_loading else ""
        )
        stream_badge = self._translator.t(f"timeline.stream.{self._vm.stream_status.value}")
        history_badge = (
            self._translator.t("timeline.history_window_badge")
            if self._vm.has_newer_in_store
            else ""
        )
        extra_badges = [badge for badge in (history_badge, stream_badge) if badge]
        stream_suffix = " | " + " | ".join(extra_badges) if extra_badges else ""
        timeline_label = self._translator.t(f"timeline.type.{self._vm.current_timeline.value}")
        status_text = self._translator.t(
            "timeline.status_bar",
            tl=timeline_label,
            instance=self._vm.current_instance,
            account=account_label,
            count=len(self._vm.notes),
            stream=stream_suffix,
            loading=loading_suffix,
        )

        if status_text != self._last_status_text:
            self._last_status_text = status_text
            self.query_one("#tl-status", Static).update(status_text)

    def _render_follow_latest_button(self) -> None:
        """最新ノートへの自動追従トグルボタンの表示状態とラベルを更新する。"""
        follow_state = (self._vm.follow_latest, self._translator.lang)

        if follow_state == self._last_follow_btn_state:
            return

        self._last_follow_btn_state = follow_state
        follow_button = self.query_one("#btn-tl-follow-latest", Button)

        follow_button.variant = "success" if self._vm.follow_latest else "default"
        follow_button.label = self._translator.t(
            "list.follow_latest_on" if self._vm.follow_latest else "list.follow_latest_off"
        )

    def _render_chrome(self) -> None:
        """ステータスバー・ツールバー・操作ボタン・詳細パネルの周辺 UI をまとめて更新する。"""
        self._render_status_bar()
        self._render_follow_latest_button()

        is_logged_in = self._vm.is_logged_in
        toolbar_state = (is_logged_in, self._vm.current_timeline, self._translator.lang)

        if toolbar_state != self._last_toolbar_state:
            # ログイン状態・選択タイムライン・言語のいずれかが変化したためツールバーを更新する
            self._last_toolbar_state = toolbar_state

            for timeline in self._vm.available_timelines:
                timeline_button = self.query_one(f"#btn-tl-{timeline.value}", Button)
                can_select = self._vm.can_select_timeline(timeline)
                lock_prefix = "" if can_select else "🔒"
                timeline_label = self._translator.t(f"timeline.type.{timeline.value}")

                timeline_button.variant = (
                    "success" if timeline == self._vm.current_timeline else "default"
                )
                timeline_button.disabled = not can_select
                timeline_button.label = f"{lock_prefix}{timeline_label}"

            self.query_one("#btn-new-note", Button).disabled = not is_logged_in
            self.query_one("#btn-notifications", Button).disabled = not is_logged_in
            self.refresh_bindings()

        self._update_note_action_buttons()
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)

    def _update_note_action_buttons(self) -> None:
        """ログイン状態と対象ノートの有無に応じてノート操作ボタンの活性状態を切り替える。"""
        can_act = self._vm.is_logged_in and self._vm.target_note_id is not None

        if can_act == self._last_can_act:
            return

        self._last_can_act = can_act

        for action_button_id in (
            "#btn-act-rn",
            "#btn-act-react",
            "#btn-act-reply",
            "#btn-act-quote",
        ):
            self.query_one(action_button_id, Button).disabled = not can_act

    def _schedule_list_sync(self, *, force: bool = False, stream_burst: bool = False) -> None:
        """実行中の DOM 更新をキャンセルせずにノート一覧の再同期をコアレス予約する。"""
        self._list_sync_dirty = True
        self._list_sync_force = self._list_sync_force or force

        if not stream_burst:
            # ストリーミング連打以外の更新はクールダウンを待たず即時反映する
            self._list_sync_immediate = True

        if not self._list_sync_running:
            # 既に同期ワーカーが稼働していない場合のみ非排他ワーカーを起動する
            self._list_sync_running = True
            self.run_worker(self._drain_list_sync, exclusive=False, group="list_sync")

    async def _drain_list_sync(self) -> None:
        """予約されたノート一覧の再同期要求をクールダウン付きで順次消化する。"""
        try:
            while self._list_sync_dirty and self.is_attached:
                is_immediate = self._list_sync_immediate or self._list_sync_force

                if not is_immediate:
                    # ストリーミング高頻度着信時の再描画を抑えるため短いクールダウンを待つ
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

                await self._sync_note_list(force=force_refresh)

                if is_stream_update:
                    self._last_stream_sync_at = time.monotonic()
                else:
                    self._last_stream_sync_at = 0.0
        finally:
            self._list_sync_running = False

    async def _sync_note_list(self, *, force: bool = False) -> None:
        """タイムラインのノート一覧を差分計算して ListView と詳細パネルへ反映する。"""
        if not self.is_attached:
            return

        note_items = self._vm.notes
        signatures: tuple[tuple[str, Hashable], ...] = tuple(
            (
                note_item.note_id,
                (
                    note_item.reactions,
                    note_item.my_reaction,
                    note_item.renote_count,
                    note_item.replies_count,
                    (
                        note_item.renote.note_id,
                        note_item.renote.reactions,
                        note_item.renote.my_reaction,
                        note_item.renote.renote_count,
                        note_item.renote.replies_count,
                    )
                    if note_item.renote is not None
                    else None,
                ),
            )
            for note_item in note_items
        )
        empty_label = self.query_one("#note-list-empty", Static)
        list_view = self.query_one("#note-list", ListView)

        if not list_view.is_attached:
            return

        empty_label.display = len(note_items) == 0
        list_view.display = len(note_items) > 0

        self._syncing_list = True

        try:
            self._rendered_note_signature = await sync_list_view_incremental(
                list_view,
                note_items,
                signatures,
                self._rendered_note_signature,
                make_widget=lambda note_item: NoteListItem(note_item, self._translator),
                selected_index=self._vm.selected_index,
                force_refresh_text=force,
                follow_latest=self._vm.follow_latest,
            )
        finally:
            self._syncing_list = False

        if not self.is_attached or not list_view.is_attached:
            return

        self._render_status_bar()
        self._render_follow_latest_button()
        self._update_note_action_buttons()
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)

        if note_items and not self._initial_focus_done:
            # 初回ノート表示時のみタイムラインリストへキーボードフォーカスを移す
            self._initial_focus_done = True
            list_view.focus()

    def _sync_selection_only(self, *, scroll_to_selection: bool = False) -> None:
        """リスト項目を再構築せず選択ハイライトと右ペイン詳細のみを同期する。"""
        list_view = self.query_one("#note-list", ListView)

        self._syncing_list = True

        try:
            apply_list_selection(
                list_view,
                self._vm.selected_index,
                scroll_to_selection=scroll_to_selection,
            )
        finally:
            self._syncing_list = False

        self._update_note_action_buttons()
        self.query_one("#note-detail-pane", NoteDetailPanel).show_note(self._vm.selected_note)
        self._last_highlighted_index = self._vm.selected_index

    def _maybe_auto_load_more(self, *, from_scroll: bool = False) -> None:
        """下端付近への到達判定を満たす場合に過去のノートを追加読み込みする。"""
        should_load = (
            self._vm.can_auto_load_more_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_more()
        )

        if should_load:
            self.run_worker(self._vm.load_more, exclusive=True, group="tl_fetch")

    def _maybe_auto_load_newer(self, *, from_scroll: bool = False) -> None:
        """上端付近への到達判定を満たす場合に新しいノートウィンドウへ戻す。"""
        should_load = (
            self._vm.can_auto_load_newer_from_scroll()
            if from_scroll
            else self._vm.should_auto_load_newer()
        )

        if should_load:
            self._vm.load_newer()

    def _on_list_scrolled_near_bottom(self) -> None:
        """ノートリストが下端付近までスクロールされた際に過去ノートの自動読み込みを試みる。"""
        if not self._syncing_list:
            self._maybe_auto_load_more(from_scroll=True)

    def _on_list_scrolled_near_top(self) -> None:
        """ノートリストが上端付近までスクロールされた際に新着ノート側の自動読み込みを試みる。"""
        if not self._syncing_list:
            self._maybe_auto_load_newer(from_scroll=True)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        """ノートリストのハイライト移動を ViewModel へ伝え、移動方向に応じた自動読み込みを行う。"""
        if self._syncing_list or event.item is None:
            return

        if isinstance(event.item, NoteListItem):
            previous_index = self._last_highlighted_index

            self._vm.select_note(event.item.note_id)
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
        """ノートリスト項目が確定選択された際に選択状態を同期する。"""
        if isinstance(event.item, NoteListItem):
            self._vm.select_note(event.item.note_id)
            self._last_highlighted_index = self._vm.selected_index
            self._maybe_auto_load_more()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """ツールバー・追従トグル・ノート操作の各ボタン押下イベントを処理する。"""
        button_id = event.button.id or ""

        if button_id == "btn-refresh":
            self.action_refresh_tl()
        elif button_id == "btn-new-note":
            self.action_new_note()
        elif button_id == "btn-notifications":
            self.action_open_notifications()
        elif button_id == "btn-config":
            self.action_open_config()
        elif button_id == "btn-tl-follow-latest":
            self.action_toggle_follow_latest()
        elif button_id == "btn-act-rn":
            self.action_renote_selected()
        elif button_id == "btn-act-react":
            self.action_react_selected()
        elif button_id == "btn-act-reply":
            self.action_reply_selected()
        elif button_id == "btn-act-quote":
            self.action_quote_selected()
        elif button_id.startswith("btn-tl-"):
            # ボタン ID の接尾辞からタイムライン種別を復元して切替ワーカーを起動する
            raw_timeline = button_id.removeprefix("btn-tl-")

            try:
                timeline = TimelineType(raw_timeline)
            except ValueError:
                return

            self.run_worker(
                partial(self._vm.switch_timeline, timeline),
                exclusive=True,
                group="tl_fetch",
            )

    def action_refresh_tl(self) -> None:
        """現在のタイムラインをサーバーから再取得する。"""
        self.run_worker(self._vm.refresh, exclusive=True, group="tl_fetch")

    def action_load_more(self) -> None:
        """現在のタイムラインの過去ノートを追加取得する。"""
        self.run_worker(self._vm.load_more, exclusive=True, group="tl_fetch")

    def action_new_note(self) -> None:
        """ログイン確認後に新規ノート作成画面を開く。"""
        if not self._vm.ensure_logged_in():
            return

        self._on_open_create_note(None, None)

    def action_open_notifications(self) -> None:
        """ログイン確認後に通知センター画面を開く。"""
        if not self._vm.ensure_logged_in():
            return

        self._on_open_notifications()

    def action_open_config(self) -> None:
        """設定画面を開く。"""
        self._on_open_config()

    def action_renote_selected(self) -> None:
        """ログイン確認後に選択中ノートを非同期でリノートする。"""
        if not self._vm.ensure_logged_in():
            return

        self.run_worker(self._vm.renote_selected, exclusive=True, group="tl_act")

    def action_react_selected(self) -> None:
        """ログイン確認後に選択中ノートに対するリアクション選択画面を開く。"""
        if not self._vm.ensure_logged_in():
            return

        target_note_id = self._vm.target_note_id

        if target_note_id is not None:
            self._on_open_reaction_select(target_note_id)

    def action_reply_selected(self) -> None:
        """ログイン確認後に選択中ノートへの返信作成画面を開く。"""
        if not self._vm.ensure_logged_in():
            return

        target_note_id = self._vm.target_note_id

        if target_note_id is not None:
            self._on_open_create_note(target_note_id, None)

    def action_quote_selected(self) -> None:
        """ログイン確認後に選択中ノートの引用投稿作成画面を開く。"""
        if not self._vm.ensure_logged_in():
            return

        target_note_id = self._vm.target_note_id

        if target_note_id is not None:
            self._on_open_create_note(None, target_note_id)

    def action_tl_htl(self) -> None:
        """ホームタイムライン（HTL）へ切り替える。"""
        self.run_worker(
            partial(self._vm.switch_timeline, TimelineType.HOME),
            exclusive=True,
            group="tl_fetch",
        )

    def action_tl_ltl(self) -> None:
        """ローカルタイムライン（LTL）へ切り替える。"""
        self.run_worker(
            partial(self._vm.switch_timeline, TimelineType.LOCAL),
            exclusive=True,
            group="tl_fetch",
        )

    def action_tl_stl(self) -> None:
        """ソーシャルタイムライン（STL）へ切り替える。"""
        self.run_worker(
            partial(self._vm.switch_timeline, TimelineType.HYBRID),
            exclusive=True,
            group="tl_fetch",
        )

    def action_tl_gtl(self) -> None:
        """グローバルタイムライン（GTL）へ切り替える。"""
        self.run_worker(
            partial(self._vm.switch_timeline, TimelineType.GLOBAL),
            exclusive=True,
            group="tl_fetch",
        )

    def action_cursor_down(self) -> None:
        """選択中のノートを 1 件下へ移動し、必要に応じて過去ノートを読み込む。"""
        self._vm.select_next()
        self._maybe_auto_load_more()

    def action_cursor_up(self) -> None:
        """選択中のノートを 1 件上へ移動し、必要に応じて新しいノートを読み込む。"""
        self._vm.select_prev()
        self._maybe_auto_load_newer()

    def _apply_split_ratio(self, ratio: float) -> None:
        """左右ペインの分割比率を安全な範囲に丸めて左ペイン幅へ適用する。"""
        clamped_ratio = clamp_split_ratio(ratio)
        self._split_ratio = clamped_ratio
        left_pane = self.query_one("#note-list-pane", Vertical)

        left_pane.styles.width = f"{round(clamped_ratio * 100)}%"

    def _persist_split_ratio(self) -> None:
        """確定した左右ペイン分割比率をコールバック経由で設定へ保存する。"""
        if self._on_split_ratio_changed is not None:
            self._on_split_ratio_changed(self._split_ratio)

    def action_shrink_split(self) -> None:
        """左ペイン幅を 1 ステップ狭めて設定へ保存する。"""
        self._apply_split_ratio(self._split_ratio - SPLIT_STEP)
        self._persist_split_ratio()

    def action_expand_split(self) -> None:
        """左ペイン幅を 1 ステップ広げて設定へ保存する。"""
        self._apply_split_ratio(self._split_ratio + SPLIT_STEP)
        self._persist_split_ratio()

    def action_toggle_follow_latest(self) -> None:
        """最新ノートへの自動追従モードを切り替える。"""
        self._vm.toggle_follow_latest()

    def action_quit_app(self) -> None:
        """アプリ終了確認モーダルを表示する。"""
        confirm_modal = ConfirmModal(
            title=self._translator.t("quit.confirm_title"),
            message=self._translator.t("quit.confirm_message"),
            options=[
                ("confirm", self._translator.t("quit.confirm_yes"), "error"),
                ("cancel", self._translator.t("common.cancel"), "default"),
            ],
            cancel_value="cancel",
        )

        self.app.push_screen(confirm_modal, callback=self._on_quit_confirm)

    def _on_quit_confirm(self, choice: Optional[str]) -> None:
        """終了確認モーダルで確定が選ばれた場合にアプリを終了する。"""
        if choice == "confirm":
            self.app.exit()
