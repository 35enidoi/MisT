"""UI-independent domain models and defensive API payload parsers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

from mist.model.errors import InvalidInstanceError

DEFAULT_INSTANCE = "misskey.io"
DEFAULT_LANG = "ja"
CORE_CONFIG_VERSION = 1


def normalize_instance(raw: str) -> str:
    """Normalize an instance URL or host string into a clean host[:port] value."""
    cleaned = raw.strip()
    if not cleaned:
        raise InvalidInstanceError(raw)

    parsed = urlparse(cleaned if "://" in cleaned else f"https://{cleaned}")
    host = parsed.netloc.strip().lower()
    if not host or any(ch.isspace() for ch in host) or "/" in host:
        raise InvalidInstanceError(raw)
    if parsed.path not in ("", "/"):
        raise InvalidInstanceError(raw)
    return host


class TimelineType(StrEnum):
    """Supported Misskey timeline channels."""

    HOME = "HTL"
    LOCAL = "LTL"
    HYBRID = "STL"
    GLOBAL = "GTL"

    @property
    def requires_auth(self) -> bool:
        return self in (TimelineType.HOME, TimelineType.HYBRID)


class Visibility(StrEnum):
    """Misskey note visibility scopes."""

    PUBLIC = "public"
    HOME = "home"
    FOLLOWERS = "followers"
    SPECIFIED = "specified"

    @classmethod
    def parse(cls, value: Any) -> Visibility:
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        return cls.PUBLIC


class NotificationType(StrEnum):
    """Misskey notification categories."""

    FOLLOW = "follow"
    MENTION = "mention"
    REPLY = "reply"
    QUOTE = "quote"
    RENOTE = "renote"
    REACTION = "reaction"
    OTHER = "other"

    @classmethod
    def parse(cls, value: Any) -> NotificationType:
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        return cls.OTHER


class StorageMode(StrEnum):
    """Supported backing storage modes for local SQLite stores."""

    SQLITE_MEMORY = "sqlite_memory"
    SQLITE_FILE = "sqlite_file"

    @classmethod
    def parse(cls, value: Any) -> StorageMode:
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        return cls.SQLITE_MEMORY


@dataclass(slots=True)
class AccountConfig:
    """Persisted credentials and preferences for one Misskey account."""

    account_id: str
    instance: str
    token: str
    name: str | None = None
    username: str | None = None
    reaction_deck: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        user_part = self.name or self.username or self.account_id[:8]
        return f"{user_part}@{self.instance}"


@dataclass(slots=True)
class CoreConfig:
    """Frontend-independent application configuration."""

    version: int = CORE_CONFIG_VERSION
    lang: str = DEFAULT_LANG
    storage_mode: StorageMode = StorageMode.SQLITE_MEMORY
    default_account_id: str | None = None
    accounts: list[AccountConfig] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class InstanceMeta:
    """Metadata returned by Misskey /api/meta."""

    instance: str
    name: str | None = None
    version: str | None = None
    description: str | None = None
    icon_url: str | None = None
    theme_color: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> InstanceMeta:
        return cls(
            instance=instance,
            name=_opt_str(data.get("name")),
            version=_opt_str(data.get("version")),
            description=_opt_str(data.get("description")),
            icon_url=_opt_str(data.get("iconUrl")),
            theme_color=_opt_str(data.get("themeColor")),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class Emoji:
    """Custom emoji entry returned by /api/emojis."""

    name: str
    instance: str
    category: str | None = None
    aliases: tuple[str, ...] = ()
    url: str | None = None

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> Emoji:
        raw_aliases = data.get("aliases")
        aliases = (
            tuple(str(a) for a in raw_aliases if isinstance(a, str))
            if isinstance(raw_aliases, list)
            else ()
        )
        return cls(
            name=str(data.get("name", "")),
            instance=instance,
            category=_opt_str(data.get("category")),
            aliases=aliases,
            url=_opt_str(data.get("url")),
        )


@dataclass(frozen=True, slots=True)
class BadgeRole:
    """Role badge attached to a Misskey user."""

    name: str
    icon_url: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BadgeRole:
        return cls(
            name=str(data.get("name", "")),
            icon_url=_opt_str(data.get("iconUrl")),
        )


@dataclass(frozen=True, slots=True)
class User:
    """Misskey user domain model."""

    id: str
    username: str
    name: str | None = None
    host: str | None = None
    is_bot: bool = False
    is_cat: bool = False
    avatar_url: str | None = None
    badge_roles: tuple[BadgeRole, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def display_name(self) -> str:
        return self.name if self.name else self.username

    def acct(self, local_instance: str) -> str:
        host = self.host if self.host else local_instance
        return f"@{self.username}@{host}"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> User:
        raw_roles = data.get("badgeRoles")
        roles: list[BadgeRole] = []
        if isinstance(raw_roles, list):
            for item in raw_roles:
                if isinstance(item, Mapping):
                    roles.append(BadgeRole.from_dict(item))
        return cls(
            id=str(data.get("id", "")),
            username=str(data.get("username", "unknown")),
            name=_opt_str(data.get("name")),
            host=_opt_str(data.get("host")),
            is_bot=bool(data.get("isBot", False)),
            is_cat=bool(data.get("isCat", False)),
            avatar_url=_opt_str(data.get("avatarUrl")),
            badge_roles=tuple(roles),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class FileAttachment:
    """File attached to a note."""

    id: str
    name: str
    type: str = ""
    url: str | None = None
    is_sensitive: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FileAttachment:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            type=str(data.get("type", "")),
            url=_opt_str(data.get("url")),
            is_sensitive=bool(data.get("isSensitive", False)),
        )


@dataclass(frozen=True, slots=True)
class Note:
    """Misskey note domain model."""

    id: str
    instance: str
    created_at: str
    user: User
    text: str | None = None
    cw: str | None = None
    visibility: Visibility = Visibility.PUBLIC
    reply_id: str | None = None
    renote_id: str | None = None
    reply: Note | None = None
    renote: Note | None = None
    files: tuple[FileAttachment, ...] = ()
    reactions: dict[str, int] = field(default_factory=dict)
    my_reaction: str | None = None
    renote_count: int = 0
    replies_count: int = 0
    url: str | None = None
    uri: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def is_pure_renote(self) -> bool:
        return self.renote_id is not None and self.text is None and not self.files

    @property
    def is_quote(self) -> bool:
        return self.renote_id is not None and (self.text is not None or bool(self.files))

    @property
    def is_reply(self) -> bool:
        return self.reply_id is not None

    @classmethod
    def from_dict(
        cls,
        instance: str,
        data: Mapping[str, Any],
        *,
        _depth: int = 0,
    ) -> Note:
        raw_user = data.get("user")
        user = (
            User.from_dict(raw_user)
            if isinstance(raw_user, Mapping)
            else User(id=str(data.get("userId", "")), username="unknown")
        )

        raw_files = data.get("files")
        files: list[FileAttachment] = []
        if isinstance(raw_files, list):
            for item in raw_files:
                if isinstance(item, Mapping):
                    files.append(FileAttachment.from_dict(item))

        raw_reactions = data.get("reactions")
        reactions: dict[str, int] = {}
        if isinstance(raw_reactions, Mapping):
            for key, val in raw_reactions.items():
                if isinstance(key, str) and isinstance(val, int):
                    reactions[key] = val

        reply_note: Note | None = None
        renote_note: Note | None = None
        if _depth < 3:
            raw_reply = data.get("reply")
            if isinstance(raw_reply, Mapping) and raw_reply.get("id"):
                reply_note = cls.from_dict(instance, raw_reply, _depth=_depth + 1)
            raw_renote = data.get("renote")
            if isinstance(raw_renote, Mapping) and raw_renote.get("id"):
                renote_note = cls.from_dict(instance, raw_renote, _depth=_depth + 1)

        return cls(
            id=str(data.get("id", "")),
            instance=instance,
            created_at=str(data.get("createdAt", "")),
            user=user,
            text=_opt_str(data.get("text")),
            cw=_opt_str(data.get("cw")),
            visibility=Visibility.parse(data.get("visibility")),
            reply_id=_opt_str(data.get("replyId")),
            renote_id=_opt_str(data.get("renoteId")),
            reply=reply_note,
            renote=renote_note,
            files=tuple(files),
            reactions=reactions,
            my_reaction=_opt_str(data.get("myReaction")),
            renote_count=_opt_int(data.get("renoteCount")),
            replies_count=_opt_int(data.get("repliesCount")),
            url=_opt_str(data.get("url")),
            uri=_opt_str(data.get("uri")),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class Notification:
    """Misskey notification domain model."""

    id: str
    instance: str
    created_at: str
    type: NotificationType
    raw_type: str
    user: User | None = None
    note: Note | None = None
    reaction: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> Notification:
        raw_type = str(data.get("type", ""))
        raw_user = data.get("user")
        user = User.from_dict(raw_user) if isinstance(raw_user, Mapping) else None
        raw_note = data.get("note")
        note = (
            Note.from_dict(instance, raw_note)
            if isinstance(raw_note, Mapping) and raw_note.get("id")
            else None
        )
        return cls(
            id=str(data.get("id", "")),
            instance=instance,
            created_at=str(data.get("createdAt", "")),
            type=NotificationType.parse(raw_type),
            raw_type=raw_type,
            user=user,
            note=note,
            reaction=_opt_str(data.get("reaction")),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class NoteDraft:
    """Misskey server-side note draft returned by /api/notes/drafts/*."""

    id: str
    instance: str
    created_at: str
    text: str | None = None
    cw: str | None = None
    visibility: Visibility = Visibility.PUBLIC
    visible_user_ids: tuple[str, ...] = ()
    reply_id: str | None = None
    renote_id: str | None = None
    reply: Note | None = None
    renote: Note | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> NoteDraft:
        raw_visible_ids = data.get("visibleUserIds")
        visible_ids = (
            tuple(str(uid) for uid in raw_visible_ids if isinstance(uid, str) and uid)
            if isinstance(raw_visible_ids, list)
            else ()
        )
        raw_reply = data.get("reply")
        reply_note = (
            Note.from_dict(instance, raw_reply)
            if isinstance(raw_reply, Mapping) and raw_reply.get("id")
            else None
        )
        raw_renote = data.get("renote")
        renote_note = (
            Note.from_dict(instance, raw_renote)
            if isinstance(raw_renote, Mapping) and raw_renote.get("id")
            else None
        )
        return cls(
            id=str(data.get("id", "")),
            instance=instance,
            created_at=str(data.get("createdAt", "")),
            text=_opt_str(data.get("text")),
            cw=_opt_str(data.get("cw")),
            visibility=Visibility.parse(data.get("visibility")),
            visible_user_ids=visible_ids,
            reply_id=_opt_str(data.get("replyId")),
            renote_id=_opt_str(data.get("renoteId")),
            reply=reply_note,
            renote=renote_note,
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class MiAuthSession:
    """Represents a pending MiAuth authentication session."""

    session_id: str
    instance: str
    url: str


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _opt_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    return default
