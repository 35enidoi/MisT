"""Store abstractions and Phase 1-2 in-memory implementations.

Keeping storage behind narrow protocols allows swapping in SQLite in Phase 3
without touching ViewModels or Views.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from mist.model.domain import Emoji, Note, Notification, NotificationType, TimelineType
from mist.model.events import EventDispatcher


@dataclass(frozen=True, slots=True)
class NotesUpsertedEvent:
    """Emitted when one or more note records are inserted or updated."""

    instance: str
    note_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NotesDeletedEvent:
    """Emitted when one or more note records are removed (e.g. via streaming)."""

    instance: str
    note_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TimelineUpdatedEvent:
    """Emitted when a timeline's ordered note ID list changes."""

    instance: str
    timeline: TimelineType
    note_ids: tuple[str, ...]
    operation: Literal["replace", "prepend", "append", "delete", "clear"] = "replace"
    added_ids: tuple[str, ...] = ()
    total_count: int | None = None


@dataclass(frozen=True, slots=True)
class EmojisUpdatedEvent:
    """Emitted when an instance's emoji catalog is refreshed."""

    instance: str
    count: int


@dataclass(frozen=True, slots=True)
class NotificationsUpdatedEvent:
    """Emitted when an instance's notification list is refreshed."""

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
    """Protocol for centralized note & timeline storage."""

    events: EventDispatcher[StoreEvent]

    def upsert_note(self, note: Note) -> None: ...

    def upsert_notes(self, notes: Sequence[Note]) -> None: ...

    def get_note(self, instance: str, note_id: str) -> Note | None: ...

    def set_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        notes: Sequence[Note],
        *,
        append: bool = False,
    ) -> list[str]: ...

    def prepend_timeline_note(
        self,
        instance: str,
        timeline: TimelineType,
        note: Note,
    ) -> None: ...

    def get_timeline_notes(
        self,
        instance: str,
        timeline: TimelineType,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Note]: ...

    def get_timeline_count(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> int: ...

    def get_timeline_index(
        self,
        instance: str,
        timeline: TimelineType,
        note_id: str,
    ) -> int | None: ...

    def get_oldest_timeline_note_id(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> str | None: ...

    def clear_timeline(
        self,
        instance: str,
        timeline: TimelineType | None = None,
    ) -> None: ...

    def update_note_reactions(
        self,
        instance: str,
        note_id: str,
        reactions: dict[str, int],
        *,
        my_reaction: str | None = None,
        update_my_reaction: bool = False,
    ) -> Note | None: ...

    def apply_reaction_delta(
        self,
        instance: str,
        note_id: str,
        reaction: str,
        delta: int,
        *,
        my_reaction: str | None = None,
        update_my_reaction: bool = False,
    ) -> Note | None: ...

    def delete_note(self, instance: str, note_id: str) -> bool: ...


class EmojiStore(Protocol):
    """Protocol for per-instance custom emoji storage and lookup."""

    events: EventDispatcher[StoreEvent]

    def set_emojis(self, instance: str, emojis: Sequence[Emoji]) -> None: ...

    def get_emojis(self, instance: str) -> list[Emoji]: ...

    def search_emojis(
        self,
        instance: str,
        query: str,
        *,
        limit: int = 50,
    ) -> list[Emoji]: ...


class NotificationStore(Protocol):
    """Protocol for per-instance notification storage."""

    events: EventDispatcher[StoreEvent]

    def set_notifications(
        self,
        instance: str,
        notifications: Sequence[Notification],
        *,
        append: bool = False,
    ) -> None: ...

    def prepend_notification(
        self,
        instance: str,
        notification: Notification,
    ) -> None: ...

    def get_notifications(
        self,
        instance: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        types: Collection[NotificationType] | None = None,
    ) -> list[Notification]: ...

    def get_notification_count(
        self,
        instance: str,
        *,
        types: Collection[NotificationType] | None = None,
    ) -> int: ...

    def get_notification_index(
        self,
        instance: str,
        notification_id: str,
        *,
        types: Collection[NotificationType] | None = None,
    ) -> int | None: ...

    def get_oldest_notification_id(self, instance: str) -> str | None: ...

    def clear(self, instance: str | None = None) -> None: ...


class InMemoryNoteStore:
    """Dictionary-backed NoteStore keyed by (instance, note_id)."""

    def __init__(self) -> None:
        self.events = EventDispatcher[StoreEvent]()
        self._notes: dict[tuple[str, str], Note] = {}
        self._timelines: dict[tuple[str, TimelineType], list[str]] = {}

    def upsert_note(self, note: Note) -> None:
        ids = self._store_note_recursive(note)
        self.events.emit(NotesUpsertedEvent(instance=note.instance, note_ids=tuple(ids)))

    def upsert_notes(self, notes: Sequence[Note]) -> None:
        if not notes:
            return
        by_instance: dict[str, list[str]] = {}
        for note in notes:
            ids = self._store_note_recursive(note)
            by_instance.setdefault(note.instance, []).extend(ids)
        for inst, ids in by_instance.items():
            self.events.emit(NotesUpsertedEvent(instance=inst, note_ids=tuple(ids)))

    def get_note(self, instance: str, note_id: str) -> Note | None:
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
        if notes:
            self.upsert_notes(notes)

        key = (instance, timeline)
        existing = list(self._timelines.get(key, [])) if append else []
        seen = set(existing)
        added_ids: list[str] = []
        for note in notes:
            if note.id and note.id not in seen:
                existing.append(note.id)
                seen.add(note.id)
                added_ids.append(note.id)

        self._timelines[key] = existing
        self.events.emit(
            TimelineUpdatedEvent(
                instance=instance,
                timeline=timeline,
                note_ids=tuple(existing),
                operation="append" if append else "replace",
                added_ids=tuple(added_ids),
                total_count=len(existing),
            )
        )
        return list(existing)

    def prepend_timeline_note(
        self,
        instance: str,
        timeline: TimelineType,
        note: Note,
    ) -> None:
        """Hook ready for Phase 3 WebSocket streaming arrivals."""
        self.upsert_note(note)
        key = (instance, timeline)
        ids = [nid for nid in self._timelines.get(key, []) if nid != note.id]
        if note.id:
            ids.insert(0, note.id)
        self._timelines[key] = ids
        self.events.emit(
            TimelineUpdatedEvent(
                instance=instance,
                timeline=timeline,
                note_ids=tuple(ids),
                operation="prepend",
                added_ids=(note.id,) if note.id else (),
                total_count=len(ids),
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
        ids = self._timelines.get((instance, timeline), [])
        start = max(0, offset)
        sliced = ids[start:] if limit is None else ids[start : start + max(0, limit)]
        resolved: list[Note] = []
        for nid in sliced:
            note = self.get_note(instance, nid)
            if note is not None:
                resolved.append(note)
        return resolved

    def get_timeline_count(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> int:
        return len(self._timelines.get((instance, timeline), ()))

    def get_timeline_index(
        self,
        instance: str,
        timeline: TimelineType,
        note_id: str,
    ) -> int | None:
        ids = self._timelines.get((instance, timeline), ())
        try:
            return ids.index(note_id)
        except ValueError:
            return None

    def get_oldest_timeline_note_id(
        self,
        instance: str,
        timeline: TimelineType,
    ) -> str | None:
        ids = self._timelines.get((instance, timeline), ())
        return ids[-1] if ids else None

    def clear_timeline(
        self,
        instance: str,
        timeline: TimelineType | None = None,
    ) -> None:
        if timeline is not None:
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

        targets = [tl for inst, tl in list(self._timelines) if inst == instance]
        for tl in targets:
            self._timelines.pop((instance, tl), None)
            self.events.emit(
                TimelineUpdatedEvent(
                    instance=instance,
                    timeline=tl,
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
        my_reaction: str | None = None,
        update_my_reaction: bool = False,
    ) -> Note | None:
        key = (instance, note_id)
        existing = self._notes.get(key)
        if existing is None:
            return None
        updated = replace(
            existing,
            reactions=dict(reactions),
            my_reaction=my_reaction if update_my_reaction else existing.my_reaction,
        )
        self._notes[key] = updated
        self.events.emit(NotesUpsertedEvent(instance=instance, note_ids=(note_id,)))
        return self._resolve_nested(updated)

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
        key = (instance, note_id)
        existing = self._notes.get(key)
        if existing is None:
            return None
        updated_reactions = dict(existing.reactions)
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
        removed = self._notes.pop((instance, note_id), None) is not None
        affected_tls: list[tuple[TimelineType, tuple[str, ...]]] = []
        for (inst, tl), ids in list(self._timelines.items()):
            if inst == instance and note_id in ids:
                filtered = [nid for nid in ids if nid != note_id]
                self._timelines[(inst, tl)] = filtered
                affected_tls.append((tl, tuple(filtered)))
                removed = True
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

    def _store_note_recursive(self, note: Note) -> list[str]:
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
        if _depth >= 3:
            return note
        renote = note.renote
        if note.renote_id is not None:
            latest_rn = self._notes.get((note.instance, note.renote_id))
            if latest_rn is not None:
                renote = self._resolve_nested(latest_rn, _depth=_depth + 1)
        reply = note.reply
        if note.reply_id is not None:
            latest_rp = self._notes.get((note.instance, note.reply_id))
            if latest_rp is not None:
                reply = self._resolve_nested(latest_rp, _depth=_depth + 1)
        if renote is note.renote and reply is note.reply:
            return note
        return replace(note, renote=renote, reply=reply)


class InMemoryEmojiStore:
    """In-memory per-instance custom emoji catalog."""

    def __init__(self) -> None:
        self.events = EventDispatcher[StoreEvent]()
        self._emojis: dict[str, list[Emoji]] = {}

    def set_emojis(self, instance: str, emojis: Sequence[Emoji]) -> None:
        copied = list(emojis)
        self._emojis[instance] = copied
        self.events.emit(EmojisUpdatedEvent(instance=instance, count=len(copied)))

    def get_emojis(self, instance: str) -> list[Emoji]:
        return list(self._emojis.get(instance, ()))

    def search_emojis(
        self,
        instance: str,
        query: str,
        *,
        limit: int = 50,
    ) -> list[Emoji]:
        catalog = self._emojis.get(instance, ())
        needle = query.strip().lower()
        if not needle:
            return list(catalog[:limit])

        prefix_matches: list[Emoji] = []
        contains_matches: list[Emoji] = []
        for emoji in catalog:
            name_lower = emoji.name.lower()
            if name_lower.startswith(needle):
                prefix_matches.append(emoji)
            elif (
                needle in name_lower
                or any(needle in alias.lower() for alias in emoji.aliases)
                or (emoji.category is not None and needle in emoji.category.lower())
            ):
                contains_matches.append(emoji)
            if len(prefix_matches) >= limit:
                break

        combined = prefix_matches + contains_matches
        return combined[:limit]


class InMemoryNotificationStore:
    """In-memory per-instance notification store."""

    def __init__(self, note_store: NoteStore | None = None) -> None:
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
        copied = list(notifications)
        if self._note_store is not None:
            embedded_notes = [n.note for n in copied if n.note is not None]
            if embedded_notes:
                self._note_store.upsert_notes(embedded_notes)
        added_ids: list[str] = []
        if append:
            existing = list(self._notifications.get(instance, ()))
            seen = {n.id for n in existing}
            for item in copied:
                if item.id and item.id not in seen:
                    existing.append(item)
                    seen.add(item.id)
                    added_ids.append(item.id)
            merged = existing
        else:
            seen_replace: set[str] = set()
            merged = []
            for item in copied:
                if item.id and item.id not in seen_replace:
                    merged.append(item)
                    seen_replace.add(item.id)
                    added_ids.append(item.id)
        self._notifications[instance] = merged
        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=len(merged),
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
        existing = [
            item for item in self._notifications.get(instance, ()) if item.id != notification.id
        ]
        if notification.id:
            existing.insert(0, notification)
        self._notifications[instance] = existing
        self.events.emit(
            NotificationsUpdatedEvent(
                instance=instance,
                count=len(existing),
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
        items = self._notifications.get(instance, ())
        if types is not None:
            allowed = set(types)
            items = [item for item in items if item.type in allowed]
        start = max(0, offset)
        sliced = list(items[start:]) if limit is None else list(items[start : start + max(0, limit)])
        if self._note_store is None:
            return sliced
        resolved: list[Notification] = []
        for item in sliced:
            if item.note is not None:
                latest = self._note_store.get_note(instance, item.note.id)
                if latest is not None and latest is not item.note:
                    item = replace(item, note=latest)
            resolved.append(item)
        return resolved

    def get_notification_count(
        self,
        instance: str,
        *,
        types: Collection[NotificationType] | None = None,
    ) -> int:
        items = self._notifications.get(instance, ())
        if types is None:
            return len(items)
        allowed = set(types)
        return sum(1 for item in items if item.type in allowed)

    def get_notification_index(
        self,
        instance: str,
        notification_id: str,
        *,
        types: Collection[NotificationType] | None = None,
    ) -> int | None:
        items = self._notifications.get(instance, ())
        allowed = set(types) if types is not None else None
        idx = 0
        for item in items:
            if allowed is not None and item.type not in allowed:
                continue
            if item.id == notification_id:
                return idx
            idx += 1
        return None

    def get_oldest_notification_id(self, instance: str) -> str | None:
        items = self._notifications.get(instance, ())
        return items[-1].id if items else None

    def clear(self, instance: str | None = None) -> None:
        if instance is None:
            instances = list(self._notifications)
            self._notifications.clear()
            for inst in instances:
                self.events.emit(
                    NotificationsUpdatedEvent(instance=inst, count=0, operation="clear")
                )
        else:
            self._notifications.pop(instance, None)
            self.events.emit(
                NotificationsUpdatedEvent(instance=instance, count=0, operation="clear")
            )
