"""brominecore (`brcore.Bromine`) を用いた Misskey WebSocket ストリーミングサービス。

アプリケーションの単一 asyncio イベントループ上で動作し、受信したノート・通知・
noteUpdated キャプチャイベントを直接中央ストアへ反映する。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Optional, Protocol

from brcore import Bromine
from brcore.enum import MisskeyChannelNames

from mist.model.domain import Note, Notification, TimelineType
from mist.model.events import EventDispatcher
from mist.model.store import NoteStore, NotificationStore

logger = logging.getLogger(__name__)

_TIMELINE_CHANNELS: dict[TimelineType, str] = {
    TimelineType.HOME: MisskeyChannelNames.HOME_TIMELINE,
    TimelineType.LOCAL: MisskeyChannelNames.LOCAL_TIMELINE,
    TimelineType.HYBRID: MisskeyChannelNames.HYBRID_TIMELINE,
    TimelineType.GLOBAL: MisskeyChannelNames.GLOBAL_TIMELINE,
}

_OPTIMISTIC_DEDUP_TTL_SECONDS = 5.0
DEFAULT_MAX_CAPTURED_NOTES = 50


class StreamStatus(StrEnum):
    """ViewModel に公開するストリーミング接続のライフサイクル状態。"""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class StreamStatusEvent:
    """ストリーミング接続状態が変化したときに発火するイベント。"""

    status: StreamStatus
    instance: str
    detail: Optional[str] = None


class BromineLike(Protocol):
    """`brcore.Bromine` が満たす最小プロトコル（テスト用フェイク差し替えを可能にする）。"""

    @property
    def is_running(self) -> bool:
        """WebSocket ループが稼働中かどうかを返す。"""

    async def main(self) -> Any:
        """WebSocket 接続と受信ループを実行する。"""

    def add_comeback(
        self,
        func: Callable[[], Any],
        block: bool = False,
        id: Optional[str] = None,
    ) -> str:
        """接続確立・再接続時に呼び出されるコールバックを登録する。"""

    def ws_connect(
        self,
        channel: str,
        func: Callable[[dict[str, Any]], Any],
        id: Optional[str] = None,
        **params: Any,
    ) -> str:
        """指定チャンネルへ接続し、受信イベントのハンドラを登録する。"""

    def ws_disconnect(self, id: str) -> None:
        """指定チャンネル ID の購読を解除する。"""

    def ws_subnote(
        self,
        noteid: str,
        func: Callable[[dict[str, Any]], Any],
    ) -> None:
        """指定ノート ID の noteUpdated キャプチャ購読を開始する。"""

    def ws_unsubnote(self, noteid: str) -> None:
        """指定ノート ID の noteUpdated キャプチャ購読を解除する。"""


BromineFactory = Callable[[str, Optional[str]], BromineLike]


def _default_bromine_factory(instance: str, token: Optional[str]) -> BromineLike:
    """本番用の `brcore.Bromine` インスタンスを生成する既定ファクトリ。"""
    return Bromine(instance, token)


class StreamingService:
    """単一の Misskey ストリーミングセッションを管理し、受信イベントをストアへ反映するサービス。"""

    def __init__(
        self,
        *,
        note_store: NoteStore,
        notification_store: NotificationStore,
        bromine_factory: BromineFactory = _default_bromine_factory,
        max_captured_notes: int = DEFAULT_MAX_CAPTURED_NOTES,
    ) -> None:
        """ストリーミングサービスを初期化する。

        Args:
            note_store: 受信ノート・リアクション・削除を反映する NoteStore。
            notification_store: 受信通知を反映する NotificationStore。
            bromine_factory: Bromine 互換クライアントの生成ファクトリ。
            max_captured_notes: 同時に subNote キャプチャするノート件数の上限。
        """
        self._note_store = note_store
        self._notification_store = notification_store
        self._bromine_factory = bromine_factory
        self._max_captured_notes = max(1, max_captured_notes)

        self.events = EventDispatcher[StreamStatusEvent]()

        self._brm: Optional[BromineLike] = None
        self._runner_task: Optional[asyncio.Task[None]] = None
        self._instance: Optional[str] = None
        self._token: Optional[str] = None
        self._current_user_id: Optional[str] = None
        self._status: StreamStatus = StreamStatus.DISCONNECTED

        self._timeline_channel_id: Optional[str] = None
        self._active_timeline: Optional[TimelineType] = None
        self._main_channel_id: Optional[str] = None
        self._captured_note_ids: set[str] = set()
        self._optimistic_reactions: dict[tuple[str, str], float] = {}

    @property
    def status(self) -> StreamStatus:
        """現在のストリーミング接続状態を返す。"""
        return self._status

    @property
    def instance(self) -> Optional[str]:
        """現在の接続対象インスタンスホスト名を返す。"""
        return self._instance

    @property
    def active_timeline(self) -> Optional[TimelineType]:
        """現在購読中のタイムライン種別を返す。"""
        return self._active_timeline

    @property
    def captured_note_ids(self) -> frozenset[str]:
        """現在 noteUpdated キャプチャ中のノート ID 集合を返す。"""
        return frozenset(self._captured_note_ids)

    @property
    def is_active(self) -> bool:
        """バックグラウンドのストリーミング実行タスクが稼働中かどうかを返す。"""
        return self._runner_task is not None and not self._runner_task.done()

    def set_current_user_id(self, user_id: Optional[str]) -> None:
        """自アカウントのユーザー ID を更新する（自身のリアクション判定に使用）。"""
        self._current_user_id = user_id

    def mark_optimistic_reaction(self, note_id: str, reaction: str) -> None:
        """楽観的リアクションを記録し、直後の WebSocket エコーによる二重加算を防ぐ。"""
        self._prune_optimistic_reactions()

        self._optimistic_reactions[(note_id, reaction)] = (
            time.monotonic() + _OPTIMISTIC_DEDUP_TTL_SECONDS
        )

    def unmark_optimistic_reaction(self, note_id: str, reaction: str) -> None:
        """REST 失敗時などに、記録済みの楽観的リアクション登録を取り消す。"""
        self._optimistic_reactions.pop((note_id, reaction), None)

    async def start(
        self,
        instance: str,
        token: Optional[str] = None,
        *,
        timeline: Optional[TimelineType] = None,
        current_user_id: Optional[str] = None,
    ) -> None:
        """指定した `(instance, token)` のストリーミング接続を現在の asyncio ループ上で開始する。"""
        await self.stop()

        self._instance = instance
        self._token = token
        self._current_user_id = current_user_id
        self._optimistic_reactions.clear()

        bromine = self._bromine_factory(instance, token)
        self._brm = bromine

        async def _on_connected() -> None:
            """WebSocket 接続確立時に現在有効なセッションであれば CONNECTED へ遷移する。"""
            if self._brm is bromine:
                self._set_status(StreamStatus.CONNECTED, instance)

        bromine.add_comeback(_on_connected, block=False)

        if token:
            # 認証済みセッションでは通知受信のため main チャンネルを購読する
            self._main_channel_id = bromine.ws_connect(
                MisskeyChannelNames.MAIN,
                self._handle_main_channel_event,
            )

        if timeline is not None and (not timeline.requires_auth or bool(token)):
            # 初期タイムラインが指定されており、権限要件を満たす場合のみチャンネルを購読する
            self._connect_timeline_on(bromine, timeline)

        self._set_status(StreamStatus.CONNECTING, instance)
        self._runner_task = asyncio.create_task(
            self._run_bromine(bromine, instance),
            name=f"mist-stream-{instance}",
        )

    async def stop(self) -> None:
        """稼働中の Bromine セッションをキャンセルし、チャンネル・キャプチャ状態を初期化する。"""
        runner_task = self._runner_task
        previous_instance = self._instance or ""

        self._runner_task = None
        self._brm = None
        self._timeline_channel_id = None
        self._active_timeline = None
        self._main_channel_id = None
        self._captured_note_ids.clear()

        if runner_task is not None:
            runner_task.cancel()

            try:
                await runner_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("Ignoring error while awaiting cancelled stream task", exc_info=True)

        if self._status is not StreamStatus.DISCONNECTED:
            self._set_status(StreamStatus.DISCONNECTED, previous_instance)

    def subscribe_timeline(self, timeline: TimelineType) -> None:
        """購読中のタイムラインストリーミングチャンネルを動的に切り替える。"""
        bromine = self._brm

        if bromine is None:
            return

        if timeline.requires_auth and not self._token:
            # 未ログイン状態で認証必須タイムラインへ切り替えた場合は既存購読のみ解除する
            self._disconnect_timeline_on(bromine)
            return

        if self._active_timeline == timeline and self._timeline_channel_id is not None:
            # 既に同一タイムラインのチャンネルを購読中であれば再接続しない
            return

        self._disconnect_timeline_on(bromine)
        self._connect_timeline_on(bromine, timeline)

    def sync_captured_notes(self, note_ids: Sequence[str]) -> None:
        """表示中・選択中ノートの集合に合わせて `subNote` 購読を上限件数内で差分同期する。"""
        bromine = self._brm

        if bromine is None:
            return

        desired_note_ids: list[str] = []
        seen_note_ids: set[str] = set()

        for note_id in note_ids:
            if note_id and note_id not in seen_note_ids:
                desired_note_ids.append(note_id)
                seen_note_ids.add(note_id)

            if len(desired_note_ids) >= self._max_captured_notes:
                # サーバー負荷とメモリ消費を抑えるため同時キャプチャ上限で打ち切る
                break

        desired_id_set = set(desired_note_ids)
        note_ids_to_remove = self._captured_note_ids - desired_id_set

        for note_id in note_ids_to_remove:
            with contextlib.suppress(ValueError):
                bromine.ws_unsubnote(note_id)
            self._captured_note_ids.discard(note_id)

        note_ids_to_add = desired_id_set - self._captured_note_ids

        for note_id in note_ids_to_add:
            try:
                bromine.ws_subnote(note_id, self._handle_note_updated)
                self._captured_note_ids.add(note_id)
            except ValueError:
                self._captured_note_ids.add(note_id)

    def _connect_timeline_on(self, bromine: BromineLike, timeline: TimelineType) -> None:
        """指定タイムラインに対応する WebSocket チャンネルを購読開始する。"""
        channel_name = _TIMELINE_CHANNELS[timeline]

        async def _on_timeline_event(payload: dict[str, Any]) -> None:
            """タイムラインチャンネルの受信ペイロードをハンドラへ転送する。"""
            await self._handle_timeline_event(timeline, payload)

        self._timeline_channel_id = bromine.ws_connect(channel_name, _on_timeline_event)
        self._active_timeline = timeline

    def _disconnect_timeline_on(self, bromine: BromineLike) -> None:
        """現在購読中のタイムラインチャンネルを切断し内部状態をクリアする。"""
        if self._timeline_channel_id is not None:
            with contextlib.suppress(ValueError):
                bromine.ws_disconnect(self._timeline_channel_id)
            self._timeline_channel_id = None

        self._active_timeline = None

    async def _run_bromine(self, bromine: BromineLike, instance: str) -> None:
        """Bromine のメインループを実行し、異常終了時に ERROR 状態へ遷移させる。"""
        try:
            await bromine.main()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("WebSocket streaming stopped for %s: %s", instance, exc)

            if self._brm is bromine:
                self._set_status(StreamStatus.ERROR, instance, detail=str(exc))

    async def _handle_timeline_event(
        self,
        timeline: TimelineType,
        payload: dict[str, Any],
    ) -> None:
        """タイムラインチャンネルで受信した新着ノートイベントを NoteStore へ反映する。"""
        instance = self._instance

        if not instance or not isinstance(payload, Mapping):
            # セッション終了済み、または不正なペイロード形式のイベントは無視する
            return

        if payload.get("type") != "note":
            return

        raw_note = payload.get("body")

        if not isinstance(raw_note, Mapping) or not raw_note.get("id"):
            # ノート ID を欠く不完全なボディは無視する
            return

        note = Note.from_dict(instance, raw_note)

        self._note_store.prepend_timeline_note(instance, timeline, note)

    async def _handle_main_channel_event(self, payload: dict[str, Any]) -> None:
        """main チャンネルで受信した通知イベントを NotificationStore へ反映する。"""
        instance = self._instance

        if not instance or not isinstance(payload, Mapping):
            # セッション終了済み、または不正なペイロード形式のイベントは無視する
            return

        event_type = payload.get("type")

        if event_type == "notification":
            raw_notification = payload.get("body")

            if isinstance(raw_notification, Mapping) and raw_notification.get("id"):
                # 有効な通知 ID を持つ新着通知を復元してストア先頭へ挿入する
                notification = Notification.from_dict(instance, raw_notification)
                self._notification_store.prepend_notification(instance, notification)

    async def _handle_note_updated(self, payload: dict[str, Any]) -> None:
        """`noteUpdated` イベント（削除・リアクション追加／解除）を NoteStore へ適用する。"""
        instance = self._instance

        if not instance or not isinstance(payload, Mapping):
            # セッション終了済み、または不正なペイロード形式のイベントは無視する
            return

        note_id = payload.get("id")
        update_type = payload.get("type")
        body = payload.get("body")

        if not isinstance(note_id, str) or not note_id:
            return

        if update_type == "deleted":
            # ノート削除通知を受信した場合はストアから削除し、キャプチャ購読も解除する
            self._note_store.delete_note(instance, note_id)

            if note_id in self._captured_note_ids:
                self._captured_note_ids.discard(note_id)
                bromine = self._brm

                if bromine is not None:
                    with contextlib.suppress(ValueError):
                        bromine.ws_unsubnote(note_id)
            return

        if not isinstance(body, Mapping):
            return

        reaction = body.get("reaction")
        user_id = body.get("userId")
        is_self = (
            isinstance(user_id, str)
            and self._current_user_id is not None
            and user_id == self._current_user_id
        )

        if update_type == "reacted" and isinstance(reaction, str) and reaction:
            # リアクション追加イベントを処理する（自身の楽観的送信エコーは重複加算をスキップ）
            if is_self and self._consume_optimistic_reaction(note_id, reaction):
                # 既に REST 応答側で +1 済みの楽観的リアクションと一致するためスキップする
                return

            self._note_store.apply_reaction_delta(
                instance,
                note_id,
                reaction,
                +1,
                my_reaction=reaction if is_self else None,
                update_my_reaction=is_self,
            )
        elif update_type == "unreacted" and isinstance(reaction, str) and reaction:
            # リアクション解除イベントを処理し、該当リアクションのカウントを 1 減算する
            self._note_store.apply_reaction_delta(
                instance,
                note_id,
                reaction,
                -1,
                my_reaction=None,
                update_my_reaction=is_self,
            )

    def _consume_optimistic_reaction(self, note_id: str, reaction: str) -> bool:
        """一致する楽観的リアクション記録が存在すれば消費して True を返す。"""
        self._prune_optimistic_reactions()

        # サーバーからのエコーではローカル絵文字に `@.` が付与される場合があるため両方照合する
        candidate_reactions = (reaction, reaction.replace("@.", ""))

        for candidate_reaction in candidate_reactions:
            if (note_id, candidate_reaction) in self._optimistic_reactions:
                # 記録済みの楽観的リアクションを 1 回限りで消費する
                self._optimistic_reactions.pop((note_id, candidate_reaction), None)
                return True

        return False

    def _prune_optimistic_reactions(self) -> None:
        """有効期限（TTL）を過ぎた楽観的リアクション記録を破棄する。"""
        now = time.monotonic()
        expired_keys = [
            reaction_key
            for reaction_key, expires_at in self._optimistic_reactions.items()
            if expires_at <= now
        ]

        for reaction_key in expired_keys:
            self._optimistic_reactions.pop(reaction_key, None)

    def _set_status(
        self,
        status: StreamStatus,
        instance: str,
        *,
        detail: Optional[str] = None,
    ) -> None:
        """接続状態を更新し、変化または詳細情報がある場合に状態イベントを発火する。"""
        if self._status == status and detail is None:
            return

        self._status = status
        self.events.emit(StreamStatusEvent(status=status, instance=instance, detail=detail))
