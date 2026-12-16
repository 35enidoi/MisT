"""UI 非依存のドメインモデル定義および防御的な API ペイロードパーサ。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Optional
from urllib.parse import urlparse

from mist.model.errors import InvalidInstanceError

DEFAULT_INSTANCE = "misskey.io"
DEFAULT_LANG = "ja"
CORE_CONFIG_VERSION = 1


def normalize_instance(raw: str) -> str:
    """インスタンスの URL またはホスト文字列を正規化し、小文字の `host[:port]` 形式で返す。

    Args:
        raw: ユーザー入力や設定値から受け取ったインスタンス文字列。

    Returns:
        正規化済みのホスト文字列（例: `misskey.io`）。

    Raises:
        InvalidInstanceError: 空文字列、空白・不正文字を含むホスト、または余分なパスを含む場合。
    """
    cleaned_input = raw.strip()

    if not cleaned_input:
        raise InvalidInstanceError(raw)

    parsed_url = urlparse(cleaned_input if "://" in cleaned_input else f"https://{cleaned_input}")
    host = parsed_url.netloc.strip().lower()

    if not host or any(char.isspace() for char in host) or "/" in host:
        # ホスト部が空、空白文字を含む、またはスラッシュが混入している場合は不正なインスタンスとみなす
        raise InvalidInstanceError(raw)

    if parsed_url.path not in ("", "/"):
        # インスタンス指定に末尾スラッシュ以外のパス要素が含まれている場合は不正とみなす
        raise InvalidInstanceError(raw)

    return host


class TimelineType(StrEnum):
    """対応している Misskey タイムライン種別。"""

    HOME = "HTL"
    LOCAL = "LTL"
    HYBRID = "STL"
    GLOBAL = "GTL"

    @property
    def requires_auth(self) -> bool:
        """このタイムラインの取得にログイン認証が必要かどうかを返す。"""
        return self in (TimelineType.HOME, TimelineType.HYBRID)


class Visibility(StrEnum):
    """Misskey ノートの公開範囲。"""

    PUBLIC = "public"
    HOME = "home"
    FOLLOWERS = "followers"
    SPECIFIED = "specified"

    @classmethod
    def parse(cls, value: Any) -> Visibility:
        """任意の値から `Visibility` を安全に解析する。未知または不正な値の場合は `PUBLIC` を返す。"""
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                # 未知の公開範囲文字列が渡された場合は既定値へフォールバックする
                pass

        return cls.PUBLIC


class NotificationType(StrEnum):
    """Misskey 通知の種別カテゴリ。"""

    FOLLOW = "follow"
    MENTION = "mention"
    REPLY = "reply"
    QUOTE = "quote"
    RENOTE = "renote"
    REACTION = "reaction"
    OTHER = "other"

    @classmethod
    def parse(cls, value: Any) -> NotificationType:
        """任意の値から `NotificationType` を安全に解析する。未対応の種別は `OTHER` を返す。"""
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                # アプリ未対応の通知種別は OTHER として安全に取り込む
                pass

        return cls.OTHER


class StorageMode(StrEnum):
    """ローカル SQLite ストアの永続化ストレージモード。"""

    SQLITE_MEMORY = "sqlite_memory"
    SQLITE_FILE = "sqlite_file"

    @classmethod
    def parse(cls, value: Any) -> StorageMode:
        """任意の値から `StorageMode` を安全に解析する。不正な値の場合は `SQLITE_MEMORY` を返す。"""
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                # 未定義のストレージモード文字列はインメモリモードへフォールバックする
                pass

        return cls.SQLITE_MEMORY


@dataclass(slots=True)
class AccountConfig:
    """1 つの Misskey アカウントに関する永続化済みの認証情報および個人設定。"""

    account_id: str
    instance: str
    token: str
    name: Optional[str] = None
    username: Optional[str] = None
    reaction_deck: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        """UI 表示向けのアカウント識別ラベル（`<表示名>@<インスタンス>`）を返す。"""
        user_part = self.name or self.username or self.account_id[:8]
        return f"{user_part}@{self.instance}"


@dataclass(slots=True)
class CoreConfig:
    """フロントエンド非依存のアプリケーション基本設定。"""

    version: int = CORE_CONFIG_VERSION
    lang: str = DEFAULT_LANG
    storage_mode: StorageMode = StorageMode.SQLITE_MEMORY
    default_account_id: Optional[str] = None
    accounts: list[AccountConfig] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class InstanceMeta:
    """Misskey `/api/meta` から取得するインスタンスメタデータ。"""

    instance: str
    name: Optional[str] = None
    version: Optional[str] = None
    description: Optional[str] = None
    icon_url: Optional[str] = None
    theme_color: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> InstanceMeta:
        """API レスポンス辞書から `InstanceMeta` を生成する。"""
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
    """Misskey `/api/emojis` から取得するカスタム絵文字エントリ。"""

    name: str
    instance: str
    category: Optional[str] = None
    aliases: tuple[str, ...] = ()
    url: Optional[str] = None

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> Emoji:
        """API レスポンス辞書から `Emoji` を生成する。"""
        raw_aliases = data.get("aliases")

        # 文字列のエイリアスのみを抽出してタプルへ正規化する
        aliases = (
            tuple(str(alias) for alias in raw_aliases if isinstance(alias, str))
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
    """Misskey ユーザーに付与されているバッジロール情報。"""

    name: str
    icon_url: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BadgeRole:
        """API レスポンス辞書から `BadgeRole` を生成する。"""
        return cls(
            name=str(data.get("name", "")),
            icon_url=_opt_str(data.get("iconUrl")),
        )


@dataclass(frozen=True, slots=True)
class User:
    """Misskey ユーザーのドメインモデル。"""

    id: str
    username: str
    name: Optional[str] = None
    host: Optional[str] = None
    is_bot: bool = False
    is_cat: bool = False
    avatar_url: Optional[str] = None
    badge_roles: tuple[BadgeRole, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def display_name(self) -> str:
        """表示名（未設定の場合はユーザー名）を返す。"""
        return self.name if self.name else self.username

    def acct(self, local_instance: str) -> str:
        """`@username@host` 形式のアカウント識別子を返す（ローカルユーザーは `local_instance` で補完）。"""
        host = self.host if self.host else local_instance
        return f"@{self.username}@{host}"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> User:
        """API レスポンス辞書から `User` を防御的に生成する。"""
        raw_roles = data.get("badgeRoles")
        badge_roles: list[BadgeRole] = []

        if isinstance(raw_roles, list):
            for raw_role in raw_roles:
                if isinstance(raw_role, Mapping):
                    badge_roles.append(BadgeRole.from_dict(raw_role))

        return cls(
            id=str(data.get("id", "")),
            username=str(data.get("username", "unknown")),
            name=_opt_str(data.get("name")),
            host=_opt_str(data.get("host")),
            is_bot=bool(data.get("isBot", False)),
            is_cat=bool(data.get("isCat", False)),
            avatar_url=_opt_str(data.get("avatarUrl")),
            badge_roles=tuple(badge_roles),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class FileAttachment:
    """ノートに添付されたファイル情報。"""

    id: str
    name: str
    type: str = ""
    url: Optional[str] = None
    is_sensitive: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FileAttachment:
        """API レスポンス辞書から `FileAttachment` を生成する。"""
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            type=str(data.get("type", "")),
            url=_opt_str(data.get("url")),
            is_sensitive=bool(data.get("isSensitive", False)),
        )


@dataclass(frozen=True, slots=True)
class Note:
    """Misskey ノートのドメインモデル。"""

    id: str
    instance: str
    created_at: str
    user: User
    text: Optional[str] = None
    cw: Optional[str] = None
    visibility: Visibility = Visibility.PUBLIC
    reply_id: Optional[str] = None
    renote_id: Optional[str] = None
    reply: Optional[Note] = None
    renote: Optional[Note] = None
    files: tuple[FileAttachment, ...] = ()
    reactions: dict[str, int] = field(default_factory=dict)
    my_reaction: Optional[str] = None
    renote_count: int = 0
    replies_count: int = 0
    url: Optional[str] = None
    uri: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def is_pure_renote(self) -> bool:
        """本文も添付ファイルも持たない純粋なリノートであるかを返す。"""
        return self.renote_id is not None and self.text is None and not self.files

    @property
    def is_quote(self) -> bool:
        """本文または添付ファイル付きの引用リノートであるかを返す。"""
        return self.renote_id is not None and (self.text is not None or bool(self.files))

    @property
    def is_reply(self) -> bool:
        """他ノートへの返信であるかを返す。"""
        return self.reply_id is not None

    @classmethod
    def from_dict(
        cls,
        instance: str,
        data: Mapping[str, Any],
        *,
        _depth: int = 0,
    ) -> Note:
        """API レスポンス辞書から `Note` を防御的に生成する。

        Args:
            instance: ノート取得元のインスタンスホスト名。
            data: Misskey API から返却されたノート辞書。
            _depth: 返信・リノートのネスト再帰深度（上限 3 未満まで展開）。
        """
        raw_user = data.get("user")

        if isinstance(raw_user, Mapping):
            user = User.from_dict(raw_user)
        else:
            # ユーザーオブジェクトが欠落している場合でも落ちないようフォールバックを生成する
            user = User(id=str(data.get("userId", "")), username="unknown")

        raw_files = data.get("files")
        attachments: list[FileAttachment] = []

        if isinstance(raw_files, list):
            for raw_file in raw_files:
                if isinstance(raw_file, Mapping):
                    attachments.append(FileAttachment.from_dict(raw_file))

        raw_reactions = data.get("reactions")
        reactions: dict[str, int] = {}

        if isinstance(raw_reactions, Mapping):
            for reaction_name, count in raw_reactions.items():
                if isinstance(reaction_name, str) and isinstance(count, int):
                    reactions[reaction_name] = count

        reply_note: Optional[Note] = None
        renote_note: Optional[Note] = None

        if _depth < 3:
            # 深いネストや循環的なペイロードでの再帰爆発を防ぐため深さ 3 未満のみ子ノートを展開する
            raw_reply = data.get("reply")

            if isinstance(raw_reply, Mapping) and raw_reply.get("id"):
                # 有効な ID を持つ返信先ノートが存在する場合のみ再帰的に構築する
                reply_note = cls.from_dict(instance, raw_reply, _depth=_depth + 1)

            raw_renote = data.get("renote")

            if isinstance(raw_renote, Mapping) and raw_renote.get("id"):
                # 有効な ID を持つリノート元ノートが存在する場合のみ再帰的に構築する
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
            files=tuple(attachments),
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
    """Misskey 通知のドメインモデル。"""

    id: str
    instance: str
    created_at: str
    type: NotificationType
    raw_type: str
    user: Optional[User] = None
    note: Optional[Note] = None
    reaction: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> Notification:
        """API レスポンス辞書から `Notification` を防御的に生成する。"""
        raw_type = str(data.get("type", ""))
        raw_user = data.get("user")
        raw_note = data.get("note")

        user = User.from_dict(raw_user) if isinstance(raw_user, Mapping) else None

        if isinstance(raw_note, Mapping) and raw_note.get("id"):
            # 通知に関連付けられたノートが有効な ID を持つ場合のみドメインモデルへ変換する
            note: Optional[Note] = Note.from_dict(instance, raw_note)
        else:
            note = None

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
    """Misskey `/api/notes/drafts/*` から取得するサーバー側下書きモデル。"""

    id: str
    instance: str
    created_at: str
    text: Optional[str] = None
    cw: Optional[str] = None
    visibility: Visibility = Visibility.PUBLIC
    visible_user_ids: tuple[str, ...] = ()
    reply_id: Optional[str] = None
    renote_id: Optional[str] = None
    reply: Optional[Note] = None
    renote: Optional[Note] = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, instance: str, data: Mapping[str, Any]) -> NoteDraft:
        """API レスポンス辞書から `NoteDraft` を防御的に生成する。"""
        raw_visible_ids = data.get("visibleUserIds")

        if isinstance(raw_visible_ids, list):
            # ダイレクト投稿の宛先ユーザー ID から空でない文字列のみを抽出する
            visible_user_ids = tuple(
                str(user_id) for user_id in raw_visible_ids if isinstance(user_id, str) and user_id
            )
        else:
            visible_user_ids = ()

        raw_reply = data.get("reply")

        if isinstance(raw_reply, Mapping) and raw_reply.get("id"):
            # 下書きに紐づく返信先ノートが有効な ID を持つ場合のみ構築する
            reply_note: Optional[Note] = Note.from_dict(instance, raw_reply)
        else:
            reply_note = None

        raw_renote = data.get("renote")

        if isinstance(raw_renote, Mapping) and raw_renote.get("id"):
            # 下書きに紐づくリノート元ノートが有効な ID を持つ場合のみ構築する
            renote_note: Optional[Note] = Note.from_dict(instance, raw_renote)
        else:
            renote_note = None

        return cls(
            id=str(data.get("id", "")),
            instance=instance,
            created_at=str(data.get("createdAt", "")),
            text=_opt_str(data.get("text")),
            cw=_opt_str(data.get("cw")),
            visibility=Visibility.parse(data.get("visibility")),
            visible_user_ids=visible_user_ids,
            reply_id=_opt_str(data.get("replyId")),
            renote_id=_opt_str(data.get("renoteId")),
            reply=reply_note,
            renote=renote_note,
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True)
class MiAuthSession:
    """認可待機中の MiAuth 認証セッション情報。"""

    session_id: str
    instance: str
    url: str


def _opt_str(value: Any) -> Optional[str]:
    """値が `str` の場合はそのまま返し、それ以外は `None` を返す。"""
    return value if isinstance(value, str) else None


def _opt_int(value: Any, default: int = 0) -> int:
    """値が真偽値以外の `int` の場合はそのまま返し、それ以外は `default` を返す。"""
    if isinstance(value, bool):
        # Python では bool が int のサブクラスのため誤認を防いで既定値を返す
        return default

    if isinstance(value, int):
        return value

    return default
