"""設定・API クライアント・ストア・セッションを統合するアプリケーション Model ファサード。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

from mist.model.api import MisskeyApiClient
from mist.model.config import ConfigRepository, get_db_path
from mist.model.domain import (
    DEFAULT_INSTANCE,
    AccountConfig,
    Emoji,
    InstanceMeta,
    MiAuthSession,
    Note,
    NoteDraft,
    Notification,
    StorageMode,
    TimelineType,
    User,
    Visibility,
    normalize_instance,
)
from mist.model.errors import AuthRequiredError, ErrorCode, MistError
from mist.model.events import EventDispatcher
from mist.model.sqlite_store import (
    SqliteDatabase,
    SqliteEmojiStore,
    SqliteNoteStore,
    SqliteNotificationStore,
)
from mist.model.store import (
    EmojiStore,
    NoteStore,
    NotificationStore,
)
from mist.model.streaming import StreamingService

logger = logging.getLogger(__name__)


_SHORTCODE_RE = re.compile(r"^[a-zA-Z0-9_+-]+(?:@[a-zA-Z0-9.-]+)?$")


def format_reaction_value(raw: str) -> str:
    """カスタム絵文字名を `:name:` 形式へ正規化する（Unicode 絵文字はそのまま返す）。"""
    cleaned_reaction = raw.strip()

    if not cleaned_reaction:
        raise MistError(ErrorCode.VALIDATION_ERROR, "Reaction must not be empty")

    if cleaned_reaction.startswith(":") and cleaned_reaction.endswith(":") and len(cleaned_reaction) > 2:
        # 既に `:name:` 形式で囲まれているカスタム絵文字はそのまま採用する
        return cleaned_reaction

    if _SHORTCODE_RE.match(cleaned_reaction):
        # 英数字と記号のみで構成されるショートコード名はコロンで囲む
        return f":{cleaned_reaction}:"

    return cleaned_reaction


@dataclass(frozen=True, slots=True)
class SessionChangedEvent:
    """接続先インスタンス、ログイン中アカウント、またはメタ情報が変化したときのイベント。"""

    reason: Literal[
        "instance_changed",
        "account_changed",
        "logged_out",
        "meta_updated",
        "icon_updated",
    ]
    instance: str
    account_id: Optional[str]


class AppModel:
    """設定リポジトリ・REST API・ストア・ストリーミングを束ねる UI 非依存ルート Model。"""

    def __init__(
        self,
        *,
        config: Optional[ConfigRepository] = None,
        api: Optional[MisskeyApiClient] = None,
        db: Optional[SqliteDatabase] = None,
        db_path: Optional[str | Path] = None,
        note_store: Optional[NoteStore] = None,
        emoji_store: Optional[EmojiStore] = None,
        notification_store: Optional[NotificationStore] = None,
        streaming: Optional[StreamingService] = None,
        enable_streaming: bool = False,
    ) -> None:
        """アプリケーション Model を初期化する。

        テスト時に外部ネットワーク接続が自動発生しないよう、`enable_streaming` は既定で False。
        """
        self.config = config if config is not None else ConfigRepository()
        self.api = api if api is not None else MisskeyApiClient()

        needs_default_store = (
            note_store is None or emoji_store is None or notification_store is None
        )
        self._db: Optional[SqliteDatabase] = db
        self._owns_db: bool = False

        if self._db is None and needs_default_store:
            # 既定の SQLite ストアが必要な場合のみ設定モードに応じた DB を内部生成する
            if db_path is not None:
                target_path: str | Path = db_path
            elif self.config.storage_mode == StorageMode.SQLITE_FILE:
                target_path = get_db_path()
            else:
                target_path = ":memory:"

            self._db = SqliteDatabase(target_path)
            self._owns_db = True

        self.note_store: NoteStore = (
            note_store if note_store is not None else SqliteNoteStore(self._db)  # type: ignore[arg-type]
        )
        self.emoji_store: EmojiStore = (
            emoji_store if emoji_store is not None else SqliteEmojiStore(self._db)  # type: ignore[arg-type]
        )
        self.notification_store: NotificationStore = (
            notification_store
            if notification_store is not None
            else SqliteNotificationStore(self._db, note_store=self.note_store)  # type: ignore[arg-type]
        )
        self.streaming: StreamingService = (
            streaming
            if streaming is not None
            else StreamingService(
                note_store=self.note_store,
                notification_store=self.notification_store,
            )
        )
        self._streaming_enabled: bool = enable_streaming
        self._streaming_timeline: Optional[TimelineType] = None
        self._streaming_restart_task: Optional[asyncio.Task[None]] = None
        self.session_events = EventDispatcher[SessionChangedEvent]()

        default_account = self.config.get_default_account()

        self._current_instance: str = (
            default_account.instance if default_account is not None else DEFAULT_INSTANCE
        )
        self._current_account_id: Optional[str] = (
            default_account.account_id if default_account is not None else None
        )
        self._current_user: Optional[User] = None
        self._current_meta: Optional[InstanceMeta] = None
        self._current_icon_bytes: Optional[bytes] = None

    @property
    def database(self) -> Optional[SqliteDatabase]:
        """使用中の SQLite データベース接続を返す（未生成の場合は None）。"""
        return self._db

    @property
    def current_instance(self) -> str:
        """現在接続中のインスタンスホスト名を返す。"""
        return self._current_instance

    @property
    def current_account_id(self) -> Optional[str]:
        """現在選択中のアカウント ID を返す（未ログイン時は None）。"""
        return self._current_account_id

    @property
    def current_account(self) -> Optional[AccountConfig]:
        """現在選択中のアカウント設定を返す（未ログイン時は None）。"""
        if self._current_account_id is None:
            return None

        return self.config.get_account(self._current_account_id)

    @property
    def current_token(self) -> Optional[str]:
        """現在ログイン中アカウントのアクセストークンを返す。"""
        account = self.current_account

        return account.token if account is not None else None

    @property
    def current_user(self) -> Optional[User]:
        """検証済みの現在ログイン中ユーザー情報を返す。"""
        return self._current_user

    @property
    def current_meta(self) -> Optional[InstanceMeta]:
        """取得済みの現在インスタンスメタ情報を返す。"""
        return self._current_meta

    @property
    def current_icon_bytes(self) -> Optional[bytes]:
        """取得済みの現在インスタンスアイコン画像のバイナリを返す。"""
        return self._current_icon_bytes

    @property
    def is_logged_in(self) -> bool:
        """現在いずれかのアカウントでログイン中かどうかを返す。"""
        return self.current_account is not None

    @property
    def streaming_enabled(self) -> bool:
        """WebSocket ストリーミング機能が有効化されているかどうかを返す。"""
        return self._streaming_enabled

    def _effective_streaming_timeline(
        self,
        timeline: Optional[TimelineType] = None,
    ) -> TimelineType:
        """ログイン状態と指定値から実際に購読すべきタイムライン種別を決定する。"""
        effective_timeline = timeline if timeline is not None else self._streaming_timeline

        if effective_timeline is None:
            effective_timeline = TimelineType.HOME if self.is_logged_in else TimelineType.LOCAL

        if effective_timeline.requires_auth and not self.is_logged_in:
            # 未ログイン状態では認証必須タイムラインを購読できないためローカルへフォールバックする
            effective_timeline = TimelineType.LOCAL

        return effective_timeline

    async def start_streaming(self, timeline: Optional[TimelineType] = None) -> None:
        """現在のインスタンスとセッション状態で WebSocket ストリーミングを開始・再起動する。"""
        effective_timeline = self._effective_streaming_timeline(timeline)
        self._streaming_timeline = effective_timeline

        await self.streaming.start(
            self._current_instance,
            self.current_token,
            timeline=effective_timeline,
            current_user_id=self._current_user.id if self._current_user is not None else None,
        )

    async def stop_streaming(self) -> None:
        """稼働中の WebSocket ストリーミングおよび待機中の再起動タスクをすべて停止する。"""
        restart_task = self._streaming_restart_task
        self._streaming_restart_task = None

        if restart_task is not None and not restart_task.done():
            # 進行中の再起動タスクを先にキャンセルして完了を待機する
            restart_task.cancel()

            with contextlib.suppress(asyncio.CancelledError):
                await restart_task

        await self.streaming.stop()

    def set_streaming_timeline(self, timeline: TimelineType) -> None:
        """アクティブなタイムライン種別を記憶し、ストリーミング稼働中であればチャンネルを切り替える。"""
        self._streaming_timeline = timeline

        if self.streaming.is_active:
            self.streaming.subscribe_timeline(timeline)

    def sync_captured_notes(self, note_ids: Sequence[str]) -> None:
        """ストリーミング稼働中であれば、表示・選択ノート集合の `subNote` キャプチャを同期する。"""
        if self.streaming.is_active:
            self.streaming.sync_captured_notes(note_ids)

    def _schedule_streaming_restart(self, timeline: Optional[TimelineType] = None) -> None:
        """同期メソッド（logout 等）から安全にストリーミング再起動タスクをスケジュールする。"""
        if not self._streaming_enabled:
            return

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return

        if self._streaming_restart_task is not None and not self._streaming_restart_task.done():
            # 既に待機中の再起動タスクがある場合は新しい再起動要求で上書きする
            self._streaming_restart_task.cancel()

        async def _restart() -> None:
            """バックグラウンドでストリーミングセッションを再起動する。"""
            try:
                await self.start_streaming(timeline)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Failed to restart streaming session", exc_info=True)

        self._streaming_restart_task = asyncio.create_task(
            _restart(),
            name="mist-stream-restart",
        )

    async def initialize(self) -> None:
        """起動時のベストエフォート初期化（既定アカウント検証・メタ情報取得・ストリーミング開始）。"""
        account = self.current_account

        if account is not None:
            try:
                user = await self.api.verify_token(account.instance, account.token)
                self._current_user = user

                if account.name != user.name or account.username != user.username:
                    # サーバー側で表示名やユーザー名が変更されていればローカル設定へ反映する
                    self.config.update_account(
                        account.account_id,
                        name=user.name,
                        username=user.username,
                    )
            except MistError as exc:
                logger.warning("Startup token verification failed: %s", exc)

        try:
            await self.fetch_instance_meta()
        except MistError as exc:
            logger.warning("Startup meta fetch failed: %s", exc)

        if self._streaming_enabled:
            await self.start_streaming()

    async def connect_instance(self, instance: str) -> InstanceMeta:
        """指定インスタンスへ未認証ブラウズモード（LTL / GTL）で接続する。"""
        host = normalize_instance(instance)

        meta = await self.api.get_meta(host)

        self._current_instance = host
        self._current_account_id = None
        self._current_user = None
        self._current_meta = meta
        self._current_icon_bytes = None
        self.session_events.emit(
            SessionChangedEvent(
                reason="instance_changed",
                instance=host,
                account_id=None,
            )
        )

        if self._streaming_enabled:
            await self.start_streaming(TimelineType.LOCAL)

        return meta

    async def fetch_instance_meta(self) -> InstanceMeta:
        """現在接続中インスタンスのメタ情報を再取得し、更新イベントを発火する。"""
        meta = await self.api.get_meta(self._current_instance)

        self._current_meta = meta
        self.session_events.emit(
            SessionChangedEvent(
                reason="meta_updated",
                instance=self._current_instance,
                account_id=self._current_account_id,
            )
        )

        return meta

    async def fetch_instance_icon(self) -> Optional[bytes]:
        """現在インスタンスのアイコン画像を取得し、キャッシュと更新イベントを反映する。"""
        meta = self._current_meta

        if meta is None:
            meta = await self.fetch_instance_meta()

        if not meta.icon_url:
            self._current_icon_bytes = None
            return None

        icon_bytes = await self.api.fetch_bytes(meta.icon_url)

        self._current_icon_bytes = icon_bytes
        self.session_events.emit(
            SessionChangedEvent(
                reason="icon_updated",
                instance=self._current_instance,
                account_id=self._current_account_id,
            )
        )

        return icon_bytes

    async def select_account(
        self,
        account_id: str,
        *,
        verify: bool = True,
    ) -> AccountConfig:
        """登録済みアカウントへ切り替え、必要に応じてトークン検証とストリーミング切替を行う。"""
        account = self.config.get_account(account_id)

        if account is None:
            raise MistError(ErrorCode.NOT_FOUND, f"Account not found: {account_id}")

        user: Optional[User] = None

        if verify:
            user = await self.api.verify_token(account.instance, account.token)

            if account.name != user.name or account.username != user.username:
                # 検証結果のプロフィール情報が変化していれば設定ファイルへ同期する
                account = self.config.update_account(
                    account.account_id,
                    name=user.name,
                    username=user.username,
                )

        instance_changed = self._current_instance != account.instance
        self._current_instance = account.instance
        self._current_account_id = account.account_id
        self._current_user = user

        if instance_changed:
            # 接続先インスタンスが変わった場合は旧インスタンスのメタ情報とアイコンを破棄する
            self._current_meta = None
            self._current_icon_bytes = None

        self.session_events.emit(
            SessionChangedEvent(
                reason="account_changed",
                instance=self._current_instance,
                account_id=self._current_account_id,
            )
        )

        if self._streaming_enabled:
            await self.start_streaming(TimelineType.HOME)

        return account

    def logout(self) -> None:
        """現在のログインセッションを解除し、未認証状態へ戻す。"""
        if self._current_account_id is None:
            return

        self._current_account_id = None
        self._current_user = None
        self.session_events.emit(
            SessionChangedEvent(
                reason="logged_out",
                instance=self._current_instance,
                account_id=None,
            )
        )

        self._schedule_streaming_restart(TimelineType.LOCAL)

    async def register_account_with_token(
        self,
        instance: str,
        token: str,
        *,
        activate: bool = True,
    ) -> AccountConfig:
        """アクセストークンを検証してアカウントを登録し、必要に応じて即座に切り替える。"""
        host = normalize_instance(instance)

        user = await self.api.verify_token(host, token)
        account = self.config.add_account(
            instance=host,
            token=token,
            name=user.name,
            username=user.username,
        )

        if activate:
            await self.select_account(account.account_id, verify=False)
            self._current_user = user
            self.streaming.set_current_user_id(user.id)

        return account

    def start_miauth(self, instance: Optional[str] = None) -> MiAuthSession:
        """指定インスタンス（未指定時は現在の接続先）向けの MiAuth セッションを開始する。"""
        target_instance = instance if instance is not None else self._current_instance

        return self.api.create_miauth_session(target_instance)

    async def complete_miauth(
        self,
        session: MiAuthSession,
        *,
        activate: bool = True,
    ) -> AccountConfig:
        """MiAuth の承認を確定してアカウントを登録し、必要に応じて即座に切り替える。"""
        token, user = await self.api.check_miauth(session)
        account = self.config.add_account(
            instance=session.instance,
            token=token,
            name=user.name,
            username=user.username,
        )

        if activate:
            await self.select_account(account.account_id, verify=False)
            self._current_user = user
            self.streaming.set_current_user_id(user.id)

        return account

    def remove_account(self, account_id: str) -> None:
        """登録済みアカウントを削除する（選択中だった場合は先にログアウトする）。"""
        if self._current_account_id == account_id:
            self.logout()

        self.config.remove_account(account_id)

    async def fetch_timeline(
        self,
        timeline: TimelineType,
        *,
        limit: int = 30,
        until_id: Optional[str] = None,
    ) -> list[Note]:
        """指定タイムラインのノートを REST API で取得して NoteStore へ反映する。"""
        notes = await self.api.get_timeline(
            self._current_instance,
            timeline,
            token=self.current_token,
            limit=limit,
            until_id=until_id,
        )

        self.note_store.set_timeline(
            self._current_instance,
            timeline,
            notes,
            append=until_id is not None,
        )

        return [
            self.note_store.get_note(self._current_instance, note.id) or note
            for note in notes
            if note.id
        ]

    async def fetch_note(self, note_id: str) -> Note:
        """単一ノートの最新情報を REST API から取得して NoteStore へ保存する。"""
        note = await self.api.get_note(
            self._current_instance,
            note_id,
            token=self.current_token,
        )

        self.note_store.upsert_note(note)

        return self.note_store.get_note(self._current_instance, note.id) or note

    async def create_note(
        self,
        *,
        text: Optional[str] = None,
        cw: Optional[str] = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Optional[Sequence[str]] = None,
        reply_id: Optional[str] = None,
        renote_id: Optional[str] = None,
    ) -> Note:
        """新規ノートを投稿し、作成結果を NoteStore へ反映して返す。"""
        token = self._require_token()

        created_note = await self.api.create_note(
            self._current_instance,
            token=token,
            text=text,
            cw=cw,
            visibility=visibility,
            visible_user_ids=visible_user_ids,
            reply_id=reply_id,
            renote_id=renote_id,
        )

        self.note_store.upsert_note(created_note)

        return created_note

    async def list_drafts(self, *, limit: int = 30) -> list[NoteDraft]:
        """サーバー上のノート下書き一覧を取得し、埋め込みノートも NoteStore へ同期する。"""
        token = self._require_token()

        drafts = await self.api.list_drafts(
            self._current_instance,
            token=token,
            limit=limit,
        )
        embedded_notes = [
            related_note
            for draft in drafts
            for related_note in (draft.reply, draft.renote)
            if related_note is not None
        ]

        if embedded_notes:
            self.note_store.upsert_notes(embedded_notes)

        return drafts

    async def save_draft(
        self,
        *,
        draft_id: Optional[str] = None,
        text: Optional[str] = None,
        cw: Optional[str] = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Optional[Sequence[str]] = None,
        reply_id: Optional[str] = None,
        renote_id: Optional[str] = None,
    ) -> NoteDraft:
        """下書きを新規作成または更新して保存する（`draft_id` の有無で自動切替）。"""
        token = self._require_token()

        if draft_id is not None:
            return await self.api.update_draft(
                self._current_instance,
                draft_id,
                token=token,
                text=text,
                cw=cw,
                visibility=visibility,
                visible_user_ids=visible_user_ids,
                reply_id=reply_id,
                renote_id=renote_id,
            )

        return await self.api.create_draft(
            self._current_instance,
            token=token,
            text=text,
            cw=cw,
            visibility=visibility,
            visible_user_ids=visible_user_ids,
            reply_id=reply_id,
            renote_id=renote_id,
        )

    async def delete_draft(self, draft_id: str) -> None:
        """指定 ID の下書きをサーバーから削除する。"""
        token = self._require_token()

        await self.api.delete_draft(self._current_instance, draft_id, token=token)

    async def search_users(self, query: str, *, limit: int = 20) -> list[User]:
        """現在接続中のインスタンスでユーザーを検索する。"""
        return await self.api.search_users(
            self._current_instance,
            query,
            token=self.current_token,
            limit=limit,
        )

    async def resolve_users(self, user_ids: Sequence[str]) -> list[User]:
        """ユーザー ID 列をユーザー情報へ一括解決する（取得失敗 ID はプレースホルダで補完）。"""
        unique_user_ids = list(dict.fromkeys(user_id for user_id in user_ids if user_id))

        if not unique_user_ids:
            return []

        try:
            users = await self.api.get_users_by_ids(
                self._current_instance,
                unique_user_ids,
                token=self.current_token,
            )
        except MistError as exc:
            logger.warning("Failed to resolve visibleUserIds %s: %s", unique_user_ids, exc)
            users = []

        users_by_id = {user.id: user for user in users}

        return [
            users_by_id.get(user_id, User(id=user_id, username=user_id))
            for user_id in unique_user_ids
        ]

    async def renote(self, note_id: str) -> Note:
        """指定ノートを本文なしで単純リノートする。"""
        return await self.create_note(renote_id=note_id)

    async def react_to_note(self, note_id: str, reaction: str) -> Optional[Note]:
        """指定ノートへリアクションを送信し、NoteStore のカウントを楽観的に更新する。"""
        token = self._require_token()
        formatted_reaction = format_reaction_value(reaction)

        # REST 応答と WebSocket エコーの順序に依存せず +1 のみ反映するため事前に登録する
        self.streaming.mark_optimistic_reaction(note_id, formatted_reaction)

        try:
            await self.api.create_reaction(
                self._current_instance,
                note_id,
                formatted_reaction,
                token=token,
            )
        except Exception:
            self.streaming.unmark_optimistic_reaction(note_id, formatted_reaction)
            raise

        existing_note = self.note_store.get_note(self._current_instance, note_id)

        if existing_note is not None:
            # ストアに存在するノートであれば即座にリアクション数と自身のリアクションを反映する
            updated_reactions = dict(existing_note.reactions)
            updated_reactions[formatted_reaction] = updated_reactions.get(formatted_reaction, 0) + 1

            return self.note_store.update_note_reactions(
                self._current_instance,
                note_id,
                updated_reactions,
                my_reaction=formatted_reaction,
                update_my_reaction=True,
            )

        return None

    async def fetch_emojis(self) -> list[Emoji]:
        """現在インスタンスのカスタム絵文字一覧を取得し EmojiStore へ保存する。"""
        emojis = await self.api.get_emojis(self._current_instance)

        self.emoji_store.set_emojis(self._current_instance, emojis)

        return self.emoji_store.get_emojis(self._current_instance)

    async def fetch_notifications(
        self,
        *,
        limit: int = 50,
        until_id: Optional[str] = None,
    ) -> list[Notification]:
        """ログイン中アカウントの通知一覧を取得して NotificationStore へ反映する。"""
        token = self._require_token()

        notifications = await self.api.get_notifications(
            self._current_instance,
            token=token,
            limit=limit,
            until_id=until_id,
        )

        self.notification_store.set_notifications(
            self._current_instance,
            notifications,
            append=until_id is not None,
        )

        return list(notifications)

    def add_reaction_to_deck(self, reaction: str) -> list[str]:
        """ログイン中アカウントのリアクションデッキへ絵文字を追加して永続化する。"""
        account = self.current_account

        if account is None:
            raise AuthRequiredError("Managing reaction deck requires authentication")

        formatted_reaction = format_reaction_value(reaction)
        reaction_deck = list(account.reaction_deck)

        if formatted_reaction not in reaction_deck:
            reaction_deck.append(formatted_reaction)
            self.config.update_account(account.account_id, reaction_deck=reaction_deck)

        return reaction_deck

    def remove_reaction_from_deck(self, reaction: str) -> list[str]:
        """ログイン中アカウントのリアクションデッキから指定絵文字を削除して永続化する。"""
        account = self.current_account

        if account is None:
            raise AuthRequiredError("Managing reaction deck requires authentication")

        reaction_deck = [
            existing_reaction
            for existing_reaction in account.reaction_deck
            if existing_reaction != reaction
        ]

        if len(reaction_deck) != len(account.reaction_deck):
            # 対象リアクションが実際に削除された場合のみ設定を永続化する
            self.config.update_account(account.account_id, reaction_deck=reaction_deck)

        return reaction_deck

    def _require_token(self) -> str:
        """現在ログイン中のアクセストークンを返し、未ログイン時は AuthRequiredError を送出する。"""
        token = self.current_token

        if not token:
            raise AuthRequiredError()

        return token

    async def aclose(self) -> None:
        """ストリーミング、HTTP クライアント、内部生成した SQLite DB を順に解放する。"""
        await self.stop_streaming()
        await self.api.aclose()

        if self._owns_db and self._db is not None:
            self._db.close()
