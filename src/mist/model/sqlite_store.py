"""リレーショナル列と JSON ペイロードを組み合わせた SQLite バックエンドの Store 実装群。

`:memory:`（既定）およびディスク永続化 SQLite データベース（WAL モード）の双方に対応し、
`NoteStore`・`EmojiStore`・`NotificationStore` の各プロトコルを厳密に実装することで、
ViewModel 層や View 層からストレージ内部実装を完全に隠蔽する。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

from mist.model.domain import (
    BadgeRole,
    Emoji,
    FileAttachment,
    Note,
    Notification,
    NotificationType,
    TimelineType,
    User,
    Visibility,
)
from mist.model.events import EventDispatcher
from mist.model.store import (
    EmojisUpdatedEvent,
    NotesDeletedEvent,
    NoteStore,
    NotesUpsertedEvent,
    NotificationsUpdatedEvent,
    StoreEvent,
    TimelineUpdatedEvent,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_ALIAS_SEP = "\x1f"
DEFAULT_MEMORY_MAX_TIMELINE_ENTRIES = 500
DEFAULT_MEMORY_MAX_NOTIFICATIONS = 500
_GC_PRUNE_INTERVAL = 50
_UNSET: Any = object()

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS notes (
    instance TEXT NOT NULL,
    note_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    user_id TEXT NOT NULL,
    username TEXT NOT NULL,
    renote_id TEXT,
    reply_id TEXT,
    visibility TEXT NOT NULL,
    reactions_json TEXT NOT NULL,
    my_reaction TEXT,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (instance, note_id)
);
CREATE INDEX IF NOT EXISTS idx_notes_instance_created
    ON notes (instance, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notes_instance_user
    ON notes (instance, user_id);

CREATE TABLE IF NOT EXISTS timeline_entries (
    instance TEXT NOT NULL,
    timeline TEXT NOT NULL,
    note_id TEXT NOT NULL,
    position REAL NOT NULL,
    PRIMARY KEY (instance, timeline, note_id)
);
CREATE INDEX IF NOT EXISTS idx_timeline_entries_order
    ON timeline_entries (instance, timeline, position ASC);

CREATE TABLE IF NOT EXISTS emojis (
    instance TEXT NOT NULL,
    name TEXT NOT NULL,
    name_lower TEXT NOT NULL,
    category TEXT,
    category_lower TEXT,
    aliases_json TEXT NOT NULL,
    aliases_lower TEXT NOT NULL,
    url TEXT,
    sort_order INTEGER NOT NULL,
    PRIMARY KEY (instance, name)
);
CREATE INDEX IF NOT EXISTS idx_emojis_instance_name_lower
    ON emojis (instance, name_lower);
CREATE INDEX IF NOT EXISTS idx_emojis_instance_order
    ON emojis (instance, sort_order ASC);

CREATE TABLE IF NOT EXISTS notifications (
    instance TEXT NOT NULL,
    notification_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    type TEXT NOT NULL,
    raw_type TEXT NOT NULL,
    note_id TEXT,
    reaction TEXT,
    position REAL NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (instance, notification_id)
);
CREATE INDEX IF NOT EXISTS idx_notifications_instance_order
    ON notifications (instance, position ASC);
CREATE INDEX IF NOT EXISTS idx_notifications_instance_type
    ON notifications (instance, type, position ASC);
"""


def _prefix_upper_bound(prefix: str) -> Optional[str]:
    """B-tree インデックスによる前方一致範囲検索（`>= prefix AND < upper`）用の排他的上限文字列を算出する。

    Args:
        prefix: 前方一致検索の対象プレフィックス文字列。

    Returns:
        末尾文字のコードポイントを 1 進めた上限文字列。空文字または上限超過時は `None`。
    """
    if not prefix:
        return None

    last_code_point = ord(prefix[-1])

    if last_code_point >= 0x10FFFF:
        # Unicode の最大コードポイントに達しているため上限文字列を構築できない
        return None

    return f"{prefix[:-1]}{chr(last_code_point + 1)}"


def _serialize_user(user: User) -> dict[str, Any]:
    """`User` ドメインモデルを JSON 保存用の辞書へシリアライズする。"""
    payload: dict[str, Any] = {
        "id": user.id,
        "username": user.username,
        "name": user.name,
        "host": user.host,
        "is_bot": user.is_bot,
        "is_cat": user.is_cat,
        "avatar_url": user.avatar_url,
        "badge_roles": [
            {"name": role.name, "icon_url": role.icon_url}
            for role in user.badge_roles
        ],
    }

    if user.raw:
        payload["raw"] = user.raw

    return payload


def _deserialize_user(data: Mapping[str, Any]) -> User:
    """JSON 辞書から `User` ドメインモデルを復元する。"""
    raw_roles = data.get("badge_roles")
    badge_roles: list[BadgeRole] = []

    if isinstance(raw_roles, list):
        # バッジロール配列から辞書形式の要素だけを安全に取り出して復元する
        for raw_role in raw_roles:
            if isinstance(raw_role, Mapping):
                icon_url = raw_role.get("icon_url")
                badge_roles.append(
                    BadgeRole(
                        name=str(raw_role.get("name", "")),
                        icon_url=icon_url if isinstance(icon_url, str) else None,
                    )
                )

    raw_user_data = data.get("raw")

    return User(
        id=str(data.get("id", "")),
        username=str(data.get("username", "unknown")),
        name=data.get("name") if isinstance(data.get("name"), str) else None,
        host=data.get("host") if isinstance(data.get("host"), str) else None,
        is_bot=bool(data.get("is_bot", False)),
        is_cat=bool(data.get("is_cat", False)),
        avatar_url=data.get("avatar_url") if isinstance(data.get("avatar_url"), str) else None,
        badge_roles=tuple(badge_roles),
        raw=dict(raw_user_data) if isinstance(raw_user_data, Mapping) else {},
    )


def _serialize_files(files: tuple[FileAttachment, ...]) -> list[dict[str, Any]]:
    """添付ファイルのタプルを JSON 保存用の辞書リストへシリアライズする。"""
    return [
        {
            "id": attachment.id,
            "name": attachment.name,
            "type": attachment.type,
            "url": attachment.url,
            "is_sensitive": attachment.is_sensitive,
        }
        for attachment in files
    ]


def _deserialize_files(raw_files: Any) -> tuple[FileAttachment, ...]:
    """JSON 値から添付ファイルのタプルを復元する。"""
    if not isinstance(raw_files, list):
        return ()

    attachments: list[FileAttachment] = []

    for raw_file in raw_files:
        if isinstance(raw_file, Mapping):
            # 有効な辞書形式の添付ファイル情報のみを FileAttachment に変換する
            file_url = raw_file.get("url")
            attachments.append(
                FileAttachment(
                    id=str(raw_file.get("id", "")),
                    name=str(raw_file.get("name", "")),
                    type=str(raw_file.get("type", "")),
                    url=file_url if isinstance(file_url, str) else None,
                    is_sensitive=bool(raw_file.get("is_sensitive", False)),
                )
            )

    return tuple(attachments)


def _serialize_note_payload(note: Note) -> str:
    """`notes.payload_json` 列に格納するノートの付帯情報を JSON 文字列へシリアライズする。

    ネストされた `renote` / `reply` は別行として正規化保存されるため、`raw` からは除外して重複を防ぐ。
    """
    payload: dict[str, Any] = {
        "user": _serialize_user(note.user),
        "text": note.text,
        "cw": note.cw,
        "files": _serialize_files(note.files),
        "renote_count": note.renote_count,
        "replies_count": note.replies_count,
        "url": note.url,
        "uri": note.uri,
    }

    if note.raw:
        # renote / reply は notes テーブル上で個別に管理されるため raw から取り除く
        trimmed_raw = {
            field_key: field_value
            for field_key, field_value in note.raw.items()
            if field_key not in ("renote", "reply")
        }

        if trimmed_raw:
            payload["raw"] = trimmed_raw

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _serialize_note_full(note: Note, *, _depth: int = 0) -> dict[str, Any]:
    """通知のフォールバック保存向けに、ネストしたリノート・返信を含むノート全体を辞書へシリアライズする。

    循環参照や過度なネストを防ぐため、再帰深度は最大 3 階層までに制限する。
    """
    serialized_note: dict[str, Any] = {
        "id": note.id,
        "created_at": note.created_at,
        "user": _serialize_user(note.user),
        "text": note.text,
        "cw": note.cw,
        "visibility": note.visibility.value,
        "reply_id": note.reply_id,
        "renote_id": note.renote_id,
        "files": _serialize_files(note.files),
        "reactions": dict(note.reactions),
        "my_reaction": note.my_reaction,
        "renote_count": note.renote_count,
        "replies_count": note.replies_count,
        "url": note.url,
        "uri": note.uri,
    }

    if _depth < 3:
        # 最大 3 階層までネストされたリノートおよび返信先ノートを再帰的に含める
        if note.renote is not None:
            serialized_note["renote"] = _serialize_note_full(note.renote, _depth=_depth + 1)

        if note.reply is not None:
            serialized_note["reply"] = _serialize_note_full(note.reply, _depth=_depth + 1)

    return serialized_note


def _deserialize_note_full(
    instance: str,
    data: Mapping[str, Any],
    *,
    _depth: int = 0,
) -> Note:
    """フォールバック保存されたノート辞書から、ネストされたリノート・返信を含めて `Note` を復元する。"""
    raw_user = data.get("user")
    user = (
        _deserialize_user(raw_user)
        if isinstance(raw_user, Mapping)
        else User(id="", username="unknown")
    )

    raw_reactions = data.get("reactions")
    reactions: dict[str, int] = {}

    if isinstance(raw_reactions, Mapping):
        # bool は int のサブクラスであるため除外し、純粋な整数カウントのみを取り込む
        for reaction_name, reaction_count in raw_reactions.items():
            if (
                isinstance(reaction_name, str)
                and isinstance(reaction_count, int)
                and not isinstance(reaction_count, bool)
            ):
                reactions[reaction_name] = reaction_count

    renote: Optional[Note] = None
    reply: Optional[Note] = None

    if _depth < 3:
        # 最大 3 階層までネストされたリノートおよび返信先ノートを再帰的に復元する
        raw_renote = data.get("renote")

        if isinstance(raw_renote, Mapping):
            renote = _deserialize_note_full(instance, raw_renote, _depth=_depth + 1)

        raw_reply = data.get("reply")

        if isinstance(raw_reply, Mapping):
            reply = _deserialize_note_full(instance, raw_reply, _depth=_depth + 1)

    return Note(
        id=str(data.get("id", "")),
        instance=instance,
        created_at=str(data.get("created_at", "")),
        user=user,
        text=data.get("text") if isinstance(data.get("text"), str) else None,
        cw=data.get("cw") if isinstance(data.get("cw"), str) else None,
        visibility=Visibility.parse(data.get("visibility")),
        reply_id=data.get("reply_id") if isinstance(data.get("reply_id"), str) else None,
        renote_id=data.get("renote_id") if isinstance(data.get("renote_id"), str) else None,
        reply=reply,
        renote=renote,
        files=_deserialize_files(data.get("files")),
        reactions=reactions,
        my_reaction=data.get("my_reaction") if isinstance(data.get("my_reaction"), str) else None,
        renote_count=int(data.get("renote_count", 0) or 0),
        replies_count=int(data.get("replies_count", 0) or 0),
        url=data.get("url") if isinstance(data.get("url"), str) else None,
        uri=data.get("uri") if isinstance(data.get("uri"), str) else None,
    )


def _row_to_note(note_row: sqlite3.Row) -> Note:
    """`notes` テーブルの 1 行からベースとなる `Note`（ネスト未解決）を復元する。"""
    payload = json.loads(note_row["payload_json"])
    raw_reactions = json.loads(note_row["reactions_json"])
    reactions = {
        str(reaction_name): int(reaction_count)
        for reaction_name, reaction_count in raw_reactions.items()
        if isinstance(reaction_count, int) and not isinstance(reaction_count, bool)
    }

    raw_user = payload.get("user")
    user = (
        _deserialize_user(raw_user)
        if isinstance(raw_user, Mapping)
        else User(id=str(note_row["user_id"]), username=str(note_row["username"]))
    )

    raw_note_data = payload.get("raw")

    return Note(
        id=str(note_row["note_id"]),
        instance=str(note_row["instance"]),
        created_at=str(note_row["created_at"]),
        user=user,
        text=payload.get("text") if isinstance(payload.get("text"), str) else None,
        cw=payload.get("cw") if isinstance(payload.get("cw"), str) else None,
        visibility=Visibility.parse(note_row["visibility"]),
        reply_id=note_row["reply_id"],
        renote_id=note_row["renote_id"],
        files=_deserialize_files(payload.get("files")),
        reactions=reactions,
        my_reaction=note_row["my_reaction"],
        renote_count=int(payload.get("renote_count", 0) or 0),
        replies_count=int(payload.get("replies_count", 0) or 0),
        url=payload.get("url") if isinstance(payload.get("url"), str) else None,
        uri=payload.get("uri") if isinstance(payload.get("uri"), str) else None,
        raw=dict(raw_note_data) if isinstance(raw_note_data, Mapping) else {},
    )


class SqliteDatabase:
    """`:memory:` またはディスク上の SQLite DB ファイルを扱うスレッドセーフな接続ラッパー。"""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        """SQLite 接続を開き、必要に応じて親ディレクトリ作成とスキーマ初期化を行う。"""
        self._lock = threading.RLock()
        self._is_memory = str(db_path) == ":memory:"
        self._path: str | Path = ":memory:" if self._is_memory else Path(db_path)

        if not self._is_memory:
            # ファイル永続化モードでは保存先ディレクトリを事前作成してから接続する
            db_file_path = Path(self._path)
            db_file_path.parent.mkdir(parents=True, exist_ok=True)
            connection_target = str(db_file_path)
        else:
            connection_target = ":memory:"

        self._conn = sqlite3.connect(connection_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._closed = False

        self._initialize_schema()

    @property
    def is_memory(self) -> bool:
        """インメモリ DB モード（`:memory:`）かどうかを返す。"""
        return self._is_memory

    @property
    def path(self) -> str | Path:
        """接続先の DB パス（インメモリ時は `":memory:"`）を返す。"""
        return self._path

    @property
    def is_closed(self) -> bool:
        """DB 接続がクローズ済みかどうかを返す。"""
        return self._closed

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """排他ロック下でトランザクションを開始し、正常終了時にコミット、例外時にロールバックする。"""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """排他ロック下で読み取り専用の接続を提供する。"""
        with self._lock:
            yield self._conn

    def close(self) -> None:
        """開いている SQLite 接続を安全にクローズする。"""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def _initialize_schema(self) -> None:
        """PRAGMA 設定・テーブル作成・スキーマバージョン記録・POSIX 権限制限を行う。"""
        with self._lock:
            if not self._is_memory:
                # ファイル DB では並行読み書き性能と安全性を高めるため WAL モードを有効化する
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")

            self._conn.executescript(_SCHEMA_SQL)
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
            self._conn.commit()

            if not self._is_memory and os.name == "posix":
                # ディスク DB ファイルにはアカウントの投稿キャッシュ等が含まれるため所有者のみ参照可に制限する
                try:
                    os.chmod(Path(self._path), 0o600)
                except OSError:
                    logger.debug("Could not restrict permissions on %s", self._path)


class SqliteNoteStore:
    """`NoteStore` プロトコルを実装する SQLite バックエンドの集約ノートストア。"""

    def __init__(
        self,
        db: SqliteDatabase,
        *,
        max_timeline_entries: Optional[int] = _UNSET,
    ) -> None:
        """SQLite データベース接続とプルーニング上限を受け取ってノートストアを初期化する。

        `max_timeline_entries` が未指定の場合、インメモリ DB では既定上限（500 件）を適用し、
        ファイル DB では無制限（`None`）とする。
        """
        self._db = db

        if max_timeline_entries is _UNSET:
            # 明示指定がない場合はインメモリ DB のみ自動プルーニング上限を有効化する
            self._max_timeline_entries: Optional[int] = (
                DEFAULT_MEMORY_MAX_TIMELINE_ENTRIES if db.is_memory else None
            )
        else:
            # 明示指定時は下限を 1 件に丸め、None 指定時は無制限として扱う
            self._max_timeline_entries = (
                max(1, max_timeline_entries) if max_timeline_entries is not None else None
            )

        self._pruned_since_gc = 0
        self.events = EventDispatcher[StoreEvent]()

    @property
    def max_timeline_entries(self) -> Optional[int]:
        """1 タイムラインあたりの保持件数上限（無制限時は `None`）を返す。"""
        return self._max_timeline_entries

    def upsert_note(self, note: Note) -> None:
        """単一ノート（ネストしたリノート・返信先を含む）を保存または更新し、更新イベントを発火する。"""
        with self._db.transaction() as conn:
            upserted_note_ids = self._upsert_note_recursive(conn, note)

        if upserted_note_ids:
            self.events.emit(
                NotesUpsertedEvent(instance=note.instance, note_ids=tuple(upserted_note_ids))
            )

    def upsert_notes(self, notes: Sequence[Note]) -> None:
        """複数ノートを一括トランザクションで保存または更新し、インスタンスごとに更新イベントを発火する。"""
        if not notes:
            return

        upserted_ids_by_instance: dict[str, list[str]] = {}

        with self._db.transaction() as conn:
            for note in notes:
                upserted_note_ids = self._upsert_note_recursive(conn, note)

                if upserted_note_ids:
                    upserted_ids_by_instance.setdefault(note.instance, []).extend(upserted_note_ids)

        for target_instance, upserted_note_ids in upserted_ids_by_instance.items():
            self.events.emit(
                NotesUpsertedEvent(instance=target_instance, note_ids=tuple(upserted_note_ids))
            )

    def get_note(self, instance: str, note_id: str) -> Optional[Note]:
        """指定インスタンス・ノート ID のノートをネスト参照ごと解決して取得する。"""
        with self._db.read() as conn:
            note_row = conn.execute(
                """
                SELECT instance, note_id, created_at, user_id, username,
                       renote_id, reply_id, visibility, reactions_json,
                       my_reaction, payload_json
                FROM notes
                WHERE instance = ? AND note_id = ?
                """,
                (instance, note_id),
            ).fetchone()

            if note_row is None:
                return None

            base_note = _row_to_note(note_row)

            return self._resolve_notes_batch(conn, instance, [base_note])[0]

    def set_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        notes: Sequence[Note],
        *,
        append: bool = False,
    ) -> list[str]:
        """指定タイムラインのノート一覧を置換または末尾追記し、確定後のノート ID 順を返す。"""
        upserted_by_instance: dict[str, list[str]] = {}
        added_ids: list[str] = []

        with self._db.transaction() as conn:
            for note in notes:
                upserted_note_ids = self._upsert_note_recursive(conn, note)

                if upserted_note_ids:
                    upserted_by_instance.setdefault(note.instance, []).extend(upserted_note_ids)

            if not append:
                # 置換モードでは既存エントリを全削除し、重複を除いた順序で 0.0 から連番を振り直す
                conn.execute(
                    "DELETE FROM timeline_entries WHERE instance = ? AND timeline = ?",
                    (instance, timeline.value),
                )

                entry_position = 0.0
                seen_note_ids: set[str] = set()
                timeline_entry_rows: list[tuple[str, str, str, float]] = []

                for note in notes:
                    if note.id and note.id not in seen_note_ids:
                        timeline_entry_rows.append(
                            (instance, timeline.value, note.id, entry_position)
                        )
                        seen_note_ids.add(note.id)
                        added_ids.append(note.id)
                        entry_position += 1.0

                if timeline_entry_rows:
                    conn.executemany(
                        """
                        INSERT INTO timeline_entries (instance, timeline, note_id, position)
                        VALUES (?, ?, ?, ?)
                        """,
                        timeline_entry_rows,
                    )
            else:
                # 追記モードでは現在の最大 position の後ろに未登録ノートのみを順に追加する
                max_position_row = conn.execute(
                    """
                    SELECT MAX(position) AS max_pos
                    FROM timeline_entries
                    WHERE instance = ? AND timeline = ?
                    """,
                    (instance, timeline.value),
                ).fetchone()

                entry_position = (
                    float(max_position_row["max_pos"]) + 1.0
                    if max_position_row and max_position_row["max_pos"] is not None
                    else 0.0
                )

                for note in notes:
                    if not note.id:
                        continue

                    insert_cursor = conn.execute(
                        """
                        INSERT OR IGNORE INTO timeline_entries
                            (instance, timeline, note_id, position)
                        VALUES (?, ?, ?, ?)
                        """,
                        (instance, timeline.value, note.id, entry_position),
                    )

                    if insert_cursor.rowcount > 0:
                        added_ids.append(note.id)
                        entry_position += 1.0

            ordered_entry_rows = conn.execute(
                """
                SELECT note_id
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                ORDER BY position ASC
                """,
                (instance, timeline.value),
            ).fetchall()

            ordered_ids = [str(entry_row["note_id"]) for entry_row in ordered_entry_rows]

        for target_instance, upserted_note_ids in upserted_by_instance.items():
            self.events.emit(
                NotesUpsertedEvent(instance=target_instance, note_ids=tuple(upserted_note_ids))
            )

        self.events.emit(
            TimelineUpdatedEvent(
                instance=instance,
                timeline=timeline,
                note_ids=tuple(ordered_ids),
                operation="append" if append else "replace",
                added_ids=tuple(added_ids),
                total_count=len(ordered_ids),
            )
        )

        return ordered_ids

    def prepend_timeline_note(
        self,
        instance: str,
        timeline: TimelineType,
        note: Note,
    ) -> None:
        """新着ノートをタイムラインの先頭に挿入（重複時は移動）し、必要に応じて古いエントリをプルーニングする。"""
        with self._db.transaction() as conn:
            upserted_ids = self._upsert_note_recursive(conn, note)

            conn.execute(
                """
                DELETE FROM timeline_entries
                WHERE instance = ? AND timeline = ? AND note_id = ?
                """,
                (instance, timeline.value, note.id),
            )

            min_position_row = conn.execute(
                """
                SELECT MIN(position) AS min_pos
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                """,
                (instance, timeline.value),
            ).fetchone()

            prepend_position = (
                float(min_position_row["min_pos"]) - 1.0
                if min_position_row and min_position_row["min_pos"] is not None
                else 0.0
            )

            if note.id:
                # 既存の最小 position より小さい値を割り当てて先頭に配置する
                conn.execute(
                    """
                    INSERT INTO timeline_entries (instance, timeline, note_id, position)
                    VALUES (?, ?, ?, ?)
                    """,
                    (instance, timeline.value, note.id, prepend_position),
                )

            self._prune_timeline_conn(conn, instance, timeline)

            total_count_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                """,
                (instance, timeline.value),
            ).fetchone()

            total_count = int(total_count_row["cnt"]) if total_count_row is not None else 0

        if upserted_ids:
            self.events.emit(
                NotesUpsertedEvent(instance=note.instance, note_ids=tuple(upserted_ids))
            )

        self.events.emit(
            TimelineUpdatedEvent(
                instance=instance,
                timeline=timeline,
                note_ids=(note.id,) if note.id else (),
                operation="prepend",
                added_ids=(note.id,) if note.id else (),
                total_count=total_count,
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
        """タイムラインの指定範囲（`offset`〜`limit` 件）のノートをネスト参照ごと解決して取得する。"""
        start_offset = max(0, offset)

        with self._db.read() as conn:
            if limit is None and start_offset == 0:
                # 件数制限・オフセット指定がない場合はタイムライン全件を position 昇順で取得する
                note_rows = conn.execute(
                    """
                    SELECT n.instance, n.note_id, n.created_at, n.user_id, n.username,
                           n.renote_id, n.reply_id, n.visibility, n.reactions_json,
                           n.my_reaction, n.payload_json
                    FROM timeline_entries t
                    JOIN notes n
                      ON n.instance = t.instance AND n.note_id = t.note_id
                    WHERE t.instance = ? AND t.timeline = ?
                    ORDER BY t.position ASC
                    """,
                    (instance, timeline.value),
                ).fetchall()
            else:
                # ウィンドウ取得時は LIMIT / OFFSET を付与する（limit=None の場合は SQLite の無制限指定 -1 を使用）
                sql_limit = -1 if limit is None else max(0, limit)
                note_rows = conn.execute(
                    """
                    SELECT n.instance, n.note_id, n.created_at, n.user_id, n.username,
                           n.renote_id, n.reply_id, n.visibility, n.reactions_json,
                           n.my_reaction, n.payload_json
                    FROM timeline_entries t
                    JOIN notes n
                      ON n.instance = t.instance AND n.note_id = t.note_id
                    WHERE t.instance = ? AND t.timeline = ?
                    ORDER BY t.position ASC
                    LIMIT ? OFFSET ?
                    """,
                    (instance, timeline.value, sql_limit, start_offset),
                ).fetchall()

            if not note_rows:
                return []

            base_notes = [_row_to_note(note_row) for note_row in note_rows]

            return self._resolve_notes_batch(conn, instance, base_notes)

    def get_timeline_count(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        """指定タイムラインに格納されているノート総件数を返す。"""
        with self._db.read() as conn:
            count_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                """,
                (instance, timeline.value),
            ).fetchone()

        return int(count_row["cnt"]) if count_row is not None else 0

    def get_timeline_index(
        self,
        instance: str,
        timeline: TimelineType,
        note_id: str,
    ) -> Optional[int]:
        """指定ノートがタイムライン内で先頭から何番目（0 始まり）にあるかを返す。存在しない場合は `None`。"""
        with self._db.read() as conn:
            position_row = conn.execute(
                """
                SELECT position
                FROM timeline_entries
                WHERE instance = ? AND timeline = ? AND note_id = ?
                """,
                (instance, timeline.value, note_id),
            ).fetchone()

            if position_row is None:
                return None

            index_row = conn.execute(
                """
                SELECT COUNT(*) AS idx
                FROM timeline_entries
                WHERE instance = ? AND timeline = ? AND position < ?
                """,
                (instance, timeline.value, position_row["position"]),
            ).fetchone()

        return int(index_row["idx"]) if index_row is not None else None

    def get_oldest_timeline_note_id(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> Optional[str]:
        """指定タイムラインの末尾（最古）にあるノート ID を返す。空の場合は `None`。"""
        with self._db.read() as conn:
            oldest_entry_row = conn.execute(
                """
                SELECT note_id
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                ORDER BY position DESC
                LIMIT 1
                """,
                (instance, timeline.value),
            ).fetchone()

        return str(oldest_entry_row["note_id"]) if oldest_entry_row is not None else None

    def gc_orphan_notes(self, instance: str) -> int:
        """いずれのタイムライン・通知・ネスト参照からも辿れない孤立ノートを削除し、削除件数を返す。"""
        with self._db.transaction() as conn:
            return self._gc_orphan_notes_conn(conn, instance)

    def _prune_timeline_conn(
        self,
        conn: sqlite3.Connection,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        """保持上限を超過した古いタイムラインエントリを削除し、一定件数ごとに孤立ノート GC を実行する。"""
        max_entries = self._max_timeline_entries

        if max_entries is None:
            return 0

        delete_cursor = conn.execute(
            """
            DELETE FROM timeline_entries
            WHERE rowid IN (
                SELECT rowid
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                ORDER BY position ASC
                LIMIT -1 OFFSET ?
            )
            """,
            (instance, timeline.value, max_entries),
        )

        pruned_count = delete_cursor.rowcount if delete_cursor.rowcount > 0 else 0

        if pruned_count > 0:
            # プルーニング件数が一定間隔に達したら、参照切れになった notes 行をまとめて GC する
            self._pruned_since_gc += pruned_count
            gc_interval = min(_GC_PRUNE_INTERVAL, max(1, max_entries // 2))

            if self._pruned_since_gc >= gc_interval:
                self._pruned_since_gc = 0
                self._gc_orphan_notes_conn(conn, instance)

        return pruned_count

    @staticmethod
    def _gc_orphan_notes_conn(conn: sqlite3.Connection, instance: str) -> int:
        """再帰 CTE で到達可能なノート集合を求め、到達不能な `notes` 行を物理削除する。"""
        delete_cursor = conn.execute(
            """
            WITH RECURSIVE reachable(note_id) AS (
                SELECT note_id FROM timeline_entries WHERE instance = ?
                UNION
                SELECT note_id FROM notifications WHERE instance = ? AND note_id IS NOT NULL
                UNION
                SELECT n.renote_id
                FROM notes n
                JOIN reachable r ON n.note_id = r.note_id
                WHERE n.instance = ? AND n.renote_id IS NOT NULL
                UNION
                SELECT n.reply_id
                FROM notes n
                JOIN reachable r ON n.note_id = r.note_id
                WHERE n.instance = ? AND n.reply_id IS NOT NULL
            )
            DELETE FROM notes
            WHERE instance = ?
              AND note_id NOT IN (SELECT note_id FROM reachable)
            """,
            (instance, instance, instance, instance, instance),
        )

        return delete_cursor.rowcount if delete_cursor.rowcount > 0 else 0

    def clear_timeline(
        self,
        instance: str,
        timeline: Optional[TimelineType] = None,
    ) -> None:
        """指定タイムライン（`None` の場合はインスタンス内の全タイムライン）のエントリを削除しイベントを発火する。"""
        if timeline is not None:
            # 単一タイムライン指定時は対象タイムラインのエントリだけを削除して通知する
            with self._db.transaction() as conn:
                conn.execute(
                    "DELETE FROM timeline_entries WHERE instance = ? AND timeline = ?",
                    (instance, timeline.value),
                )

            self.events.emit(
                TimelineUpdatedEvent(instance=instance, timeline=timeline, note_ids=())
            )
            return

        with self._db.transaction() as conn:
            timeline_rows = conn.execute(
                "SELECT DISTINCT timeline FROM timeline_entries WHERE instance = ?",
                (instance,),
            ).fetchall()

            conn.execute(
                "DELETE FROM timeline_entries WHERE instance = ?",
                (instance,),
            )

        for timeline_row in timeline_rows:
            try:
                cleared_timeline = TimelineType(str(timeline_row["timeline"]))
            except ValueError:
                continue

            self.events.emit(
                TimelineUpdatedEvent(instance=instance, timeline=cleared_timeline, note_ids=())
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
        """指定ノートのリアクション集計（および必要に応じ自分のリアクション）を上書き更新し、更新後のノートを返す。"""
        reactions_json = json.dumps(dict(reactions), ensure_ascii=False, separators=(",", ":"))

        with self._db.transaction() as conn:
            if update_my_reaction:
                # 自分のリアクション変更フラグが立っている場合は my_reaction 列も同時に更新する
                update_cursor = conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?, my_reaction = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, my_reaction, instance, note_id),
                )
            else:
                # 集計のみを更新し、既存の my_reaction はそのまま保持する
                update_cursor = conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, instance, note_id),
                )

            if update_cursor.rowcount == 0:
                return None

        self.events.emit(NotesUpsertedEvent(instance=instance, note_ids=(note_id,)))

        return self.get_note(instance, note_id)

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
        """指定リアクションのカウントへ差分（`delta`）を原子的に適用し、更新後のノートを返す。"""
        with self._db.transaction() as conn:
            note_row = conn.execute(
                """
                SELECT reactions_json
                FROM notes
                WHERE instance = ? AND note_id = ?
                """,
                (instance, note_id),
            ).fetchone()

            if note_row is None:
                return None

            current_reactions = json.loads(note_row["reactions_json"])
            updated_reactions: dict[str, int] = {
                str(reaction_name): int(reaction_count)
                for reaction_name, reaction_count in current_reactions.items()
                if isinstance(reaction_count, int) and not isinstance(reaction_count, bool)
            }

            new_count = updated_reactions.get(reaction, 0) + delta

            if new_count > 0:
                updated_reactions[reaction] = new_count
            else:
                # 0 以下になったリアクションは辞書から削除して集計を綺麗に保つ
                updated_reactions.pop(reaction, None)

            reactions_json = json.dumps(
                updated_reactions, ensure_ascii=False, separators=(",", ":")
            )

            if update_my_reaction:
                # 自分のリアクション状態も含めて更新する
                conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?, my_reaction = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, my_reaction, instance, note_id),
                )
            else:
                # 他ユーザーのリアクション増減などでは my_reaction を変更しない
                conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, instance, note_id),
                )

        self.events.emit(NotesUpsertedEvent(instance=instance, note_ids=(note_id,)))

        return self.get_note(instance, note_id)

    def delete_note(self, instance: str, note_id: str) -> bool:
        """ノート本体と全タイムライン上の参照を削除し、削除イベントおよび影響タイムライン更新イベントを発火する。"""
        affected_timelines: list[tuple[TimelineType, tuple[str, ...]]] = []

        with self._db.transaction() as conn:
            affected_timeline_rows = conn.execute(
                """
                SELECT DISTINCT timeline
                FROM timeline_entries
                WHERE instance = ? AND note_id = ?
                """,
                (instance, note_id),
            ).fetchall()

            note_delete_cursor = conn.execute(
                "DELETE FROM notes WHERE instance = ? AND note_id = ?",
                (instance, note_id),
            )

            timeline_delete_cursor = conn.execute(
                "DELETE FROM timeline_entries WHERE instance = ? AND note_id = ?",
                (instance, note_id),
            )

            removed = note_delete_cursor.rowcount > 0 or timeline_delete_cursor.rowcount > 0

            for timeline_row in affected_timeline_rows:
                try:
                    affected_timeline = TimelineType(str(timeline_row["timeline"]))
                except ValueError:
                    continue

                remaining_entry_rows = conn.execute(
                    """
                    SELECT note_id
                    FROM timeline_entries
                    WHERE instance = ? AND timeline = ?
                    ORDER BY position ASC
                    """,
                    (instance, affected_timeline.value),
                ).fetchall()

                remaining_note_ids = tuple(
                    str(entry_row["note_id"]) for entry_row in remaining_entry_rows
                )
                affected_timelines.append((affected_timeline, remaining_note_ids))

        if removed:
            # トランザクション確定後にノート削除イベントと影響を受けた各タイムラインの更新イベントを発火する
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

    def _upsert_note_recursive(
        self,
        conn: sqlite3.Connection,
        note: Note,
        *,
        _depth: int = 0,
    ) -> list[str]:
        """ノートとネストされたリノート・返信先ノート（最大 3 階層）を再帰的に UPSERT し、保存 ID 一覧を返す。"""
        stored_note_ids: list[str] = []

        if _depth < 3:
            # 循環参照を防ぎつつ最大 3 階層までリノート元・返信先ノートを先に保存する
            if note.renote is not None:
                stored_note_ids.extend(
                    self._upsert_note_recursive(conn, note.renote, _depth=_depth + 1)
                )

            if note.reply is not None:
                stored_note_ids.extend(
                    self._upsert_note_recursive(conn, note.reply, _depth=_depth + 1)
                )

        if note.id:
            # ノート ID が有効なレコードのみ notes テーブルへ UPSERT する
            reactions_json = json.dumps(
                dict(note.reactions), ensure_ascii=False, separators=(",", ":")
            )
            payload_json = _serialize_note_payload(note)

            conn.execute(
                """
                INSERT INTO notes (
                    instance, note_id, created_at, user_id, username,
                    renote_id, reply_id, visibility, reactions_json,
                    my_reaction, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instance, note_id) DO UPDATE SET
                    created_at = excluded.created_at,
                    user_id = excluded.user_id,
                    username = excluded.username,
                    renote_id = excluded.renote_id,
                    reply_id = excluded.reply_id,
                    visibility = excluded.visibility,
                    reactions_json = excluded.reactions_json,
                    my_reaction = excluded.my_reaction,
                    payload_json = excluded.payload_json
                """,
                (
                    note.instance,
                    note.id,
                    note.created_at,
                    note.user.id,
                    note.user.username,
                    note.renote_id,
                    note.reply_id,
                    note.visibility.value,
                    reactions_json,
                    note.my_reaction,
                    payload_json,
                ),
            )
            stored_note_ids.append(note.id)

        return stored_note_ids

    def _resolve_notes_batch(
        self,
        conn: sqlite3.Connection,
        instance: str,
        top_notes: list[Note],
    ) -> list[Note]:
        """N+1 クエリを避けるため、最大 3 階層分のリノート・返信先ノートを幅優先でバッチ取得して結合する。"""
        note_cache: dict[str, Note] = {note.id: note for note in top_notes}
        frontier_notes = list(top_notes)

        for _ in range(3):
            missing_note_ids: set[str] = set()

            for current_note in frontier_notes:
                if current_note.renote_id and current_note.renote_id not in note_cache:
                    missing_note_ids.add(current_note.renote_id)

                if current_note.reply_id and current_note.reply_id not in note_cache:
                    missing_note_ids.add(current_note.reply_id)

            if not missing_note_ids:
                break

            fetched_notes = self._fetch_notes_by_ids(conn, instance, missing_note_ids)

            if not fetched_notes:
                break

            note_cache.update(fetched_notes)
            frontier_notes = list(fetched_notes.values())

        def _attach(note: Note, depth: int) -> Note:
            """キャッシュ済みのリノート・返信先ノートを最大 3 階層まで再帰的に差し込む。"""
            if depth >= 3:
                return note

            renote = (
                _attach(note_cache[note.renote_id], depth + 1)
                if (note.renote_id and note.renote_id in note_cache)
                else note.renote
            )
            reply = (
                _attach(note_cache[note.reply_id], depth + 1)
                if (note.reply_id and note.reply_id in note_cache)
                else note.reply
            )

            if renote is note.renote and reply is note.reply:
                return note

            return replace(note, renote=renote, reply=reply)

        return [_attach(note, 0) for note in top_notes]

    @staticmethod
    def _fetch_notes_by_ids(
        conn: sqlite3.Connection,
        instance: str,
        note_ids: set[str],
    ) -> dict[str, Note]:
        """指定ノート ID 集合を SQLite のパラメータ上限に配慮してチャンク分割で一括取得する。"""
        if not note_ids:
            return {}

        note_id_list = list(note_ids)
        notes_by_id: dict[str, Note] = {}
        chunk_size = 500

        for chunk_start in range(0, len(note_id_list), chunk_size):
            note_id_chunk = note_id_list[chunk_start : chunk_start + chunk_size]
            placeholders = ",".join("?" for _ in note_id_chunk)

            note_rows = conn.execute(
                f"""
                SELECT instance, note_id, created_at, user_id, username,
                       renote_id, reply_id, visibility, reactions_json,
                       my_reaction, payload_json
                FROM notes
                WHERE instance = ? AND note_id IN ({placeholders})
                """,
                [instance, *note_id_chunk],
            ).fetchall()

            for note_row in note_rows:
                note = _row_to_note(note_row)
                notes_by_id[note.id] = note

        return notes_by_id


class SqliteEmojiStore:
    """大規模なカスタム絵文字カタログ向けに前方一致インデックス検索を備えた SQLite バックエンドの `EmojiStore` 実装。"""

    def __init__(self, db: SqliteDatabase) -> None:
        """SQLite データベース接続を受け取って絵文字ストアを初期化する。"""
        self._db = db
        self.events = EventDispatcher[StoreEvent]()

    def set_emojis(self, instance: str, emojis: Sequence[Emoji]) -> None:
        """指定インスタンスの絵文字カタログを重複除去のうえ全置換し、更新イベントを発火する。"""
        deduped_emojis: list[Emoji] = []
        seen_emoji_names: set[str] = set()

        for emoji in emojis:
            if emoji.name and emoji.name not in seen_emoji_names:
                deduped_emojis.append(emoji)
                seen_emoji_names.add(emoji.name)

        emoji_rows = [
            (
                instance,
                emoji.name,
                emoji.name.lower(),
                emoji.category,
                emoji.category.lower() if emoji.category is not None else None,
                json.dumps(list(emoji.aliases), ensure_ascii=False, separators=(",", ":")),
                _ALIAS_SEP.join(alias.lower() for alias in emoji.aliases),
                emoji.url,
                sort_order,
            )
            for sort_order, emoji in enumerate(deduped_emojis)
        ]

        with self._db.transaction() as conn:
            conn.execute("DELETE FROM emojis WHERE instance = ?", (instance,))

            if emoji_rows:
                conn.executemany(
                    """
                    INSERT INTO emojis (
                        instance, name, name_lower, category, category_lower,
                        aliases_json, aliases_lower, url, sort_order
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    emoji_rows,
                )

        self.events.emit(EmojisUpdatedEvent(instance=instance, count=len(deduped_emojis)))

    def get_emojis(self, instance: str) -> list[Emoji]:
        """指定インスタンスのカスタム絵文字一覧を登録順（`sort_order` 昇順）で返す。"""
        with self._db.read() as conn:
            emoji_rows = conn.execute(
                """
                SELECT name, category, aliases_json, url
                FROM emojis
                WHERE instance = ?
                ORDER BY sort_order ASC
                """,
                (instance,),
            ).fetchall()

        return [self._row_to_emoji(instance, emoji_row) for emoji_row in emoji_rows]

    def search_emojis(
        self,
        instance: str,
        query: str,
        *,
        limit: int = 50,
    ) -> list[Emoji]:
        """絵文字名・エイリアス・カテゴリを対象に、名前前方一致を優先した検索結果を最大 `limit` 件返す。"""
        if limit <= 0:
            return []

        normalized_query = query.strip().lower()

        with self._db.read() as conn:
            if not normalized_query:
                # 検索語が空の場合は登録順のまま先頭 limit 件を返す
                emoji_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ?
                    ORDER BY sort_order ASC
                    LIMIT ?
                    """,
                    (instance, limit),
                ).fetchall()

                return [self._row_to_emoji(instance, emoji_row) for emoji_row in emoji_rows]

            prefix_upper = _prefix_upper_bound(normalized_query)

            if prefix_upper is not None:
                # 上限文字列が算出できる場合は B-tree インデックスの範囲スキャンで高速に前方一致検索する
                prefix_emoji_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ? AND name_lower >= ? AND name_lower < ?
                    ORDER BY name_lower ASC
                    LIMIT ?
                    """,
                    (instance, normalized_query, prefix_upper, limit),
                ).fetchall()
            else:
                # 上限文字列を作れない極端な Unicode 末尾文字では instr による前方一致へフォールバックする
                prefix_emoji_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ? AND instr(name_lower, ?) = 1
                    ORDER BY name_lower ASC
                    LIMIT ?
                    """,
                    (instance, normalized_query, limit),
                ).fetchall()

            matched_emojis = [
                self._row_to_emoji(instance, emoji_row) for emoji_row in prefix_emoji_rows
            ]
            remaining_limit = limit - len(matched_emojis)

            if remaining_limit <= 0:
                return matched_emojis

            if prefix_upper is not None:
                # 前方一致で既に取得済みの行を除外しつつ、名前・エイリアス・カテゴリの部分一致で残枠を補完する
                contains_emoji_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ?
                      AND NOT (name_lower >= ? AND name_lower < ?)
                      AND (
                          instr(name_lower, ?) > 0
                          OR instr(aliases_lower, ?) > 0
                          OR (category_lower IS NOT NULL AND instr(category_lower, ?) > 0)
                      )
                    ORDER BY name_lower ASC
                    LIMIT ?
                    """,
                    (
                        instance,
                        normalized_query,
                        prefix_upper,
                        normalized_query,
                        normalized_query,
                        normalized_query,
                        remaining_limit,
                    ),
                ).fetchall()
            else:
                # 上限文字列が使えない場合も instr 条件で前方一致済みを除外して部分一致を取得する
                contains_emoji_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ?
                      AND instr(name_lower, ?) != 1
                      AND (
                          instr(name_lower, ?) > 0
                          OR instr(aliases_lower, ?) > 0
                          OR (category_lower IS NOT NULL AND instr(category_lower, ?) > 0)
                      )
                    ORDER BY name_lower ASC
                    LIMIT ?
                    """,
                    (
                        instance,
                        normalized_query,
                        normalized_query,
                        normalized_query,
                        normalized_query,
                        remaining_limit,
                    ),
                ).fetchall()

            matched_emojis.extend(
                self._row_to_emoji(instance, emoji_row) for emoji_row in contains_emoji_rows
            )

            return matched_emojis

    @staticmethod
    def _row_to_emoji(instance: str, emoji_row: sqlite3.Row) -> Emoji:
        """`emojis` テーブルの 1 行から `Emoji` ドメインモデルを復元する。"""
        raw_aliases = json.loads(emoji_row["aliases_json"])
        aliases = (
            tuple(str(alias) for alias in raw_aliases if isinstance(alias, str))
            if isinstance(raw_aliases, list)
            else ()
        )

        return Emoji(
            name=str(emoji_row["name"]),
            instance=instance,
            category=emoji_row["category"],
            aliases=aliases,
            url=emoji_row["url"],
        )


class SqliteNotificationStore:
    """`NotificationStore` プロトコルを実装する SQLite バックエンドの通知ストア。"""

    def __init__(
        self,
        db: SqliteDatabase,
        note_store: Optional[NoteStore] = None,
        *,
        max_notifications: Optional[int] = _UNSET,
    ) -> None:
        """SQLite データベース接続・関連ノートストア・保持上限を受け取って通知ストアを初期化する。

        `max_notifications` が未指定の場合、インメモリ DB では既定上限（500 件）を適用し、
        ファイル DB では無制限（`None`）とする。
        """
        self._db = db
        self._note_store = note_store

        if max_notifications is _UNSET:
            # 明示指定がない場合はインメモリ DB のみ自動プルーニング上限を有効化する
            self._max_notifications: Optional[int] = (
                DEFAULT_MEMORY_MAX_NOTIFICATIONS if db.is_memory else None
            )
        else:
            # 明示指定時は下限を 1 件に丸め、None 指定時は無制限として扱う
            self._max_notifications = (
                max(1, max_notifications) if max_notifications is not None else None
            )

        self.events = EventDispatcher[StoreEvent]()

    def set_notifications(
        self,
        instance: str,
        notifications: Sequence[Notification],
        *,
        append: bool = False,
    ) -> None:
        """通知一覧を置換または末尾追記し、付随ノートの同期と更新イベント発火を行う。"""
        notification_list = list(notifications)

        if self._note_store is not None:
            # 通知に埋め込まれたノートを最新の正規化データとして NoteStore にも同期する
            embedded_notes = [
                notification.note
                for notification in notification_list
                if notification.note is not None
            ]

            if embedded_notes:
                self._note_store.upsert_notes(embedded_notes)

        added_ids: list[str] = []

        with self._db.transaction() as conn:
            if not append:
                # 置換モードでは既存通知を全削除し、重複を除いた順序で 0.0 から連番を振り直す
                conn.execute("DELETE FROM notifications WHERE instance = ?", (instance,))

                seen_notification_ids: set[str] = set()
                notification_rows: list[tuple[Any, ...]] = []
                entry_position = 0.0

                for notification in notification_list:
                    if notification.id and notification.id not in seen_notification_ids:
                        notification_rows.append(
                            self._notification_row_tuple(instance, notification, entry_position)
                        )
                        seen_notification_ids.add(notification.id)
                        added_ids.append(notification.id)
                        entry_position += 1.0

                if notification_rows:
                    conn.executemany(
                        """
                        INSERT INTO notifications (
                            instance, notification_id, created_at, type, raw_type,
                            note_id, reaction, position, payload_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        notification_rows,
                    )
            else:
                # 追記モードでは現在の最大 position の後ろに未登録の通知のみを順に追加する
                max_position_row = conn.execute(
                    "SELECT MAX(position) AS max_pos FROM notifications WHERE instance = ?",
                    (instance,),
                ).fetchone()

                entry_position = (
                    float(max_position_row["max_pos"]) + 1.0
                    if max_position_row and max_position_row["max_pos"] is not None
                    else 0.0
                )

                for notification in notification_list:
                    if not notification.id:
                        continue

                    insert_cursor = conn.execute(
                        """
                        INSERT OR IGNORE INTO notifications (
                            instance, notification_id, created_at, type, raw_type,
                            note_id, reaction, position, payload_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        self._notification_row_tuple(instance, notification, entry_position),
                    )

                    if insert_cursor.rowcount > 0:
                        added_ids.append(notification.id)
                        entry_position += 1.0

            total_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM notifications WHERE instance = ?",
                (instance,),
            ).fetchone()

            total_count = int(total_count_row["cnt"]) if total_count_row is not None else 0

        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=total_count,
                operation="append" if append else "replace",
                added_ids=tuple(added_ids),
            )
        )

    def prepend_notification(
        self,
        instance: str,
        notification: Notification,
    ) -> None:
        """新着通知を先頭に挿入（重複時は移動）し、上限超過分のプルーニングとイベント発火を行う。"""
        if self._note_store is not None and notification.note is not None:
            # 通知に含まれるノートを事前に NoteStore へ反映しておく
            self._note_store.upsert_note(notification.note)

        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM notifications WHERE instance = ? AND notification_id = ?",
                (instance, notification.id),
            )

            min_position_row = conn.execute(
                "SELECT MIN(position) AS min_pos FROM notifications WHERE instance = ?",
                (instance,),
            ).fetchone()

            prepend_position = (
                float(min_position_row["min_pos"]) - 1.0
                if min_position_row and min_position_row["min_pos"] is not None
                else 0.0
            )

            if notification.id:
                # 既存の最小 position より小さい値を割り当てて先頭に配置する
                conn.execute(
                    """
                    INSERT INTO notifications (
                        instance, notification_id, created_at, type, raw_type,
                        note_id, reaction, position, payload_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    self._notification_row_tuple(instance, notification, prepend_position),
                )

            if self._max_notifications is not None:
                # 上限件数を超えた古い通知を position 昇順の末尾側から削除する
                conn.execute(
                    """
                    DELETE FROM notifications
                    WHERE rowid IN (
                        SELECT rowid
                        FROM notifications
                        WHERE instance = ?
                        ORDER BY position ASC
                        LIMIT -1 OFFSET ?
                    )
                    """,
                    (instance, self._max_notifications),
                )

            total_count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM notifications WHERE instance = ?",
                (instance,),
            ).fetchone()

            total_count = int(total_count_row["cnt"]) if total_count_row is not None else 0

        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=total_count,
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
        """指定条件（種別フィルタ・`offset`・`limit`）に一致する通知一覧を `NoteStore` と結合して取得する。"""
        start_offset = max(0, offset)
        params: list[Any] = [instance]
        where_clause = "WHERE instance = ?"

        if types is not None:
            # 通知種別フィルタが指定されている場合は IN 句を追加する（空コレクション時は即座に空を返す）
            type_values = [notification_type.value for notification_type in types]

            if not type_values:
                return []

            placeholders = ",".join("?" for _ in type_values)
            where_clause += f" AND type IN ({placeholders})"
            params.extend(type_values)

        limit_clause = ""

        if limit is not None or start_offset > 0:
            # ページング指定時は LIMIT / OFFSET 句を付与する（limit=None は SQLite の無制限指定 -1）
            sql_limit = -1 if limit is None else max(0, limit)
            limit_clause = "LIMIT ? OFFSET ?"
            params.extend([sql_limit, start_offset])

        with self._db.read() as conn:
            notification_rows = conn.execute(
                f"""
                SELECT instance, notification_id, created_at, type, raw_type,
                       note_id, reaction, payload_json
                FROM notifications
                {where_clause}
                ORDER BY position ASC
                {limit_clause}
                """,
                params,
            ).fetchall()

        notifications: list[Notification] = []

        for notification_row in notification_rows:
            payload = json.loads(notification_row["payload_json"])
            raw_user = payload.get("user")
            user = _deserialize_user(raw_user) if isinstance(raw_user, Mapping) else None

            note: Optional[Note] = None
            note_id = notification_row["note_id"]

            if note_id and self._note_store is not None:
                # 最新のリアクション状態等を反映するため、まずは正規化済みの NoteStore からノートを引く
                note = self._note_store.get_note(instance, str(note_id))

            if note is None:
                # NoteStore から削除済み・未接続の場合は通知ペイロード内のフォールバック辞書から復元する
                raw_fallback = payload.get("note_fallback")

                if isinstance(raw_fallback, Mapping):
                    note = _deserialize_note_full(instance, raw_fallback)

            raw_notification_data = payload.get("raw")

            notifications.append(
                Notification(
                    id=str(notification_row["notification_id"]),
                    instance=str(notification_row["instance"]),
                    created_at=str(notification_row["created_at"]),
                    type=NotificationType.parse(notification_row["type"]),
                    raw_type=str(notification_row["raw_type"]),
                    user=user,
                    note=note,
                    reaction=notification_row["reaction"],
                    raw=(
                        dict(raw_notification_data)
                        if isinstance(raw_notification_data, Mapping)
                        else {}
                    ),
                )
            )

        return notifications

    def get_notification_count(
        self,
        instance: str,
        *,
        types: Optional[Collection[NotificationType]] = None,
    ) -> int:
        """指定インスタンスおよび通知種別フィルタに一致する通知総件数を返す。"""
        params: list[Any] = [instance]
        where_clause = "WHERE instance = ?"

        if types is not None:
            # 通知種別フィルタが指定されている場合は IN 句を追加する（空コレクション時は 0 件）
            type_values = [notification_type.value for notification_type in types]

            if not type_values:
                return 0

            placeholders = ",".join("?" for _ in type_values)
            where_clause += f" AND type IN ({placeholders})"
            params.extend(type_values)

        with self._db.read() as conn:
            count_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM notifications {where_clause}",
                params,
            ).fetchone()

        return int(count_row["cnt"]) if count_row is not None else 0

    def get_notification_index(
        self,
        instance: str,
        notification_id: str,
        *,
        types: Optional[Collection[NotificationType]] = None,
    ) -> Optional[int]:
        """指定通知がフィルタ後の一覧で先頭から何番目（0 始まり）にあるかを返す。該当なし時は `None`。"""
        with self._db.read() as conn:
            position_row = conn.execute(
                """
                SELECT position, type
                FROM notifications
                WHERE instance = ? AND notification_id = ?
                """,
                (instance, notification_id),
            ).fetchone()

            if position_row is None:
                return None

            params: list[Any] = [instance, position_row["position"]]
            where_clause = "WHERE instance = ? AND position < ?"

            if types is not None:
                # 対象通知自身がフィルタ種別に含まれない場合は一覧に存在しないため None を返す
                type_values = [notification_type.value for notification_type in types]

                if str(position_row["type"]) not in type_values:
                    return None

                placeholders = ",".join("?" for _ in type_values)
                where_clause += f" AND type IN ({placeholders})"
                params.extend(type_values)

            index_row = conn.execute(
                f"SELECT COUNT(*) AS idx FROM notifications {where_clause}",
                params,
            ).fetchone()

        return int(index_row["idx"]) if index_row is not None else None

    def get_oldest_notification_id(self, instance: str) -> Optional[str]:
        """指定インスタンスの末尾（最古）にある通知 ID を返す。空の場合は `None`。"""
        with self._db.read() as conn:
            oldest_notification_row = conn.execute(
                """
                SELECT notification_id
                FROM notifications
                WHERE instance = ?
                ORDER BY position DESC
                LIMIT 1
                """,
                (instance,),
            ).fetchone()

        return (
            str(oldest_notification_row["notification_id"])
            if oldest_notification_row is not None
            else None
        )

    def clear(self, instance: Optional[str] = None) -> None:
        """指定インスタンス（`None` の場合は全インスタンス）の通知を削除し、クリアイベントを発火する。"""
        if instance is None:
            # 全インスタンス対象時は削除前に存在していたインスタンス一覧を取得し、各々にクリア通知する
            with self._db.transaction() as conn:
                instance_rows = conn.execute(
                    "SELECT DISTINCT instance FROM notifications"
                ).fetchall()

                conn.execute("DELETE FROM notifications")

            for instance_row in instance_rows:
                self.events.emit(
                    NotificationsUpdatedEvent(
                        instance=str(instance_row["instance"]),
                        count=0,
                        operation="clear",
                    )
                )
            return

        with self._db.transaction() as conn:
            conn.execute("DELETE FROM notifications WHERE instance = ?", (instance,))

        self.events.emit(NotificationsUpdatedEvent(instance=instance, count=0, operation="clear"))

    @staticmethod
    def _notification_row_tuple(
        instance: str,
        notification: Notification,
        position: float,
    ) -> tuple[Any, ...]:
        """`Notification` ドメインモデルを `notifications` テーブル挿入用の値タプルへ変換する。"""
        payload: dict[str, Any] = {}

        if notification.user is not None:
            payload["user"] = _serialize_user(notification.user)

        if notification.note is not None:
            # NoteStore から対象ノートが消失した場合のフォールバックとしてノート全体も保存しておく
            payload["note_fallback"] = _serialize_note_full(notification.note)

        if notification.raw:
            # user / note は個別フィールドとして保存済みのため raw から除いて重複を避ける
            trimmed_raw = {
                field_key: field_value
                for field_key, field_value in notification.raw.items()
                if field_key not in ("note", "user")
            }

            if trimmed_raw:
                payload["raw"] = trimmed_raw

        return (
            instance,
            notification.id,
            notification.created_at,
            notification.type.value,
            notification.raw_type,
            notification.note.id if notification.note is not None else None,
            notification.reaction,
            position,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )
