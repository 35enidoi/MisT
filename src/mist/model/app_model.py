"""Application Model facade coordinating config, API client, stores, and session."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from mist.model.api import MisskeyApiClient
from mist.model.config import ConfigRepository
from mist.model.domain import (
    DEFAULT_INSTANCE,
    AccountConfig,
    Emoji,
    InstanceMeta,
    MiAuthSession,
    Note,
    NoteDraft,
    Notification,
    TimelineType,
    User,
    Visibility,
    normalize_instance,
)
from mist.model.errors import AuthRequiredError, ErrorCode, MistError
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


_SHORTCODE_RE = re.compile(r"^[a-zA-Z0-9_+-]+(?:@[a-zA-Z0-9.-]+)?$")


def format_reaction_value(raw: str) -> str:
    """Ensure custom emoji names are wrapped in `:name:` while leaving Unicode emojis untouched."""
    cleaned = raw.strip()
    if not cleaned:
        raise MistError(ErrorCode.VALIDATION_ERROR, "Reaction must not be empty")
    if cleaned.startswith(":") and cleaned.endswith(":") and len(cleaned) > 2:
        return cleaned
    if _SHORTCODE_RE.match(cleaned):
        return f":{cleaned}:"
    return cleaned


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

    async def fetch_note(self, note_id: str) -> Note:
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
        text: str | None = None,
        cw: str | None = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Sequence[str] | None = None,
        reply_id: str | None = None,
        renote_id: str | None = None,
    ) -> Note:
        token = self._require_token()
        created = await self.api.create_note(
            self._current_instance,
            token=token,
            text=text,
            cw=cw,
            visibility=visibility,
            visible_user_ids=visible_user_ids,
            reply_id=reply_id,
            renote_id=renote_id,
        )
        self.note_store.upsert_note(created)
        return created

    async def list_drafts(self, *, limit: int = 30) -> list[NoteDraft]:
        token = self._require_token()
        drafts = await self.api.list_drafts(
            self._current_instance,
            token=token,
            limit=limit,
        )
        embedded_notes = [
            sub
            for draft in drafts
            for sub in (draft.reply, draft.renote)
            if sub is not None
        ]
        if embedded_notes:
            self.note_store.upsert_notes(embedded_notes)
        return drafts

    async def save_draft(
        self,
        *,
        draft_id: str | None = None,
        text: str | None = None,
        cw: str | None = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Sequence[str] | None = None,
        reply_id: str | None = None,
        renote_id: str | None = None,
    ) -> NoteDraft:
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
        token = self._require_token()
        await self.api.delete_draft(self._current_instance, draft_id, token=token)

    async def search_users(self, query: str, *, limit: int = 20) -> list[User]:
        return await self.api.search_users(
            self._current_instance,
            query,
            token=self.current_token,
            limit=limit,
        )

    async def resolve_users(self, user_ids: Sequence[str]) -> list[User]:
        unique_ids = list(dict.fromkeys(uid for uid in user_ids if uid))
        if not unique_ids:
            return []
        try:
            users = await self.api.get_users_by_ids(
                self._current_instance,
                unique_ids,
                token=self.current_token,
            )
        except MistError as exc:
            logger.warning("Failed to resolve visibleUserIds %s: %s", unique_ids, exc)
            users = []
        by_id = {u.id: u for u in users}
        return [
            by_id.get(uid, User(id=uid, username=uid))
            for uid in unique_ids
        ]

    async def renote(self, note_id: str) -> Note:
        return await self.create_note(renote_id=note_id)

    async def react_to_note(self, note_id: str, reaction: str) -> Note | None:
        token = self._require_token()
        formatted = format_reaction_value(reaction)
        await self.api.create_reaction(
            self._current_instance,
            note_id,
            formatted,
            token=token,
        )
        existing = self.note_store.get_note(self._current_instance, note_id)
        if existing is not None:
            updated_reactions = dict(existing.reactions)
            updated_reactions[formatted] = updated_reactions.get(formatted, 0) + 1
            return self.note_store.update_note_reactions(
                self._current_instance,
                note_id,
                updated_reactions,
                my_reaction=formatted,
                update_my_reaction=True,
            )
        return None

    async def fetch_emojis(self) -> list[Emoji]:
        emojis = await self.api.get_emojis(self._current_instance)
        self.emoji_store.set_emojis(self._current_instance, emojis)
        return self.emoji_store.get_emojis(self._current_instance)

    async def fetch_notifications(
        self,
        *,
        limit: int = 50,
        until_id: str | None = None,
    ) -> list[Notification]:
        token = self._require_token()
        items = await self.api.get_notifications(
            self._current_instance,
            token=token,
            limit=limit,
            until_id=until_id,
        )
        self.notification_store.set_notifications(
            self._current_instance,
            items,
            append=until_id is not None,
        )
        return self.notification_store.get_notifications(self._current_instance)

    def add_reaction_to_deck(self, reaction: str) -> list[str]:
        account = self.current_account
        if account is None:
            raise AuthRequiredError("Managing reaction deck requires authentication")
        formatted = format_reaction_value(reaction)
        deck = list(account.reaction_deck)
        if formatted not in deck:
            deck.append(formatted)
            self.config.update_account(account.account_id, reaction_deck=deck)
        return deck

    def remove_reaction_from_deck(self, reaction: str) -> list[str]:
        account = self.current_account
        if account is None:
            raise AuthRequiredError("Managing reaction deck requires authentication")
        deck = [item for item in account.reaction_deck if item != reaction]
        if len(deck) != len(account.reaction_deck):
            self.config.update_account(account.account_id, reaction_deck=deck)
        return deck

    def _require_token(self) -> str:
        token = self.current_token
        if not token:
            raise AuthRequiredError()
        return token

    async def aclose(self) -> None:
        await self.api.aclose()
