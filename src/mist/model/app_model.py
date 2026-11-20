"""Application Model facade coordinating config, API client, stores, and session."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from mist.model.api import MisskeyApiClient
from mist.model.config import ConfigRepository
from mist.model.domain import (
    DEFAULT_INSTANCE,
    AccountConfig,
    InstanceMeta,
    MiAuthSession,
    Note,
    TimelineType,
    User,
    normalize_instance,
)
from mist.model.errors import ErrorCode, MistError
from mist.model.events import EventDispatcher
from mist.model.store import (
    EmojiStore,
    InMemoryEmojiStore,
    InMemoryNoteStore,
    InMemoryNotificationStore,
    NoteStore,
    NotificationStore,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SessionChangedEvent:
    """Emitted when active instance, logged-in account, or metadata changes."""

    reason: Literal[
        "instance_changed",
        "account_changed",
        "logged_out",
        "meta_updated",
        "icon_updated",
    ]
    instance: str
    account_id: str | None


class AppModel:
    """UI-independent root Model tying together repositories, API, and stores."""

    def __init__(
        self,
        *,
        config: ConfigRepository | None = None,
        api: MisskeyApiClient | None = None,
        note_store: NoteStore | None = None,
        emoji_store: EmojiStore | None = None,
        notification_store: NotificationStore | None = None,
    ) -> None:
        self.config = config if config is not None else ConfigRepository()
        self.api = api if api is not None else MisskeyApiClient()
        self.note_store: NoteStore = (
            note_store if note_store is not None else InMemoryNoteStore()
        )
        self.emoji_store: EmojiStore = (
            emoji_store if emoji_store is not None else InMemoryEmojiStore()
        )
        self.notification_store: NotificationStore = (
            notification_store
            if notification_store is not None
            else InMemoryNotificationStore(note_store=self.note_store)
        )
        self.session_events = EventDispatcher[SessionChangedEvent]()

        default_account = self.config.get_default_account()
        self._current_instance: str = (
            default_account.instance if default_account is not None else DEFAULT_INSTANCE
        )
        self._current_account_id: str | None = (
            default_account.account_id if default_account is not None else None
        )
        self._current_user: User | None = None
        self._current_meta: InstanceMeta | None = None
        self._current_icon_bytes: bytes | None = None

    @property
    def current_instance(self) -> str:
        return self._current_instance

    @property
    def current_account_id(self) -> str | None:
        return self._current_account_id

    @property
    def current_account(self) -> AccountConfig | None:
        if self._current_account_id is None:
            return None
        return self.config.get_account(self._current_account_id)

    @property
    def current_token(self) -> str | None:
        account = self.current_account
        return account.token if account is not None else None

    @property
    def current_user(self) -> User | None:
        return self._current_user

    @property
    def current_meta(self) -> InstanceMeta | None:
        return self._current_meta

    @property
    def current_icon_bytes(self) -> bytes | None:
        return self._current_icon_bytes

    @property
    def is_logged_in(self) -> bool:
        return self.current_account is not None

    async def initialize(self) -> None:
        """Best-effort startup verification for default account and instance metadata."""
        account = self.current_account
        if account is not None:
            try:
                user = await self.api.verify_token(account.instance, account.token)
                self._current_user = user
                if account.name != user.name or account.username != user.username:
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

    async def connect_instance(self, instance: str) -> InstanceMeta:
        """Connect to an instance in unauthenticated browse mode (LTL/GTL)."""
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
        return meta

    async def fetch_instance_meta(self) -> InstanceMeta:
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

    async def fetch_instance_icon(self) -> bytes | None:
        meta = self._current_meta
        if meta is None:
            meta = await self.fetch_instance_meta()
        if not meta.icon_url:
            self._current_icon_bytes = None
            return None
        data = await self.api.fetch_bytes(meta.icon_url)
        self._current_icon_bytes = data
        self.session_events.emit(
            SessionChangedEvent(
                reason="icon_updated",
                instance=self._current_instance,
                account_id=self._current_account_id,
            )
        )
        return data

    async def select_account(
        self,
        account_id: str,
        *,
        verify: bool = True,
    ) -> AccountConfig:
        account = self.config.get_account(account_id)
        if account is None:
            raise MistError(ErrorCode.NOT_FOUND, f"Account not found: {account_id}")

        user: User | None = None
        if verify:
            user = await self.api.verify_token(account.instance, account.token)
            if account.name != user.name or account.username != user.username:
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
            self._current_meta = None
            self._current_icon_bytes = None

        self.session_events.emit(
            SessionChangedEvent(
                reason="account_changed",
                instance=self._current_instance,
                account_id=self._current_account_id,
            )
        )
        return account

    def logout(self) -> None:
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

    async def register_account_with_token(
        self,
        instance: str,
        token: str,
        *,
        activate: bool = True,
    ) -> AccountConfig:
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
        return account

    def start_miauth(self, instance: str | None = None) -> MiAuthSession:
        target = instance if instance is not None else self._current_instance
        return self.api.create_miauth_session(target)

    async def complete_miauth(
        self,
        session: MiAuthSession,
        *,
        activate: bool = True,
    ) -> AccountConfig:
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
        return account

    def remove_account(self, account_id: str) -> None:
        if self._current_account_id == account_id:
            self.logout()
        self.config.remove_account(account_id)

    async def fetch_timeline(
        self,
        timeline: TimelineType,
        *,
        limit: int = 30,
        until_id: str | None = None,
    ) -> list[Note]:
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
        return self.note_store.get_timeline_notes(self._current_instance, timeline)

    async def aclose(self) -> None:
        await self.api.aclose()
