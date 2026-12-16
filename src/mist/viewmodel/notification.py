"""通知一覧の表示・種別フィルタ・有界 DB ウィンドウ・ノート操作を担う UI 非依存の NotificationViewModel。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.domain import Notification, NotificationType
from mist.model.errors import ErrorCode, MistError
from mist.model.store import (
    NotesDeletedEvent,
    NotesUpsertedEvent,
    NotificationsUpdatedEvent,
    StoreEvent,
)
from mist.viewmodel.base import BaseViewModel
from mist.viewmodel.timeline import NoteViewItem

# ユーザーがフィルタ切り替え対象として操作できる通知種別の一覧
FILTERABLE_NOTIFICATION_TYPES: tuple[NotificationType, ...] = (
    NotificationType.FOLLOW,
    NotificationType.MENTION,
    NotificationType.REPLY,
    NotificationType.QUOTE,
    NotificationType.RENOTE,
    NotificationType.REACTION,
)


@dataclass(frozen=True, slots=True)
class NotificationViewItem:
    """Misskey 通知を View 向けに投影した不変データモデル。"""

    id: str
    created_at: str
    type: NotificationType
    raw_type: str
    actor_display_name: str
    actor_acct: str
    reaction: Optional[str]
    note: Optional[NoteViewItem]

    @classmethod
    def from_notification(cls, notif: Notification) -> NotificationViewItem:
        """ドメインモデルの `Notification` から `NotificationViewItem` を生成する。"""
        if notif.user is not None:
            actor_name = notif.user.display_name
            actor_acct = notif.user.acct(notif.instance)
        else:
            actor_name = "unknown"
            actor_acct = ""

        cleaned_reaction = notif.reaction.replace("@.", "") if notif.reaction else None
        projected_note = NoteViewItem.from_note(notif.note) if notif.note is not None else None

        return cls(
            id=notif.id,
            created_at=notif.created_at,
            type=notif.type,
            raw_type=notif.raw_type,
            actor_display_name=actor_name,
            actor_acct=actor_acct,
            reaction=cleaned_reaction,
            note=projected_note,
        )


DEFAULT_NOTIFICATION_AUTO_LOAD_THRESHOLD = 5
DEFAULT_MAX_VISIBLE_NOTIFICATIONS = 100
DEFAULT_NOTIFICATION_SLIDE_STEP = 50


class NotificationViewModel(BaseViewModel):
    """通知一覧、種別フィルタ、有界 DB スライディングウィンドウ、および通知紐づきノート操作を管理する ViewModel。"""

    def __init__(
        self,
        model: AppModel,
        *,
        auto_load_threshold: int = DEFAULT_NOTIFICATION_AUTO_LOAD_THRESHOLD,
        max_visible_notifications: int = DEFAULT_MAX_VISIBLE_NOTIFICATIONS,
    ) -> None:
        """`AppModel` と自動読み込み閾値・最大表示件数を受け取り、通知一覧と各種購読を初期化する。"""
        super().__init__()
        self._model = model
        self._auto_load_threshold = max(0, auto_load_threshold)
        self._max_visible_notifications = max(1, max_visible_notifications)
        self._enabled_types: set[NotificationType] = set(NotificationType)
        self._items: list[NotificationViewItem] = []
        self._selected_id: Optional[str] = None
        self._follow_latest: bool = False
        self._is_loading: bool = False
        self._has_more_api: bool = True
        self._window_offset: int = 0
        self._failed_auto_load_until_id: Optional[str] = None

        self._track_subscription(
            model.notification_store.events.subscribe(self._on_store_event)
        )
        self._track_subscription(
            model.note_store.events.subscribe(self._on_store_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )

        self._rebuild_items()

    @property
    def is_logged_in(self) -> bool:
        """アカウントにログイン中であれば `True` を返す。"""
        return self._model.is_logged_in

    @property
    def is_loading(self) -> bool:
        """通知の API 取得処理を実行中であれば `True` を返す。"""
        return self._is_loading

    @property
    def max_visible_notifications(self) -> int:
        """1 回の DB ウィンドウで保持・表示する通知の最大件数を返す。"""
        return self._max_visible_notifications

    @property
    def window_offset(self) -> int:
        """現在の表示ウィンドウの DB 先頭からのオフセット件数を返す。"""
        return self._window_offset

    @property
    def has_newer_in_store(self) -> bool:
        """現在の表示ウィンドウより新しい通知がストア内に存在すれば `True` を返す。"""
        return self._window_offset > 0

    @property
    def total_filtered_count(self) -> int:
        """現在のフィルタ条件に一致するストア内の通知総数を返す。"""
        return self._model.notification_store.get_notification_count(
            self._model.current_instance,
            types=self._enabled_types,
        )

    @property
    def has_older_in_store(self) -> bool:
        """現在の表示ウィンドウより古い通知がストア内に残っていれば `True` を返す。"""
        return self._window_offset + len(self._items) < self.total_filtered_count

    @property
    def has_more(self) -> bool:
        """ストア内またはサーバー側にさらに古い通知が残っている可能性があれば `True` を返す。"""
        return self._has_more_api or self.has_older_in_store

    @property
    def auto_load_threshold(self) -> int:
        """自動読み込みを発動する端からの残り件数閾値を返す。"""
        return self._auto_load_threshold

    @property
    def enabled_types(self) -> frozenset[NotificationType]:
        """現在表示対象として有効化されている通知種別の集合を返す。"""
        return frozenset(self._enabled_types)

    @property
    def notifications(self) -> list[NotificationViewItem]:
        """現在の表示ウィンドウに含まれる通知一覧のコピーを返す。"""
        return list(self._items)

    @property
    def selected_notification_id(self) -> Optional[str]:
        """現在選択中の通知 ID を返す。未選択時は `None`。"""
        return self._selected_id

    @property
    def follow_latest(self) -> bool:
        """最新通知への自動追従モードが有効であれば `True` を返す。"""
        return self._follow_latest

    def set_follow_latest(self, enabled: bool) -> None:
        """最新通知への自動追従モードを設定する。過去ウィンドウ閲覧中に有効化した場合は最新へ復帰する。"""
        if enabled and self._window_offset > 0:
            # 過去ウィンドウ閲覧中に追従モードを有効化したため、先頭ウィンドウへ戻して最新通知へ同期する
            self._window_offset = 0
            was_enabled = self._follow_latest
            self._follow_latest = True

            self._rebuild_items()

            if not was_enabled:
                self._notify_state_changed("follow_latest")

            self._notify_state_changed("notifications")
            return

        selection_changed = False

        if enabled and self._items and self._selected_id != self._items[0].id:
            # 追従モード有効化時に先頭以外の通知が選択されていたため、先頭（最新）通知へ選択を合わせる
            self._selected_id = self._items[0].id
            selection_changed = True

        if self._follow_latest == enabled:
            # 追従フラグ自体に変化がない場合は、選択位置が変わったときだけ View へ通知して終了する
            if selection_changed:
                self._notify_state_changed("selection")
            return

        self._follow_latest = enabled
        self._notify_state_changed("follow_latest")

        if selection_changed:
            self._notify_state_changed("selection")

    def toggle_follow_latest(self) -> bool:
        """最新通知への自動追従モードを反転し、切り替え後の状態を返す。"""
        self.set_follow_latest(not self._follow_latest)
        return self._follow_latest

    @property
    def selected_notification(self) -> Optional[NotificationViewItem]:
        """現在選択中の通知アイテムを返す。未選択または表示ウィンドウ外の場合は `None`。"""
        if self._selected_id is None:
            return None

        for notification in self._items:
            if notification.id == self._selected_id:
                return notification

        return None

    @property
    def selected_index(self) -> Optional[int]:
        """現在選択中の通知の表示一覧内インデックスを返す。見つからない場合は `None`。"""
        if self._selected_id is None:
            return None

        for idx, notification in enumerate(self._items):
            if notification.id == self._selected_id:
                return idx

        return None

    @property
    def target_note_id(self) -> Optional[str]:
        """選択中通知に紐づく操作対象ノート ID を返す。ノートを持たない通知の場合は `None`。"""
        selected_notification = self.selected_notification

        if selected_notification is None or selected_notification.note is None:
            return None

        return selected_notification.note.note_id

    def _oldest_raw_id(self) -> Optional[str]:
        """現在インスタンスのストアに保持されている最古の通知 ID（フィルタ適用前）を返す。"""
        return self._model.notification_store.get_oldest_notification_id(
            self._model.current_instance
        )

    def should_auto_load_more(self) -> bool:
        """選択位置が末尾付近に達し、古い通知を自動読み込みすべきであれば `True` を返す。"""
        if not self.can_auto_load_more_from_scroll():
            return False

        selected_idx = self.selected_index

        if selected_idx is None:
            return False

        remaining_count = len(self._items) - 1 - selected_idx
        return remaining_count <= self._auto_load_threshold

    def can_auto_load_more_from_scroll(self) -> bool:
        """下方向スクロール時に安全に `load_more` を起動できる状態であれば `True` を返す。"""
        if self._is_loading or not self._model.is_logged_in:
            return False

        if self.has_older_in_store:
            return True

        if not self._has_more_api:
            return False

        oldest_notification_id = self._oldest_raw_id()
        return (
            oldest_notification_id is not None
            and oldest_notification_id != self._failed_auto_load_until_id
        )

    def should_auto_load_newer(self) -> bool:
        """過去通知を閲覧中かつ選択位置が先頭付近に近づいた場合に `True` を返す。"""
        if not self.can_auto_load_newer_from_scroll():
            return False

        selected_idx = self.selected_index
        return selected_idx is not None and selected_idx <= self._auto_load_threshold

    def can_auto_load_newer_from_scroll(self) -> bool:
        """上方向スクロールで新しいキャッシュ通知側へウィンドウを戻せる状態であれば `True` を返す。"""
        return (not self._is_loading) and self._window_offset > 0 and bool(self._items)

    def load_newer(self, *, step: int = DEFAULT_NOTIFICATION_SLIDE_STEP) -> bool:
        """API 通信を行わずに、通知表示ウィンドウを新しいキャッシュ通知側へスライドする。"""
        if self._is_loading or self._window_offset <= 0:
            return False

        max_slide = max(1, self._max_visible_notifications - 1)
        actual_step = min(max(1, step), max_slide, self._window_offset)

        self._window_offset = max(0, self._window_offset - actual_step)
        self._rebuild_items()
        self._notify_state_changed("notifications")
        return True

    async def refresh(self, *, limit: int = 50) -> bool:
        """先頭ウィンドウへ戻したうえで最新の通知一覧を API から再取得する。"""
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        self._window_offset = 0
        self._has_more_api = True
        self._failed_auto_load_until_id = None
        self._is_loading = True
        self._notify_state_changed("loading")

        try:
            await self._model.fetch_notifications(limit=limit)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def load_more(self, *, limit: int = 50) -> bool:
        """古い通知を追加読み込みする。ストア内に未表示分があれば先にスライドし、尽きたら API から取得する。"""
        if self._is_loading:
            return False

        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        filtered_total = self.total_filtered_count
        remaining_in_store = filtered_total - (self._window_offset + len(self._items))

        if remaining_in_store > 0:
            # DB ストア内に現在ウィンドウより古い通知が残っているため、API を呼ばずウィンドウをスライドする
            max_slide = max(1, self._max_visible_notifications - 1)
            step = min(max(1, limit), max_slide, remaining_in_store)

            self._window_offset += step
            self._rebuild_items()
            self._notify_state_changed("notifications")
            return True

        raw_before_count = self._model.notification_store.get_notification_count(
            self._model.current_instance
        )
        oldest_notification_id = self._oldest_raw_id()

        if raw_before_count == 0 or oldest_notification_id is None:
            # ストアが空でページング基準となる最古通知 ID がないため、通常の先頭リフレッシュへフォールバックする
            return await self.refresh(limit=limit)

        self._is_loading = True
        self._notify_state_changed("loading")

        try:
            await self._model.fetch_notifications(
                limit=limit,
                until_id=oldest_notification_id,
            )

            self._failed_auto_load_until_id = None
            raw_after_count = self._model.notification_store.get_notification_count(
                self._model.current_instance
            )

            if raw_after_count <= raw_before_count:
                # 取得前後でストア総数が増えていないため、サーバー側にこれ以上古い通知はないと判断する
                self._has_more_api = False

            return True
        except MistError as exc:
            self._failed_auto_load_until_id = oldest_notification_id
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    def toggle_filter(self, notif_type: NotificationType) -> None:
        """指定した通知種別の表示フィルタをオン・オフ切り替えし、先頭ウィンドウから一覧を再構築する。"""
        if notif_type in self._enabled_types:
            self._enabled_types.remove(notif_type)
        else:
            self._enabled_types.add(notif_type)

        self._window_offset = 0
        self._rebuild_items()
        self._notify_state_changed("filter")

    def enable_all_filters(self) -> None:
        """すべての通知種別フィルタを有効化し、先頭ウィンドウから一覧を再構築する。"""
        self._enabled_types = set(NotificationType)
        self._window_offset = 0

        self._rebuild_items()
        self._notify_state_changed("filter")

    def select_notification(self, notif_id: Optional[str]) -> None:
        """指定通知を選択状態にする。ユーザーが明示的に通知を選択した場合は自動追従を解除する。"""
        if notif_id is not None and not any(
            notification.id == notif_id for notification in self._items
        ):
            # 現在の表示ウィンドウに含まれない通知 ID は選択不可のため無視する
            return

        disabled_follow = False

        if notif_id is not None and self._follow_latest:
            # ユーザーが特定の通知を選択したため、最新通知への自動追従モードを解除する
            self._follow_latest = False
            disabled_follow = True

        selection_changed = self._selected_id != notif_id

        if not selection_changed and not disabled_follow:
            return

        self._selected_id = notif_id

        if disabled_follow:
            self._notify_state_changed("follow_latest")

        if selection_changed:
            self._notify_state_changed("selection")

    def select_next(self) -> None:
        """現在選択中の次の通知を選択する。未選択の場合は先頭通知を選択する。"""
        if not self._items:
            return

        selected_idx = self.selected_index

        if selected_idx is None:
            self.select_notification(self._items[0].id)
        elif selected_idx + 1 < len(self._items):
            self.select_notification(self._items[selected_idx + 1].id)

    def select_prev(self) -> None:
        """現在選択中の前の通知を選択する。未選択の場合は先頭通知を選択する。"""
        if not self._items:
            return

        selected_idx = self.selected_index

        if selected_idx is None:
            self.select_notification(self._items[0].id)
        elif selected_idx > 0:
            self.select_notification(self._items[selected_idx - 1].id)

    async def renote_selected(self) -> bool:
        """選択中通知に紐づくノートをリノートし、成功すれば `True` を返す。"""
        target_note_id = self.target_note_id

        if target_note_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False

        try:
            await self._model.renote(target_note_id)
            self._notify_info("timeline.renote_success")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    async def react_selected(self, reaction: str) -> bool:
        """選択中通知に紐づくノートへリアクションを送信し、成功すれば `True` を返す。"""
        target_note_id = self.target_note_id

        if target_note_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False

        try:
            await self._model.react_to_note(target_note_id, reaction)
            self._notify_info("timeline.reaction_success", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def _rebuild_items(self) -> None:
        """現在のフィルタ条件とウィンドウオフセットに従い、ストアから表示用通知一覧を再構築する。"""
        if self._window_offset > 0:
            # ストア件数の減少によってオフセットが有効範囲を超えないよう上限へ丸める
            total_count = self.total_filtered_count
            max_offset = max(0, total_count - self._max_visible_notifications)

            if self._window_offset > max_offset:
                self._window_offset = max_offset

        filtered_notifications = self._model.notification_store.get_notifications(
            self._model.current_instance,
            limit=self._max_visible_notifications,
            offset=self._window_offset,
            types=self._enabled_types,
        )

        self._items = [
            NotificationViewItem.from_notification(notification)
            for notification in filtered_notifications
        ]

        if not self._items:
            self._selected_id = None
        elif (
            self._follow_latest
            or self._selected_id is None
            or not any(notification.id == self._selected_id for notification in self._items)
        ):
            # 自動追従中・未選択・または従来の選択通知がウィンドウ外になった場合は先頭通知を選択する
            self._selected_id = self._items[0].id

    def _on_store_event(self, event: StoreEvent) -> None:
        """通知ストアおよびノートストアの変更イベントを受け取り、表示ウィンドウを差分更新する。"""
        if isinstance(event, NotificationsUpdatedEvent):
            # 通知ストアの更新イベントを処理する（別インスタンスのイベントは無視）
            if event.instance != self._model.current_instance:
                return

            if event.operation == "prepend" and self._items:
                # 新着通知が先頭へ追加された場合、過去閲覧位置や選択中通知の表示維持を優先する
                if self._window_offset > 0:
                    # 過去ウィンドウ閲覧中のため、先頭の新着を読み込まず現在先頭通知の新しい位置へオフセットを補正する
                    new_offset = self._model.notification_store.get_notification_index(
                        event.instance,
                        self._items[0].id,
                        types=self._enabled_types,
                    )

                    if new_offset is not None:
                        self._window_offset = new_offset
                        return

                    # 基準にしていた先頭通知がストアから消えた場合は先頭ウィンドウへ戻して再構築する
                    self._window_offset = 0
                    self._rebuild_items()
                    self._notify_state_changed("notifications_stream")
                    return

                if not self._follow_latest and self._selected_id is not None:
                    # 自動追従オフ時は、選択中通知が最大表示件数ウィンドウの下端から押し出されないよう保護する
                    selected_store_idx = self._model.notification_store.get_notification_index(
                        event.instance,
                        self._selected_id,
                        types=self._enabled_types,
                    )

                    if (
                        selected_store_idx is not None
                        and selected_store_idx >= self._max_visible_notifications
                    ):
                        # 選択通知が最大表示件数より後ろへ押し出されたため、現在の表示先頭位置にウィンドウを固定する
                        new_offset = self._model.notification_store.get_notification_index(
                            event.instance,
                            self._items[0].id,
                            types=self._enabled_types,
                        )

                        if new_offset is not None and new_offset > 0:
                            # 現在の表示先頭通知の位置へオフセットをずらして画面のスクロール位置を固定する
                            self._window_offset = new_offset
                            return

            if event.operation == "append":
                # 古い通知が末尾へ追加された場合は、追加分が見える位置までウィンドウオフセットを進める
                if not event.added_ids:
                    return

                total_count = self.total_filtered_count
                needed_offset = max(0, total_count - self._max_visible_notifications)
                max_advance = self._window_offset + max(1, self._max_visible_notifications - 1)

                self._window_offset = min(needed_offset, max_advance)
                self._rebuild_items()
                self._notify_state_changed("notifications")
                return

            if event.operation in ("replace", "clear"):
                # 通知キャッシュ全体が置換またはクリアされたため、ウィンドウオフセットを先頭へ戻す
                self._window_offset = 0

            self._rebuild_items()
            scope = "notifications" if self._is_loading else "notifications_stream"
            self._notify_state_changed(scope)

        elif isinstance(event, NotesUpsertedEvent):
            # 表示中通知に紐づくノート（リノート元・返信先含む）が更新された場合に差分だけ差し替える
            if event.instance != self._model.current_instance or not self._items:
                return

            changed_note_ids = set(event.note_ids)
            any_changed = False

            for idx, notification in enumerate(self._items):
                if notification.note is None:
                    continue

                matches_updated_note = (
                    notification.note.note_id in changed_note_ids
                    or (
                        notification.note.renote is not None
                        and notification.note.renote.note_id in changed_note_ids
                    )
                    or (
                        notification.note.reply is not None
                        and notification.note.reply.note_id in changed_note_ids
                    )
                )

                if not matches_updated_note:
                    continue

                fresh_note = self._model.note_store.get_note(
                    event.instance,
                    notification.note.note_id,
                )

                if fresh_note is not None:
                    projected_note = NoteViewItem.from_note(fresh_note)

                    if projected_note != notification.note:
                        self._items[idx] = replace(notification, note=projected_note)
                        any_changed = True

            if any_changed:
                self._notify_state_changed("items")

        elif (
            isinstance(event, NotesDeletedEvent)
            and event.instance == self._model.current_instance
            and self._items
        ):
            # 削除されたノートが現在表示中の通知に紐づいている場合のみ通知一覧を再構築する
            tracked_note_ids = {
                notification.note.note_id
                for notification in self._items
                if notification.note is not None
            }

            if any(note_id in tracked_note_ids for note_id in event.note_ids):
                self._rebuild_items()
                self._notify_state_changed("notifications_stream")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        """セッション変更時に選択状態・ウィンドウ位置・ページング状態を初期化して一覧を再構築する。"""
        self._selected_id = None
        self._window_offset = 0
        self._has_more_api = True
        self._failed_auto_load_until_id = None

        self._rebuild_items()
        self._notify_state_changed("session")
