"""SQLite-backed Store implementations using a hybrid relational + JSON schema.

Supports `:memory:` (default) and persistent on-disk SQLite databases (WAL mode)
while strictly adhering to the `NoteStore`, `EmojiStore`, and `NotificationStore`
protocols so ViewModels and Views remain completely unaware of storage internals.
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
from typing import Any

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


def _prefix_upper_bound(prefix: str) -> str | None:
    """Compute exclusive upper bound for B-tree prefix range scans (`>= prefix AND < upper`)."""
    if not prefix:
        return None
    last_ord = ord(prefix[-1])
    if last_ord >= 0x10FFFF:
        return None
    return f"{prefix[:-1]}{chr(last_ord + 1)}"


def _serialize_user(user: User) -> dict[str, Any]:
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
    raw_roles = data.get("badge_roles")
    roles: list[BadgeRole] = []
    if isinstance(raw_roles, list):
        for item in raw_roles:
            if isinstance(item, Mapping):
                roles.append(
                    BadgeRole(
                        name=str(item.get("name", "")),
                        icon_url=item.get("icon_url")
                        if isinstance(item.get("icon_url"), str)
                        else None,
                    )
                )
    raw = data.get("raw")
    return User(
        id=str(data.get("id", "")),
        username=str(data.get("username", "unknown")),
        name=data.get("name") if isinstance(data.get("name"), str) else None,
        host=data.get("host") if isinstance(data.get("host"), str) else None,
        is_bot=bool(data.get("is_bot", False)),
        is_cat=bool(data.get("is_cat", False)),
        avatar_url=data.get("avatar_url") if isinstance(data.get("avatar_url"), str) else None,
        badge_roles=tuple(roles),
        raw=dict(raw) if isinstance(raw, Mapping) else {},
    )


def _serialize_files(files: tuple[FileAttachment, ...]) -> list[dict[str, Any]]:
    return [
        {
            "id": f.id,
            "name": f.name,
            "type": f.type,
            "url": f.url,
            "is_sensitive": f.is_sensitive,
        }
        for f in files
    ]


def _deserialize_files(raw_files: Any) -> tuple[FileAttachment, ...]:
    if not isinstance(raw_files, list):
        return ()
    result: list[FileAttachment] = []
    for item in raw_files:
        if isinstance(item, Mapping):
            result.append(
                FileAttachment(
                    id=str(item.get("id", "")),
                    name=str(item.get("name", "")),
                    type=str(item.get("type", "")),
                    url=item.get("url") if isinstance(item.get("url"), str) else None,
                    is_sensitive=bool(item.get("is_sensitive", False)),
                )
            )
    return tuple(result)


def _serialize_note_payload(note: Note) -> str:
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
        trimmed_raw = {
            k: v for k, v in note.raw.items() if k not in ("renote", "reply")
        }
        if trimmed_raw:
            payload["raw"] = trimmed_raw
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _serialize_note_full(note: Note, *, _depth: int = 0) -> dict[str, Any]:
    data: dict[str, Any] = {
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
        if note.renote is not None:
            data["renote"] = _serialize_note_full(note.renote, _depth=_depth + 1)
        if note.reply is not None:
            data["reply"] = _serialize_note_full(note.reply, _depth=_depth + 1)
    return data


def _deserialize_note_full(
    instance: str,
    data: Mapping[str, Any],
    *,
    _depth: int = 0,
) -> Note:
    raw_user = data.get("user")
    user = (
        _deserialize_user(raw_user)
        if isinstance(raw_user, Mapping)
        else User(id="", username="unknown")
    )
    raw_reactions = data.get("reactions")
    reactions: dict[str, int] = {}
    if isinstance(raw_reactions, Mapping):
        for key, val in raw_reactions.items():
            if isinstance(key, str) and isinstance(val, int) and not isinstance(val, bool):
                reactions[key] = val

    renote: Note | None = None
    reply: Note | None = None
    if _depth < 3:
        raw_rn = data.get("renote")
        if isinstance(raw_rn, Mapping):
            renote = _deserialize_note_full(instance, raw_rn, _depth=_depth + 1)
        raw_rp = data.get("reply")
        if isinstance(raw_rp, Mapping):
            reply = _deserialize_note_full(instance, raw_rp, _depth=_depth + 1)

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


def _row_to_note(row: sqlite3.Row) -> Note:
    payload = json.loads(row["payload_json"])
    raw_reactions = json.loads(row["reactions_json"])
    reactions = {
        str(k): int(v)
        for k, v in raw_reactions.items()
        if isinstance(v, int) and not isinstance(v, bool)
    }
    raw_user = payload.get("user")
    user = (
        _deserialize_user(raw_user)
        if isinstance(raw_user, Mapping)
        else User(id=str(row["user_id"]), username=str(row["username"]))
    )
    raw = payload.get("raw")
    return Note(
        id=str(row["note_id"]),
        instance=str(row["instance"]),
        created_at=str(row["created_at"]),
        user=user,
        text=payload.get("text") if isinstance(payload.get("text"), str) else None,
        cw=payload.get("cw") if isinstance(payload.get("cw"), str) else None,
        visibility=Visibility.parse(row["visibility"]),
        reply_id=row["reply_id"],
        renote_id=row["renote_id"],
        files=_deserialize_files(payload.get("files")),
        reactions=reactions,
        my_reaction=row["my_reaction"],
        renote_count=int(payload.get("renote_count", 0) or 0),
        replies_count=int(payload.get("replies_count", 0) or 0),
        url=payload.get("url") if isinstance(payload.get("url"), str) else None,
        uri=payload.get("uri") if isinstance(payload.get("uri"), str) else None,
        raw=dict(raw) if isinstance(raw, Mapping) else {},
    )


class SqliteDatabase:
    """Thread-safe sqlite3 connection wrapper for `:memory:` or disk DB files."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._is_memory = str(db_path) == ":memory:"
        self._path: str | Path = ":memory:" if self._is_memory else Path(db_path)
        if not self._is_memory:
            path_obj = Path(self._path)
            path_obj.parent.mkdir(parents=True, exist_ok=True)
            conn_target = str(path_obj)
        else:
            conn_target = ":memory:"

        self._conn = sqlite3.connect(conn_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._closed = False
        self._initialize_schema()

    @property
    def is_memory(self) -> bool:
        return self._is_memory

    @property
    def path(self) -> str | Path:
        return self._path

    @property
    def is_closed(self) -> bool:
        return self._closed

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._conn

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def _initialize_schema(self) -> None:
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
            self._conn.commit()
            if not self._is_memory and os.name == "posix":
                try:
                    os.chmod(Path(self._path), 0o600)
                except OSError:
                    logger.debug("Could not restrict permissions on %s", self._path)


class SqliteNoteStore:
    """SQLite-backed centralized NoteStore implementing the `NoteStore` protocol."""

    def __init__(
        self,
        db: SqliteDatabase,
        *,
        max_timeline_entries: int | None = _UNSET,
    ) -> None:
        self._db = db
        if max_timeline_entries is _UNSET:
            self._max_timeline_entries: int | None = (
                DEFAULT_MEMORY_MAX_TIMELINE_ENTRIES if db.is_memory else None
            )
        else:
            self._max_timeline_entries = (
                max(1, max_timeline_entries) if max_timeline_entries is not None else None
            )
        self._pruned_since_gc = 0
        self.events = EventDispatcher[StoreEvent]()

    @property
    def max_timeline_entries(self) -> int | None:
        return self._max_timeline_entries

    def upsert_note(self, note: Note) -> None:
        with self._db.transaction() as conn:
            ids = self._upsert_note_recursive(conn, note)
        if ids:
            self.events.emit(NotesUpsertedEvent(instance=note.instance, note_ids=tuple(ids)))

    def upsert_notes(self, notes: Sequence[Note]) -> None:
        if not notes:
            return
        by_instance: dict[str, list[str]] = {}
        with self._db.transaction() as conn:
            for note in notes:
                ids = self._upsert_note_recursive(conn, note)
                if ids:
                    by_instance.setdefault(note.instance, []).extend(ids)
        for inst, ids in by_instance.items():
            self.events.emit(NotesUpsertedEvent(instance=inst, note_ids=tuple(ids)))

    def get_note(self, instance: str, note_id: str) -> Note | None:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT instance, note_id, created_at, user_id, username,
                       renote_id, reply_id, visibility, reactions_json,
                       my_reaction, payload_json
                FROM notes
                WHERE instance = ? AND note_id = ?
                """,
                (instance, note_id),
            ).fetchone()
            if row is None:
                return None
            base = _row_to_note(row)
            return self._resolve_notes_batch(conn, instance, [base])[0]

    def set_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        notes: Sequence[Note],
        *,
        append: bool = False,
    ) -> list[str]:
        upserted_by_instance: dict[str, list[str]] = {}
        added_ids: list[str] = []
        with self._db.transaction() as conn:
            for note in notes:
                ids = self._upsert_note_recursive(conn, note)
                if ids:
                    upserted_by_instance.setdefault(note.instance, []).extend(ids)

            if not append:
                conn.execute(
                    "DELETE FROM timeline_entries WHERE instance = ? AND timeline = ?",
                    (instance, timeline.value),
                )
                pos = 0.0
                seen: set[str] = set()
                rows_to_insert: list[tuple[str, str, str, float]] = []
                for note in notes:
                    if note.id and note.id not in seen:
                        rows_to_insert.append((instance, timeline.value, note.id, pos))
                        seen.add(note.id)
                        added_ids.append(note.id)
                        pos += 1.0
                if rows_to_insert:
                    conn.executemany(
                        """
                        INSERT INTO timeline_entries (instance, timeline, note_id, position)
                        VALUES (?, ?, ?, ?)
                        """,
                        rows_to_insert,
                    )
            else:
                max_row = conn.execute(
                    """
                    SELECT MAX(position) AS max_pos
                    FROM timeline_entries
                    WHERE instance = ? AND timeline = ?
                    """,
                    (instance, timeline.value),
                ).fetchone()
                pos = float(max_row["max_pos"]) + 1.0 if max_row and max_row["max_pos"] is not None else 0.0
                for note in notes:
                    if not note.id:
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO timeline_entries
                            (instance, timeline, note_id, position)
                        VALUES (?, ?, ?, ?)
                        """,
                        (instance, timeline.value, note.id, pos),
                    )
                    if cur.rowcount > 0:
                        added_ids.append(note.id)
                        pos += 1.0

            ordered_ids = [
                str(r["note_id"])
                for r in conn.execute(
                    """
                    SELECT note_id
                    FROM timeline_entries
                    WHERE instance = ? AND timeline = ?
                    ORDER BY position ASC
                    """,
                    (instance, timeline.value),
                ).fetchall()
            ]

        for inst, ids in upserted_by_instance.items():
            self.events.emit(NotesUpsertedEvent(instance=inst, note_ids=tuple(ids)))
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
        with self._db.transaction() as conn:
            upserted_ids = self._upsert_note_recursive(conn, note)
            conn.execute(
                """
                DELETE FROM timeline_entries
                WHERE instance = ? AND timeline = ? AND note_id = ?
                """,
                (instance, timeline.value, note.id),
            )
            min_row = conn.execute(
                """
                SELECT MIN(position) AS min_pos
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                """,
                (instance, timeline.value),
            ).fetchone()
            new_pos = (
                float(min_row["min_pos"]) - 1.0
                if min_row and min_row["min_pos"] is not None
                else 0.0
            )
            if note.id:
                conn.execute(
                    """
                    INSERT INTO timeline_entries (instance, timeline, note_id, position)
                    VALUES (?, ?, ?, ?)
                    """,
                    (instance, timeline.value, note.id, new_pos),
                )
            self._prune_timeline_conn(conn, instance, timeline)
            count_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                """,
                (instance, timeline.value),
            ).fetchone()
            total = int(count_row["cnt"]) if count_row is not None else 0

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
                total_count=total,
            )
        )

    def get_timeline_notes(
        self,
        instance: str,
        timeline: TimelineType,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Note]:
        start = max(0, offset)
        with self._db.read() as conn:
            if limit is None and start == 0:
                rows = conn.execute(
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
                sql_limit = -1 if limit is None else max(0, limit)
                rows = conn.execute(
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
                    (instance, timeline.value, sql_limit, start),
                ).fetchall()
            if not rows:
                return []
            base_notes = [_row_to_note(r) for r in rows]
            return self._resolve_notes_batch(conn, instance, base_notes)

    def get_timeline_count(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                """,
                (instance, timeline.value),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def get_timeline_index(
        self,
        instance: str,
        timeline: TimelineType,
        note_id: str,
    ) -> int | None:
        with self._db.read() as conn:
            pos_row = conn.execute(
                """
                SELECT position
                FROM timeline_entries
                WHERE instance = ? AND timeline = ? AND note_id = ?
                """,
                (instance, timeline.value, note_id),
            ).fetchone()
            if pos_row is None:
                return None
            idx_row = conn.execute(
                """
                SELECT COUNT(*) AS idx
                FROM timeline_entries
                WHERE instance = ? AND timeline = ? AND position < ?
                """,
                (instance, timeline.value, pos_row["position"]),
            ).fetchone()
        return int(idx_row["idx"]) if idx_row is not None else None

    def get_oldest_timeline_note_id(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> str | None:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT note_id
                FROM timeline_entries
                WHERE instance = ? AND timeline = ?
                ORDER BY position DESC
                LIMIT 1
                """,
                (instance, timeline.value),
            ).fetchone()
        return str(row["note_id"]) if row is not None else None

    def gc_orphan_notes(self, instance: str) -> int:
        """Delete notes no longer referenced by any timeline entry, notification, or nested link."""
        with self._db.transaction() as conn:
            return self._gc_orphan_notes_conn(conn, instance)

    def _prune_timeline_conn(
        self,
        conn: sqlite3.Connection,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        max_entries = self._max_timeline_entries
        if max_entries is None:
            return 0
        cur = conn.execute(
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
        pruned = cur.rowcount if cur.rowcount > 0 else 0
        if pruned > 0:
            self._pruned_since_gc += pruned
            gc_interval = min(_GC_PRUNE_INTERVAL, max(1, max_entries // 2))
            if self._pruned_since_gc >= gc_interval:
                self._pruned_since_gc = 0
                self._gc_orphan_notes_conn(conn, instance)
        return pruned

    @staticmethod
    def _gc_orphan_notes_conn(conn: sqlite3.Connection, instance: str) -> int:
        cur = conn.execute(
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
        return cur.rowcount if cur.rowcount > 0 else 0

    def clear_timeline(
        self,
        instance: str,
        timeline: TimelineType | None = None,
    ) -> None:
        if timeline is not None:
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
            tl_rows = conn.execute(
                "SELECT DISTINCT timeline FROM timeline_entries WHERE instance = ?",
                (instance,),
            ).fetchall()
            conn.execute(
                "DELETE FROM timeline_entries WHERE instance = ?",
                (instance,),
            )
        for row in tl_rows:
            try:
                tl = TimelineType(str(row["timeline"]))
            except ValueError:
                continue
            self.events.emit(
                TimelineUpdatedEvent(instance=instance, timeline=tl, note_ids=())
            )

    def update_note_reactions(
        self,
        instance: str,
        note_id: str,
        reactions: dict[str, int],
        *,
        my_reaction: str | None = None,
        update_my_reaction: bool = False,
    ) -> Note | None:
        reactions_json = json.dumps(dict(reactions), ensure_ascii=False, separators=(",", ":"))
        with self._db.transaction() as conn:
            if update_my_reaction:
                cur = conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?, my_reaction = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, my_reaction, instance, note_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, instance, note_id),
                )
            if cur.rowcount == 0:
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
        my_reaction: str | None = None,
        update_my_reaction: bool = False,
    ) -> Note | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                SELECT reactions_json
                FROM notes
                WHERE instance = ? AND note_id = ?
                """,
                (instance, note_id),
            ).fetchone()
            if row is None:
                return None
            current = json.loads(row["reactions_json"])
            updated_reactions: dict[str, int] = {
                str(k): int(v)
                for k, v in current.items()
                if isinstance(v, int) and not isinstance(v, bool)
            }
            new_count = updated_reactions.get(reaction, 0) + delta
            if new_count > 0:
                updated_reactions[reaction] = new_count
            else:
                updated_reactions.pop(reaction, None)
            reactions_json = json.dumps(
                updated_reactions, ensure_ascii=False, separators=(",", ":")
            )
            if update_my_reaction:
                conn.execute(
                    """
                    UPDATE notes
                    SET reactions_json = ?, my_reaction = ?
                    WHERE instance = ? AND note_id = ?
                    """,
                    (reactions_json, my_reaction, instance, note_id),
                )
            else:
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
        affected_tls: list[tuple[TimelineType, tuple[str, ...]]] = []
        with self._db.transaction() as conn:
            tl_rows = conn.execute(
                """
                SELECT DISTINCT timeline
                FROM timeline_entries
                WHERE instance = ? AND note_id = ?
                """,
                (instance, note_id),
            ).fetchall()
            cur_note = conn.execute(
                "DELETE FROM notes WHERE instance = ? AND note_id = ?",
                (instance, note_id),
            )
            cur_tl = conn.execute(
                "DELETE FROM timeline_entries WHERE instance = ? AND note_id = ?",
                (instance, note_id),
            )
            removed = cur_note.rowcount > 0 or cur_tl.rowcount > 0
            for row in tl_rows:
                try:
                    tl = TimelineType(str(row["timeline"]))
                except ValueError:
                    continue
                rem_rows = conn.execute(
                    """
                    SELECT note_id
                    FROM timeline_entries
                    WHERE instance = ? AND timeline = ?
                    ORDER BY position ASC
                    """,
                    (instance, tl.value),
                ).fetchall()
                affected_tls.append((tl, tuple(str(r["note_id"]) for r in rem_rows)))

        if removed:
            self.events.emit(NotesDeletedEvent(instance=instance, note_ids=(note_id,)))
            for tl, ids_tuple in affected_tls:
                self.events.emit(
                    TimelineUpdatedEvent(
                        instance=instance,
                        timeline=tl,
                        note_ids=ids_tuple,
                        operation="delete",
                        total_count=len(ids_tuple),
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
        stored_ids: list[str] = []
        if _depth < 3:
            if note.renote is not None:
                stored_ids.extend(self._upsert_note_recursive(conn, note.renote, _depth=_depth + 1))
            if note.reply is not None:
                stored_ids.extend(self._upsert_note_recursive(conn, note.reply, _depth=_depth + 1))
        if note.id:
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
                    json.dumps(dict(note.reactions), ensure_ascii=False, separators=(",", ":")),
                    note.my_reaction,
                    _serialize_note_payload(note),
                ),
            )
            stored_ids.append(note.id)
        return stored_ids

    def _resolve_notes_batch(
        self,
        conn: sqlite3.Connection,
        instance: str,
        top_notes: list[Note],
    ) -> list[Note]:
        cache: dict[str, Note] = {n.id: n for n in top_notes}
        frontier = list(top_notes)

        for _ in range(3):
            missing: set[str] = set()
            for n in frontier:
                if n.renote_id and n.renote_id not in cache:
                    missing.add(n.renote_id)
                if n.reply_id and n.reply_id not in cache:
                    missing.add(n.reply_id)
            if not missing:
                break
            fetched = self._fetch_notes_by_ids(conn, instance, missing)
            if not fetched:
                break
            cache.update(fetched)
            frontier = list(fetched.values())

        def _attach(note: Note, depth: int) -> Note:
            if depth >= 3:
                return note
            renote = (
                _attach(cache[note.renote_id], depth + 1)
                if (note.renote_id and note.renote_id in cache)
                else note.renote
            )
            reply = (
                _attach(cache[note.reply_id], depth + 1)
                if (note.reply_id and note.reply_id in cache)
                else note.reply
            )
            if renote is note.renote and reply is note.reply:
                return note
            return replace(note, renote=renote, reply=reply)

        return [_attach(n, 0) for n in top_notes]

    @staticmethod
    def _fetch_notes_by_ids(
        conn: sqlite3.Connection,
        instance: str,
        note_ids: set[str],
    ) -> dict[str, Note]:
        if not note_ids:
            return {}
        ids_list = list(note_ids)
        result: dict[str, Note] = {}
        chunk_size = 500
        for start in range(0, len(ids_list), chunk_size):
            chunk = ids_list[start : start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT instance, note_id, created_at, user_id, username,
                       renote_id, reply_id, visibility, reactions_json,
                       my_reaction, payload_json
                FROM notes
                WHERE instance = ? AND note_id IN ({placeholders})
                """,
                [instance, *chunk],
            ).fetchall()
            for row in rows:
                note = _row_to_note(row)
                result[note.id] = note
        return result


class SqliteEmojiStore:
    """SQLite-backed EmojiStore with indexed prefix search for large emoji catalogs."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db
        self.events = EventDispatcher[StoreEvent]()

    def set_emojis(self, instance: str, emojis: Sequence[Emoji]) -> None:
        deduped: list[Emoji] = []
        seen: set[str] = set()
        for emoji in emojis:
            if emoji.name and emoji.name not in seen:
                deduped.append(emoji)
                seen.add(emoji.name)

        rows = [
            (
                instance,
                emoji.name,
                emoji.name.lower(),
                emoji.category,
                emoji.category.lower() if emoji.category is not None else None,
                json.dumps(list(emoji.aliases), ensure_ascii=False, separators=(",", ":")),
                _ALIAS_SEP.join(a.lower() for a in emoji.aliases),
                emoji.url,
                idx,
            )
            for idx, emoji in enumerate(deduped)
        ]

        with self._db.transaction() as conn:
            conn.execute("DELETE FROM emojis WHERE instance = ?", (instance,))
            if rows:
                conn.executemany(
                    """
                    INSERT INTO emojis (
                        instance, name, name_lower, category, category_lower,
                        aliases_json, aliases_lower, url, sort_order
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

        self.events.emit(EmojisUpdatedEvent(instance=instance, count=len(deduped)))

    def get_emojis(self, instance: str) -> list[Emoji]:
        with self._db.read() as conn:
            rows = conn.execute(
                """
                SELECT name, category, aliases_json, url
                FROM emojis
                WHERE instance = ?
                ORDER BY sort_order ASC
                """,
                (instance,),
            ).fetchall()
        return [self._row_to_emoji(instance, row) for row in rows]

    def search_emojis(
        self,
        instance: str,
        query: str,
        *,
        limit: int = 50,
    ) -> list[Emoji]:
        if limit <= 0:
            return []
        needle = query.strip().lower()
        with self._db.read() as conn:
            if not needle:
                rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ?
                    ORDER BY sort_order ASC
                    LIMIT ?
                    """,
                    (instance, limit),
                ).fetchall()
                return [self._row_to_emoji(instance, row) for row in rows]

            upper = _prefix_upper_bound(needle)
            if upper is not None:
                prefix_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ? AND name_lower >= ? AND name_lower < ?
                    ORDER BY name_lower ASC
                    LIMIT ?
                    """,
                    (instance, needle, upper, limit),
                ).fetchall()
            else:
                prefix_rows = conn.execute(
                    """
                    SELECT name, category, aliases_json, url
                    FROM emojis
                    WHERE instance = ? AND instr(name_lower, ?) = 1
                    ORDER BY name_lower ASC
                    LIMIT ?
                    """,
                    (instance, needle, limit),
                ).fetchall()

            results = [self._row_to_emoji(instance, row) for row in prefix_rows]
            remaining = limit - len(results)
            if remaining <= 0:
                return results

            if upper is not None:
                contains_rows = conn.execute(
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
                    (instance, needle, upper, needle, needle, needle, remaining),
                ).fetchall()
            else:
                contains_rows = conn.execute(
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
                    (instance, needle, needle, needle, needle, remaining),
                ).fetchall()

            results.extend(self._row_to_emoji(instance, row) for row in contains_rows)
            return results

    @staticmethod
    def _row_to_emoji(instance: str, row: sqlite3.Row) -> Emoji:
        raw_aliases = json.loads(row["aliases_json"])
        aliases = (
            tuple(str(a) for a in raw_aliases if isinstance(a, str))
            if isinstance(raw_aliases, list)
            else ()
        )
        return Emoji(
            name=str(row["name"]),
            instance=instance,
            category=row["category"],
            aliases=aliases,
            url=row["url"],
        )


class SqliteNotificationStore:
    """SQLite-backed NotificationStore implementing the `NotificationStore` protocol."""

    def __init__(
        self,
        db: SqliteDatabase,
        note_store: NoteStore | None = None,
        *,
        max_notifications: int | None = _UNSET,
    ) -> None:
        self._db = db
        self._note_store = note_store
        if max_notifications is _UNSET:
            self._max_notifications: int | None = (
                DEFAULT_MEMORY_MAX_NOTIFICATIONS if db.is_memory else None
            )
        else:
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
        copied = list(notifications)
        if self._note_store is not None:
            embedded_notes = [n.note for n in copied if n.note is not None]
            if embedded_notes:
                self._note_store.upsert_notes(embedded_notes)

        added_ids: list[str] = []
        with self._db.transaction() as conn:
            if not append:
                conn.execute("DELETE FROM notifications WHERE instance = ?", (instance,))
                seen: set[str] = set()
                rows: list[tuple[Any, ...]] = []
                pos = 0.0
                for item in copied:
                    if item.id and item.id not in seen:
                        rows.append(self._notification_row_tuple(instance, item, pos))
                        seen.add(item.id)
                        added_ids.append(item.id)
                        pos += 1.0
                if rows:
                    conn.executemany(
                        """
                        INSERT INTO notifications (
                            instance, notification_id, created_at, type, raw_type,
                            note_id, reaction, position, payload_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
            else:
                max_row = conn.execute(
                    "SELECT MAX(position) AS max_pos FROM notifications WHERE instance = ?",
                    (instance,),
                ).fetchone()
                pos = (
                    float(max_row["max_pos"]) + 1.0
                    if max_row and max_row["max_pos"] is not None
                    else 0.0
                )
                for item in copied:
                    if not item.id:
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO notifications (
                            instance, notification_id, created_at, type, raw_type,
                            note_id, reaction, position, payload_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        self._notification_row_tuple(instance, item, pos),
                    )
                    if cur.rowcount > 0:
                        added_ids.append(item.id)
                        pos += 1.0

            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM notifications WHERE instance = ?",
                (instance,),
            ).fetchone()
            total = int(count_row["cnt"]) if count_row is not None else 0

        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=total,
                operation="append" if append else "replace",
                added_ids=tuple(added_ids),
            )
        )

    def prepend_notification(
        self,
        instance: str,
        notification: Notification,
    ) -> None:
        if self._note_store is not None and notification.note is not None:
            self._note_store.upsert_note(notification.note)

        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM notifications WHERE instance = ? AND notification_id = ?",
                (instance, notification.id),
            )
            min_row = conn.execute(
                "SELECT MIN(position) AS min_pos FROM notifications WHERE instance = ?",
                (instance,),
            ).fetchone()
            new_pos = (
                float(min_row["min_pos"]) - 1.0
                if min_row and min_row["min_pos"] is not None
                else 0.0
            )
            if notification.id:
                conn.execute(
                    """
                    INSERT INTO notifications (
                        instance, notification_id, created_at, type, raw_type,
                        note_id, reaction, position, payload_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    self._notification_row_tuple(instance, notification, new_pos),
                )
            if self._max_notifications is not None:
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
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM notifications WHERE instance = ?",
                (instance,),
            ).fetchone()
            total = int(count_row["cnt"]) if count_row is not None else 0

        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=total,
                operation="prepend",
                added_ids=(notification.id,) if notification.id else (),
            )
        )

    def get_notifications(
        self,
        instance: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        types: Collection[NotificationType] | None = None,
    ) -> list[Notification]:
        start = max(0, offset)
        params: list[Any] = [instance]
        where_clause = "WHERE instance = ?"
        if types is not None:
            type_values = [t.value for t in types]
            if not type_values:
                return []
            placeholders = ",".join("?" for _ in type_values)
            where_clause += f" AND type IN ({placeholders})"
            params.extend(type_values)

        limit_clause = ""
        if limit is not None or start > 0:
            sql_limit = -1 if limit is None else max(0, limit)
            limit_clause = "LIMIT ? OFFSET ?"
            params.extend([sql_limit, start])

        with self._db.read() as conn:
            rows = conn.execute(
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

        result: list[Notification] = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            raw_user = payload.get("user")
            user = _deserialize_user(raw_user) if isinstance(raw_user, Mapping) else None

            note: Note | None = None
            note_id = row["note_id"]
            if note_id and self._note_store is not None:
                note = self._note_store.get_note(instance, str(note_id))
            if note is None:
                raw_fallback = payload.get("note_fallback")
                if isinstance(raw_fallback, Mapping):
                    note = _deserialize_note_full(instance, raw_fallback)

            raw = payload.get("raw")
            result.append(
                Notification(
                    id=str(row["notification_id"]),
                    instance=str(row["instance"]),
                    created_at=str(row["created_at"]),
                    type=NotificationType.parse(row["type"]),
                    raw_type=str(row["raw_type"]),
                    user=user,
                    note=note,
                    reaction=row["reaction"],
                    raw=dict(raw) if isinstance(raw, Mapping) else {},
                )
            )
        return result

    def get_notification_count(
        self,
        instance: str,
        *,
        types: Collection[NotificationType] | None = None,
    ) -> int:
        params: list[Any] = [instance]
        where_clause = "WHERE instance = ?"
        if types is not None:
            type_values = [t.value for t in types]
            if not type_values:
                return 0
            placeholders = ",".join("?" for _ in type_values)
            where_clause += f" AND type IN ({placeholders})"
            params.extend(type_values)
        with self._db.read() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM notifications {where_clause}",
                params,
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def get_notification_index(
        self,
        instance: str,
        notification_id: str,
        *,
        types: Collection[NotificationType] | None = None,
    ) -> int | None:
        with self._db.read() as conn:
            pos_row = conn.execute(
                """
                SELECT position, type
                FROM notifications
                WHERE instance = ? AND notification_id = ?
                """,
                (instance, notification_id),
            ).fetchone()
            if pos_row is None:
                return None
            params: list[Any] = [instance, pos_row["position"]]
            where_clause = "WHERE instance = ? AND position < ?"
            if types is not None:
                type_values = [t.value for t in types]
                if str(pos_row["type"]) not in type_values:
                    return None
                placeholders = ",".join("?" for _ in type_values)
                where_clause += f" AND type IN ({placeholders})"
                params.extend(type_values)
            idx_row = conn.execute(
                f"SELECT COUNT(*) AS idx FROM notifications {where_clause}",
                params,
            ).fetchone()
        return int(idx_row["idx"]) if idx_row is not None else None

    def get_oldest_notification_id(self, instance: str) -> str | None:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT notification_id
                FROM notifications
                WHERE instance = ?
                ORDER BY position DESC
                LIMIT 1
                """,
                (instance,),
            ).fetchone()
        return str(row["notification_id"]) if row is not None else None

    def clear(self, instance: str | None = None) -> None:
        if instance is None:
            with self._db.transaction() as conn:
                inst_rows = conn.execute("SELECT DISTINCT instance FROM notifications").fetchall()
                conn.execute("DELETE FROM notifications")
            for row in inst_rows:
                self.events.emit(
                    NotificationsUpdatedEvent(
                        instance=str(row["instance"]),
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
        notif: Notification,
        position: float,
    ) -> tuple[Any, ...]:
        payload: dict[str, Any] = {}
        if notif.user is not None:
            payload["user"] = _serialize_user(notif.user)
        if notif.note is not None:
            payload["note_fallback"] = _serialize_note_full(notif.note)
        if notif.raw:
            trimmed = {k: v for k, v in notif.raw.items() if k not in ("note", "user")}
            if trimmed:
                payload["raw"] = trimmed
        return (
            instance,
            notif.id,
            notif.created_at,
            notif.type.value,
            notif.raw_type,
            notif.note.id if notif.note is not None else None,
            notif.reaction,
            position,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )
