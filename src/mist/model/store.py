"""ストア抽象プロトコルおよびインメモリ実装。

ストレージ操作を狭いプロトコル背後に隠蔽することで、ViewModel や View を
変更せずに SQLite 実装と差し替えられる構成を維持する。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Optional, Protocol

from mist.model.domain import Emoji, Note, Notification, NotificationType, TimelineType
from mist.model.events import EventDispatcher


@dataclass(frozen=True, slots=True)
class NotesUpsertedEvent:
    """1 件以上のノートが新規保存または更新されたときに発火するイベント。"""

    instance: str
    note_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NotesDeletedEvent:
    """1 件以上のノートが削除されたときに発火するイベント（ストリーミング削除など）。"""

    instance: str
    note_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TimelineUpdatedEvent:
    """タイムラインのノート ID 順序リストが更新されたときに発火するイベント。"""

    instance: str
    timeline: TimelineType
    note_ids: tuple[str, ...]
    operation: Literal["replace", "prepend", "append", "delete", "clear"] = "replace"
    added_ids: tuple[str, ...] = ()
    total_count: Optional[int] = None


@dataclass(frozen=True, slots=True)
class EmojisUpdatedEvent:
    """インスタンスのカスタム絵文字一覧が更新されたときに発火するイベント。"""

    instance: str
    count: int


@dataclass(frozen=True, slots=True)
class NotificationsUpdatedEvent:
    """インスタンスの通知一覧が更新されたときに発火するイベント。"""

    instance: str
    count: int
    operation: Literal["replace", "prepend", "append", "clear"] = "replace"
    added_ids: tuple[str, ...] = ()


StoreEvent = (
    NotesUpsertedEvent
    | NotesDeletedEvent
    | TimelineUpdatedEvent
    | EmojisUpdatedEvent
    | NotificationsUpdatedEvent
)


class NoteStore(Protocol):
    """ノート本体とタイムライン順序を一元管理するストアのプロトコル。"""

    events: EventDispatcher[StoreEvent]

    def upsert_note(self, note: Note) -> None:
        """単一ノート（ネストされたリノート／返信を含む）を保存または更新する。"""

    def upsert_notes(self, notes: Sequence[Note]) -> None:
        """複数ノートをまとめて保存または更新する。"""

    def get_note(self, instance: str, note_id: str) -> Optional[Note]:
        """指定インスタンスおよびノート ID の最新ノートを取得する。"""

    def set_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        notes: Sequence[Note],
        *,
        append: bool = False,
    ) -> list[str]:
        """タイムラインのノート一覧を置換または末尾追記し、反映後のノート ID 一覧を返す。"""

    def prepend_timeline_note(
        self,
        instance: str,
        timeline: TimelineType,
        note: Note,
    ) -> None:
        """新着ノートをタイムライン先頭に挿入する。"""

    def get_timeline_notes(
        self,
        instance: str,
        timeline: TimelineType,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> list[Note]:
        """タイムラインのノート一覧を新しい順でページ取得する。"""

    def get_timeline_count(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        """タイムラインに保持されている総ノート件数を返す。"""

    def get_timeline_index(
        self,
        instance: str,
        timeline: TimelineType,
        note_id: str,
    ) -> Optional[int]:
        """指定ノート ID がタイムライン上の何番目に位置するかを返す。"""

    def get_oldest_timeline_note_id(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> Optional[str]:
        """タイムライン末尾（最古）のノート ID を返す。"""

    def clear_timeline(
        self,
        instance: str,
        timeline: Optional[TimelineType] = None,
    ) -> None:
        """指定タイムライン（未指定時は対象インスタンスの全タイムライン）を空にする。"""

    def update_note_reactions(
        self,
        instance: str,
        note_id: str,
        reactions: dict[str, int],
        *,
        my_reaction: Optional[str] = None,
        update_my_reaction: bool = False,
    ) -> Optional[Note]:
        """指定ノートのリアクション集計と自身のリアクション状態を上書き更新する。"""

    def apply_reaction_delta(
        self,
        instance: str,
        note_id: str,
        reaction: str,
        delta: int,
        *,
        my_reaction: Optional[str] = None,
        update_my_reaction: bool = False,
    ) -> Optional[Note]:
        """指定ノートの特定リアクション件数へ増減差分を適用する。"""

    def delete_note(self, instance: str, note_id: str) -> bool:
        """指定ノートをストアおよび全タイムラインから削除し、削除有無を返す。"""


class EmojiStore(Protocol):
    """インスタンスごとのカスタム絵文字カタログを管理するストアのプロトコル。"""

    events: EventDispatcher[StoreEvent]

    def set_emojis(self, instance: str, emojis: Sequence[Emoji]) -> None:
        """指定インスタンスのカスタム絵文字一覧を置き換える。"""

    def get_emojis(self, instance: str) -> list[Emoji]:
        """指定インスタンスのカスタム絵文字一覧を返す。"""

    def search_emojis(
        self,
        instance: str,
        query: str,
        *,
        limit: int = 50,
    ) -> list[Emoji]:
        """名前・エイリアス・カテゴリからカスタム絵文字を検索して返す。"""


class NotificationStore(Protocol):
    """インスタンスごとの通知履歴を管理するストアのプロトコル。"""

    events: EventDispatcher[StoreEvent]

    def set_notifications(
        self,
        instance: str,
        notifications: Sequence[Notification],
        *,
        append: bool = False,
    ) -> None:
        """通知一覧を置換または末尾追記する。"""

    def prepend_notification(
        self,
        instance: str,
        notification: Notification,
    ) -> None:
        """新着通知を先頭に挿入する。"""

    def get_notifications(
        self,
        instance: str,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        types: Optional[Collection[NotificationType]] = None,
    ) -> list[Notification]:
        """通知一覧を種別フィルタ・ページング付きで取得する。"""

    def get_notification_count(
        self,
        instance: str,
        *,
        types: Optional[Collection[NotificationType]] = None,
    ) -> int:
        """条件に一致する通知の総件数を返す。"""

    def get_notification_index(
        self,
        instance: str,
        notification_id: str,
        *,
        types: Optional[Collection[NotificationType]] = None,
    ) -> Optional[int]:
        """指定通知 ID がフィルタ適用後の何番目に位置するかを返す。"""

    def get_oldest_notification_id(self, instance: str) -> Optional[str]:
        """保持している通知のうち最古の通知 ID を返す。"""

    def clear(self, instance: Optional[str] = None) -> None:
        """指定インスタンス（未指定時は全インスタンス）の通知キャッシュを消去する。"""


class InMemoryNoteStore:
    """`(instance, note_id)` をキーに辞書で管理するインメモリ NoteStore 実装。"""

    def __init__(self) -> None:
        """インメモリノートストアを初期化する。"""
        self.events = EventDispatcher[StoreEvent]()
        self._notes: dict[tuple[str, str], Note] = {}
        self._timelines: dict[tuple[str, TimelineType], list[str]] = {}

    def upsert_note(self, note: Note) -> None:
        """単一ノート（ネストされたノートを含む）を保存し更新イベントを発火する。"""
        stored_ids = self._store_note_recursive(note)

        self.events.emit(NotesUpsertedEvent(instance=note.instance, note_ids=tuple(stored_ids)))

    def upsert_notes(self, notes: Sequence[Note]) -> None:
        """複数ノートをインスタンス別にまとめて保存し更新イベントを発火する。"""
        if not notes:
            return

        note_ids_by_instance: dict[str, list[str]] = {}

        for note in notes:
            stored_ids = self._store_note_recursive(note)
            note_ids_by_instance.setdefault(note.instance, []).extend(stored_ids)

        for instance, note_ids in note_ids_by_instance.items():
            self.events.emit(NotesUpsertedEvent(instance=instance, note_ids=tuple(note_ids)))

    def get_note(self, instance: str, note_id: str) -> Optional[Note]:
        """指定ノートを取得し、ネストされたリノート／返信も最新状態へ解決して返す。"""
        note = self._notes.get((instance, note_id))

        if note is None:
            return None

        return self._resolve_nested(note)

    def set_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        notes: Sequence[Note],
        *,
        append: bool = False,
    ) -> list[str]:
        """タイムラインのノート ID リストを置換または末尾追記する。"""
        if notes:
            self.upsert_notes(notes)

        timeline_key = (instance, timeline)
        existing_ids = list(self._timelines.get(timeline_key, [])) if append else []
        seen_ids = set(existing_ids)
        added_ids: list[str] = []

        for note in notes:
            if note.id and note.id not in seen_ids:
                # 有効かつ未登録のノート ID のみを順序維持で追加する
                existing_ids.append(note.id)
                seen_ids.add(note.id)
                added_ids.append(note.id)

        self._timelines[timeline_key] = existing_ids
        self.events.emit(
            TimelineUpdatedEvent(
                instance=instance,
                timeline=timeline,
                note_ids=tuple(existing_ids),
                operation="append" if append else "replace",
                added_ids=tuple(added_ids),
                total_count=len(existing_ids),
            )
        )

        return list(existing_ids)

    def prepend_timeline_note(
        self,
        instance: str,
        timeline: TimelineType,
        note: Note,
    ) -> None:
        """WebSocket ストリーミング等で到着した新着ノートをタイムライン先頭へ挿入する。"""
        self.upsert_note(note)

        timeline_key = (instance, timeline)
        note_ids = [
            existing_id
            for existing_id in self._timelines.get(timeline_key, [])
            if existing_id != note.id
        ]

        if note.id:
            note_ids.insert(0, note.id)

        self._timelines[timeline_key] = note_ids
        self.events.emit(
            TimelineUpdatedEvent(
                instance=instance,
                timeline=timeline,
                note_ids=tuple(note_ids),
                operation="prepend",
                added_ids=(note.id,) if note.id else (),
                total_count=len(note_ids),
            )
        )

    def get_timeline_notes(
        self,
        instance: str,
        timeline: TimelineType,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> list[Note]:
        """指定範囲のタイムラインノートを最新状態で解決して返す。"""
        note_ids = self._timelines.get((instance, timeline), [])
        start_index = max(0, offset)
        sliced_ids = (
            note_ids[start_index:]
            if limit is None
            else note_ids[start_index : start_index + max(0, limit)]
        )
        resolved_notes: list[Note] = []

        for note_id in sliced_ids:
            note = self.get_note(instance, note_id)

            if note is not None:
                resolved_notes.append(note)

        return resolved_notes

    def get_timeline_count(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        """指定タイムラインに保持されているノート件数を返す。"""
        return len(self._timelines.get((instance, timeline), ()))

    def get_timeline_index(
        self,
        instance: str,
        timeline: TimelineType,
        note_id: str,
    ) -> Optional[int]:
        """指定ノート ID のタイムライン内インデックスを返す。見つからない場合は None。"""
        note_ids = self._timelines.get((instance, timeline), ())

        try:
            return note_ids.index(note_id)
        except ValueError:
            return None

    def get_oldest_timeline_note_id(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> Optional[str]:
        """指定タイムライン末尾（最古）のノート ID を返す。"""
        note_ids = self._timelines.get((instance, timeline), ())

        return note_ids[-1] if note_ids else None

    def clear_timeline(
        self,
        instance: str,
        timeline: Optional[TimelineType] = None,
    ) -> None:
        """指定タイムラインまたは対象インスタンスの全タイムラインを空にする。"""
        if timeline is not None:
            # 単一タイムライン指定時は該当エントリのみ削除して clear イベントを発火する
            self._timelines.pop((instance, timeline), None)
            self.events.emit(
                TimelineUpdatedEvent(
                    instance=instance,
                    timeline=timeline,
                    note_ids=(),
                    operation="clear",
                    total_count=0,
                )
            )
            return

        target_timelines = [
            target_timeline
            for target_instance, target_timeline in list(self._timelines)
            if target_instance == instance
        ]

        for target_timeline in target_timelines:
            self._timelines.pop((instance, target_timeline), None)
            self.events.emit(
                TimelineUpdatedEvent(
                    instance=instance,
                    timeline=target_timeline,
                    note_ids=(),
                    operation="clear",
                    total_count=0,
                )
            )

    def update_note_reactions(
        self,
        instance: str,
        note_id: str,
        reactions: dict[str, int],
        *,
        my_reaction: Optional[str] = None,
        update_my_reaction: bool = False,
    ) -> Optional[Note]:
        """指定ノートのリアクション辞書と自身のリアクション状態を更新する。"""
        note_key = (instance, note_id)
        existing_note = self._notes.get(note_key)

        if existing_note is None:
            return None

        updated_note = replace(
            existing_note,
            reactions=dict(reactions),
            my_reaction=my_reaction if update_my_reaction else existing_note.my_reaction,
        )

        self._notes[note_key] = updated_note
        self.events.emit(NotesUpsertedEvent(instance=instance, note_ids=(note_id,)))

        return self._resolve_nested(updated_note)

    def apply_reaction_delta(
        self,
        instance: str,
        note_id: str,
        reaction: str,
        delta: int,
        *,
        my_reaction: Optional[str] = None,
        update_my_reaction: bool = False,
    ) -> Optional[Note]:
        """指定リアクションのカウントへ差分を加算・減算し、0 以下になったキーを削除する。"""
        note_key = (instance, note_id)
        existing_note = self._notes.get(note_key)

        if existing_note is None:
            return None

        updated_reactions = dict(existing_note.reactions)
        new_count = updated_reactions.get(reaction, 0) + delta

        if new_count > 0:
            updated_reactions[reaction] = new_count
        else:
            updated_reactions.pop(reaction, None)

        return self.update_note_reactions(
            instance,
            note_id,
            updated_reactions,
            my_reaction=my_reaction,
            update_my_reaction=update_my_reaction,
        )

    def delete_note(self, instance: str, note_id: str) -> bool:
        """指定ノートを本体辞書と全タイムラインから削除し、影響イベントを発火する。"""
        removed = self._notes.pop((instance, note_id), None) is not None
        affected_timelines: list[tuple[TimelineType, tuple[str, ...]]] = []

        for (target_instance, target_timeline), note_ids in list(self._timelines.items()):
            if target_instance == instance and note_id in note_ids:
                # 該当ノート ID を含むタイムラインから取り除き、後続イベント用に記録する
                remaining_ids = [existing_id for existing_id in note_ids if existing_id != note_id]
                self._timelines[(target_instance, target_timeline)] = remaining_ids
                affected_timelines.append((target_timeline, tuple(remaining_ids)))
                removed = True

        if removed:
            # 削除が成立した場合のみノート削除イベントと影響タイムラインの更新イベントを発火する
            self.events.emit(NotesDeletedEvent(instance=instance, note_ids=(note_id,)))

            for affected_timeline, remaining_note_ids in affected_timelines:
                self.events.emit(
                    TimelineUpdatedEvent(
                        instance=instance,
                        timeline=affected_timeline,
                        note_ids=remaining_note_ids,
                        operation="delete",
                        total_count=len(remaining_note_ids),
                    )
                )

        return removed

    def _store_note_recursive(self, note: Note) -> list[str]:
        """リノート先・返信先を含めて再帰的にノートを保存し、保存した ID 一覧を返す。"""
        stored_ids: list[str] = []

        if note.renote is not None:
            stored_ids.extend(self._store_note_recursive(note.renote))
        if note.reply is not None:
            stored_ids.extend(self._store_note_recursive(note.reply))
        if note.id:
            self._notes[(note.instance, note.id)] = note
            stored_ids.append(note.id)

        return stored_ids

    def _resolve_nested(self, note: Note, *, _depth: int = 0) -> Note:
        """ネストされたリノート／返信を最大 3 階層までストア内の最新レコードへ差し替える。"""
        if _depth >= 3:
            return note

        renote = note.renote

        if note.renote_id is not None:
            latest_renote = self._notes.get((note.instance, note.renote_id))

            if latest_renote is not None:
                renote = self._resolve_nested(latest_renote, _depth=_depth + 1)

        reply = note.reply

        if note.reply_id is not None:
            latest_reply = self._notes.get((note.instance, note.reply_id))

            if latest_reply is not None:
                reply = self._resolve_nested(latest_reply, _depth=_depth + 1)

        if renote is note.renote and reply is note.reply:
            # リノート先・返信先ともに更新不要であれば元のインスタンスをそのまま返す
            return note

        return replace(note, renote=renote, reply=reply)


class InMemoryEmojiStore:
    """インスタンスごとのカスタム絵文字カタログを保持するインメモリ実装。"""

    def __init__(self) -> None:
        """インメモリ絵文字ストアを初期化する。"""
        self.events = EventDispatcher[StoreEvent]()
        self._emojis: dict[str, list[Emoji]] = {}

    def set_emojis(self, instance: str, emojis: Sequence[Emoji]) -> None:
        """指定インスタンスのカスタム絵文字一覧を保存し更新イベントを発火する。"""
        copied_emojis = list(emojis)

        self._emojis[instance] = copied_emojis
        self.events.emit(EmojisUpdatedEvent(instance=instance, count=len(copied_emojis)))

    def get_emojis(self, instance: str) -> list[Emoji]:
        """指定インスタンスのカスタム絵文字一覧のコピーを返す。"""
        return list(self._emojis.get(instance, ()))

    def search_emojis(
        self,
        instance: str,
        query: str,
        *,
        limit: int = 50,
    ) -> list[Emoji]:
        """前方一致を優先し、部分一致（名前・エイリアス・カテゴリ）を含めて検索する。"""
        catalog = self._emojis.get(instance, ())
        normalized_query = query.strip().lower()

        if not normalized_query:
            return list(catalog[:limit])

        prefix_matches: list[Emoji] = []
        contains_matches: list[Emoji] = []

        for emoji in catalog:
            name_lower = emoji.name.lower()

            if name_lower.startswith(normalized_query):
                prefix_matches.append(emoji)
            elif (
                normalized_query in name_lower
                or any(normalized_query in alias.lower() for alias in emoji.aliases)
                or (emoji.category is not None and normalized_query in emoji.category.lower())
            ):
                # 絵文字名の部分一致、エイリアス一致、またはカテゴリ名一致を次点候補として収集する
                contains_matches.append(emoji)

            if len(prefix_matches) >= limit:
                # 前方一致だけで上限件数に達したため残りの走査を打ち切る
                break

        combined_emojis = prefix_matches + contains_matches

        return combined_emojis[:limit]


class InMemoryNotificationStore:
    """インスタンスごとの通知一覧を保持するインメモリ実装。"""

    def __init__(self, note_store: Optional[NoteStore] = None) -> None:
        """インメモリ通知ストアを初期化する。

        Args:
            note_store: 通知に埋め込まれたノートを同期・最新解決するための NoteStore。
        """
        self.events = EventDispatcher[StoreEvent]()
        self._note_store = note_store
        self._notifications: dict[str, list[Notification]] = {}

    def set_notifications(
        self,
        instance: str,
        notifications: Sequence[Notification],
        *,
        append: bool = False,
    ) -> None:
        """通知一覧を置換または末尾追記し、埋め込みノートも NoteStore へ同期する。"""
        copied_notifications = list(notifications)

        if self._note_store is not None:
            # 通知に含まれる関連ノートを NoteStore へ保存しリアクション更新等を共有する
            embedded_notes = [
                notification.note
                for notification in copied_notifications
                if notification.note is not None
            ]

            if embedded_notes:
                self._note_store.upsert_notes(embedded_notes)

        added_ids: list[str] = []

        if append:
            # 既存通知の末尾へ未登録 ID の通知のみを追記する
            existing_notifications = list(self._notifications.get(instance, ()))
            seen_ids = {notification.id for notification in existing_notifications}

            for notification in copied_notifications:
                if notification.id and notification.id not in seen_ids:
                    # 有効かつ未登録の通知 ID のみを順序維持で末尾追記する
                    existing_notifications.append(notification)
                    seen_ids.add(notification.id)
                    added_ids.append(notification.id)

            merged_notifications = existing_notifications
        else:
            # 通知一覧全体を新しいシーケンスで重複排除しつつ置き換える
            seen_replace_ids: set[str] = set()
            merged_notifications = []

            for notification in copied_notifications:
                if notification.id and notification.id not in seen_replace_ids:
                    # 有効かつ重複していない通知 ID のみを順序維持で採用する
                    merged_notifications.append(notification)
                    seen_replace_ids.add(notification.id)
                    added_ids.append(notification.id)

        self._notifications[instance] = merged_notifications
        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=len(merged_notifications),
                operation="append" if append else "replace",
                added_ids=tuple(added_ids),
            )
        )

    def prepend_notification(
        self,
        instance: str,
        notification: Notification,
    ) -> None:
        """ストリーミングで受信した新着通知を先頭に挿入する。"""
        if self._note_store is not None and notification.note is not None:
            # 通知に付随するノートも NoteStore へ反映する
            self._note_store.upsert_note(notification.note)

        existing_notifications = [
            existing_notification
            for existing_notification in self._notifications.get(instance, ())
            if existing_notification.id != notification.id
        ]

        if notification.id:
            existing_notifications.insert(0, notification)

        self._notifications[instance] = existing_notifications
        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=len(existing_notifications),
                operation="prepend",
                added_ids=(notification.id,) if notification.id else (),
            )
        )

    def get_notifications(
        self,
        instance: str,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        types: Optional[Collection[NotificationType]] = None,
    ) -> list[Notification]:
        """種別フィルタ・ページングを適用した通知一覧を最新ノート解決済みで返す。"""
        notifications = self._notifications.get(instance, ())

        if types is not None:
            allowed_types = set(types)
            notifications = [
                notification
                for notification in notifications
                if notification.type in allowed_types
            ]

        start_index = max(0, offset)
        sliced_notifications = (
            list(notifications[start_index:])
            if limit is None
            else list(notifications[start_index : start_index + max(0, limit)])
        )

        if self._note_store is None:
            return sliced_notifications

        resolved_notifications: list[Notification] = []

        for notification in sliced_notifications:
            if notification.note is not None:
                latest_note = self._note_store.get_note(instance, notification.note.id)

                if latest_note is not None and latest_note is not notification.note:
                    # NoteStore 側でリアクション等が更新されている場合は最新ノートに差し替える
                    notification = replace(notification, note=latest_note)

            resolved_notifications.append(notification)

        return resolved_notifications

    def get_notification_count(
        self,
        instance: str,
        *,
        types: Optional[Collection[NotificationType]] = None,
    ) -> int:
        """指定種別フィルタに一致する通知件数を返す。"""
        notifications = self._notifications.get(instance, ())

        if types is None:
            return len(notifications)

        allowed_types = set(types)

        return sum(1 for notification in notifications if notification.type in allowed_types)

    def get_notification_index(
        self,
        instance: str,
        notification_id: str,
        *,
        types: Optional[Collection[NotificationType]] = None,
    ) -> Optional[int]:
        """指定種別フィルタ適用後のリストにおける通知 ID の位置を返す。"""
        notifications = self._notifications.get(instance, ())
        allowed_types = set(types) if types is not None else None
        matched_index = 0

        for notification in notifications:
            if allowed_types is not None and notification.type not in allowed_types:
                # 指定された種別フィルタに該当しない通知はインデックス計算から除外する
                continue
            if notification.id == notification_id:
                return matched_index
            matched_index += 1

        return None

    def get_oldest_notification_id(self, instance: str) -> Optional[str]:
        """保持している通知のうち末尾（最古）の通知 ID を返す。"""
        notifications = self._notifications.get(instance, ())

        return notifications[-1].id if notifications else None

    def clear(self, instance: Optional[str] = None) -> None:
        """指定インスタンスまたは全インスタンスの通知を消去し clear イベントを発火する。"""
        if instance is None:
            # インスタンス未指定時は保持している全インスタンス分を消去してそれぞれ通知する
            target_instances = list(self._notifications)
            self._notifications.clear()

            for target_instance in target_instances:
                self.events.emit(
                    NotificationsUpdatedEvent(
                        instance=target_instance,
                        count=0,
                        operation="clear",
                    )
                )
        else:
            self._notifications.pop(instance, None)
            self.events.emit(
                NotificationsUpdatedEvent(instance=instance, count=0, operation="clear")
            )
