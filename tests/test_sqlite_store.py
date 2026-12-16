from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from textual.widgets import Select

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import (
    DATA_DIR_ENV,
    DB_PATH_ENV,
    ConfigRepository,
    get_data_dir,
    get_db_path,
)
from mist.model.domain import (
    BadgeRole,
    Emoji,
    FileAttachment,
    Note,
    Notification,
    NotificationType,
    StorageMode,
    TimelineType,
    User,
    Visibility,
)
from mist.model.errors import ErrorCode, MistError
from mist.model.sqlite_store import (
    SqliteDatabase,
    SqliteEmojiStore,
    SqliteNoteStore,
    SqliteNotificationStore,
)
from mist.model.store import (
    NotesDeletedEvent,
    NotesUpsertedEvent,
    StoreEvent,
    TimelineUpdatedEvent,
)
from mist.view.tui.app import MistTuiApp
from mist.viewmodel.base import InfoFeedbackEvent


def _make_note(
    note_id: str,
    text: str | None,
    *,
    instance: str = "misskey.io",
    reactions: dict[str, int] | None = None,
    renote: Note | None = None,
    reply: Note | None = None,
    visibility: Visibility = Visibility.PUBLIC,
) -> Note:
    return Note(
        id=note_id,
        instance=instance,
        created_at="2026-01-01T00:00:00Z",
        user=User(
            id="u1",
            username="alice",
            name="Alice",
            is_cat=True,
            badge_roles=(BadgeRole(name="Admin"),),
        ),
        text=text,
        visibility=visibility,
        renote_id=renote.id if renote is not None else None,
        renote=renote,
        reply_id=reply.id if reply is not None else None,
        reply=reply,
        files=(FileAttachment(id="f1", name="pic.png", type="image/png"),),
        reactions=dict(reactions or {}),
        renote_count=2,
        replies_count=1,
        raw={"id": note_id, "customForkField": "preserved"},
    )


@pytest.mark.parametrize("mode", ["memory", "file"])
def test_sqlite_note_store_parity_nested_updates_and_isolation(
    tmp_path: Path,
    mode: str,
) -> None:
    db = SqliteDatabase(":memory:" if mode == "memory" else tmp_path / "notes.db")
    try:
        store = SqliteNoteStore(db)
        events: list[StoreEvent] = []
        store.events.subscribe(events.append)

        base = _make_note("n_base", "original", reactions={"👍": 1})
        reply_note = _make_note("n_reply", "replying", reply=base)
        renote_note = _make_note("n_rn", None, renote=base)

        ids = store.set_timeline("misskey.io", TimelineType.HOME, [renote_note, reply_note])
        assert ids == ["n_rn", "n_reply"]

        # Centralized reaction update propagates to renote & reply resolution
        updated = store.apply_reaction_delta(
            "misskey.io",
            "n_base",
            ":blobcat:",
            +2,
            my_reaction=":blobcat:",
            update_my_reaction=True,
        )
        assert updated is not None
        assert updated.reactions == {"👍": 1, ":blobcat:": 2}
        assert updated.my_reaction == ":blobcat:"

        tl_notes = store.get_timeline_notes("misskey.io", TimelineType.HOME)
        assert [n.id for n in tl_notes] == ["n_rn", "n_reply"]
        assert tl_notes[0].renote is not None
        assert tl_notes[0].renote.reactions == {"👍": 1, ":blobcat:": 2}
        assert tl_notes[0].renote.my_reaction == ":blobcat:"
        assert tl_notes[0].renote.user.is_cat is True
        assert tl_notes[0].renote.user.badge_roles == (BadgeRole(name="Admin"),)
        assert tl_notes[0].renote.raw.get("customForkField") == "preserved"
        assert tl_notes[1].reply is not None
        assert tl_notes[1].reply.reactions == {"👍": 1, ":blobcat:": 2}

        # Append deduplicates existing IDs and preserves order
        older = _make_note("n_old", "older note")
        ids_appended = store.set_timeline(
            "misskey.io",
            TimelineType.HOME,
            [reply_note, older],
            append=True,
        )
        assert ids_appended == ["n_rn", "n_reply", "n_old"]

        # Prepend moves new/existing note to top
        live = _make_note("n_live", "live note")
        store.prepend_timeline_note("misskey.io", TimelineType.HOME, live)
        store.prepend_timeline_note("misskey.io", TimelineType.HOME, older)
        assert [n.id for n in store.get_timeline_notes("misskey.io", TimelineType.HOME)] == [
            "n_old",
            "n_live",
            "n_rn",
            "n_reply",
        ]

        # Multi-instance isolation for identical note IDs
        other_inst_note = _make_note("n_live", "other instance", instance="example.org")
        store.set_timeline("example.org", TimelineType.LOCAL, [other_inst_note])
        assert store.get_note("misskey.io", "n_live").text == "live note"  # type: ignore[union-attr]
        assert store.get_note("example.org", "n_live").text == "other instance"  # type: ignore[union-attr]

        # Delete removes note from store & timelines and emits NotesDeletedEvent + TimelineUpdatedEvent
        events.clear()
        assert store.delete_note("misskey.io", "n_live") is True
        assert store.get_note("misskey.io", "n_live") is None
        assert store.get_note("example.org", "n_live") is not None
        assert any(isinstance(e, NotesDeletedEvent) and e.note_ids == ("n_live",) for e in events)
        assert any(
            isinstance(e, TimelineUpdatedEvent)
            and e.timeline == TimelineType.HOME
            and "n_live" not in e.note_ids
            for e in events
        )
        assert store.delete_note("misskey.io", "does_not_exist") is False

        # Clear timeline
        store.clear_timeline("misskey.io")
        assert store.get_timeline_notes("misskey.io", TimelineType.HOME) == []
        assert len(store.get_timeline_notes("example.org", TimelineType.LOCAL)) == 1
    finally:
        db.close()


@pytest.mark.parametrize("mode", ["memory", "file"])
def test_sqlite_emoji_and_notification_stores(tmp_path: Path, mode: str) -> None:
    db = SqliteDatabase(":memory:" if mode == "memory" else tmp_path / "stores.db")
    try:
        note_store = SqliteNoteStore(db)
        emoji_store = SqliteEmojiStore(db)
        notif_store = SqliteNotificationStore(db, note_store=note_store)

        emoji_store.set_emojis(
            "misskey.io",
            [
                Emoji(name="blobcat_happy", instance="misskey.io", category="cats", aliases=("joy",)),
                Emoji(name="happy_cat", instance="misskey.io", category="cats", aliases=("smile",)),
                Emoji(name="percent_100%", instance="misskey.io", category="symbols", aliases=("pct",)),
                Emoji(name="blobcat_happy", instance="misskey.io", category="dup"),  # duplicate name
            ],
        )
        assert len(emoji_store.get_emojis("misskey.io")) == 3

        # Prefix match comes first, followed by contains/alias/category matches
        res = emoji_store.search_emojis("misskey.io", "happy")
        assert [e.name for e in res] == ["happy_cat", "blobcat_happy"]

        # Alias and category search work cleanly
        assert [e.name for e in emoji_store.search_emojis("misskey.io", "joy")] == ["blobcat_happy"]
        assert len(emoji_store.search_emojis("misskey.io", "cats")) == 2

        # SQL LIKE wildcard chars (% and _) are treated literally
        assert [e.name for e in emoji_store.search_emojis("misskey.io", "100%")] == ["percent_100%"]

        # Notifications resolve embedded notes from centralized NoteStore
        target_note = _make_note("n_ntf", "notification target", reactions={"❤️": 1})
        n1 = Notification(
            id="ntf1",
            instance="misskey.io",
            created_at="2026-01-01T00:00:00Z",
            type=NotificationType.REACTION,
            raw_type="reaction",
            user=User(id="u2", username="bob", name="Bob"),
            note=target_note,
            reaction="❤️",
        )
        n2 = Notification(
            id="ntf2",
            instance="misskey.io",
            created_at="2026-01-01T00:01:00Z",
            type=NotificationType.FOLLOW,
            raw_type="follow",
            user=User(id="u3", username="carol", name="Carol"),
        )
        notif_store.set_notifications("misskey.io", [n1])
        notif_store.set_notifications("misskey.io", [n1, n2], append=True)
        assert [n.id for n in notif_store.get_notifications("misskey.io")] == ["ntf1", "ntf2"]

        # Live reaction update in NoteStore automatically reflects in NotificationStore
        note_store.apply_reaction_delta("misskey.io", "n_ntf", "🎉", +1)
        resolved = notif_store.get_notifications("misskey.io")
        assert resolved[0].note is not None
        assert resolved[0].note.reactions == {"❤️": 1, "🎉": 1}

        # Prepend notification puts new arrival at index 0
        n_live = Notification(
            id="ntf_live",
            instance="misskey.io",
            created_at="2026-01-01T00:05:00Z",
            type=NotificationType.MENTION,
            raw_type="mention",
            user=User(id="u4", username="dave"),
        )
        notif_store.prepend_notification("misskey.io", n_live)
        assert [n.id for n in notif_store.get_notifications("misskey.io")] == [
            "ntf_live",
            "ntf1",
            "ntf2",
        ]

        notif_store.clear("misskey.io")
        assert notif_store.get_notifications("misskey.io") == []
    finally:
        db.close()


def test_sqlite_file_persistence_survives_close_and_reopen(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "persist.db"

    db1 = SqliteDatabase(db_file)
    with db1.read() as conn:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(journal).lower() == "wal"

    ns1 = SqliteNoteStore(db1)
    es1 = SqliteEmojiStore(db1)
    nfs1 = SqliteNotificationStore(db1, note_store=ns1)

    n1 = _make_note("p1", "persisted note 1", reactions={"👍": 3})
    n2 = _make_note("p2", "persisted note 2")
    ns1.set_timeline("misskey.io", TimelineType.LOCAL, [n1, n2])
    es1.set_emojis(
        "misskey.io",
        [Emoji(name="blobfox", instance="misskey.io", category="foxes", aliases=("fox",))],
    )
    nfs1.set_notifications(
        "misskey.io",
        [
            Notification(
                id="pn1",
                instance="misskey.io",
                created_at="2026-01-01T00:00:00Z",
                type=NotificationType.REPLY,
                raw_type="reply",
                user=User(id="u2", username="bob"),
                note=n1,
            )
        ],
    )
    db1.close()
    assert db1.is_closed is True

    # Reopen a brand new database instance from the same file
    db2 = SqliteDatabase(db_file)
    try:
        ns2 = SqliteNoteStore(db2)
        es2 = SqliteEmojiStore(db2)
        nfs2 = SqliteNotificationStore(db2, note_store=ns2)

        tl = ns2.get_timeline_notes("misskey.io", TimelineType.LOCAL)
        assert [n.id for n in tl] == ["p1", "p2"]
        assert tl[0].reactions == {"👍": 3}

        emojis = es2.search_emojis("misskey.io", "blob")
        assert [e.name for e in emojis] == ["blobfox"]

        notifs = nfs2.get_notifications("misskey.io")
        assert len(notifs) == 1
        assert notifs[0].note is not None
        assert notifs[0].note.text == "persisted note 1"
    finally:
        db2.close()


def test_sqlite_emoji_store_large_catalog_uses_index_and_is_fast() -> None:
    db = SqliteDatabase(":memory:")
    try:
        store = SqliteEmojiStore(db)
        catalog = [
            Emoji(
                name=f"emoji_{i:05d}",
                instance="misskey.io",
                category=f"cat_{i % 20}",
                aliases=(f"alias_{i}",),
            )
            for i in range(5000)
        ]
        catalog.append(
            Emoji(
                name="blobcat_super_special",
                instance="misskey.io",
                category="special_cats",
                aliases=("supercat",),
            )
        )
        store.set_emojis("misskey.io", catalog)

        # Verify SQLite uses the B-tree index for prefix range scans
        with db.read() as conn:
            plan_rows = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT name, category, aliases_json, url
                FROM emojis
                WHERE instance = ? AND name_lower >= ? AND name_lower < ?
                ORDER BY name_lower ASC
                LIMIT 50
                """,
                ("misskey.io", "emoji_04", "emoji_05"),
            ).fetchall()
        plan_text = " ".join(str(r["detail"]) for r in plan_rows)
        assert "idx_emojis_instance_name_lower" in plan_text

        t0 = time.perf_counter()
        prefix_res = store.search_emojis("misskey.io", "emoji_049", limit=50)
        alias_res = store.search_emojis("misskey.io", "supercat", limit=50)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert len(prefix_res) == 50
        assert prefix_res[0].name == "emoji_04900"
        assert [e.name for e in alias_res] == ["blobcat_super_special"]
        assert elapsed_ms < 250.0
    finally:
        db.close()


def test_config_storage_mode_and_data_dir_env_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg = ConfigRepository(cfg_dir)
    assert cfg.storage_mode == StorageMode.SQLITE_MEMORY

    cfg.set_storage_mode(StorageMode.SQLITE_FILE)
    assert cfg.storage_mode == StorageMode.SQLITE_FILE

    reloaded = ConfigRepository(cfg_dir)
    assert reloaded.storage_mode == StorageMode.SQLITE_FILE

    with pytest.raises(MistError) as exc_info:
        reloaded.set_storage_mode("invalid_backend")
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    # Unknown value in raw config.json falls back cleanly to SQLITE_MEMORY
    raw = json.loads(reloaded.core_path.read_text(encoding="utf-8"))
    raw["storage_mode"] = "broken_value"
    reloaded.core_path.write_text(json.dumps(raw), encoding="utf-8")
    assert ConfigRepository(cfg_dir).storage_mode == StorageMode.SQLITE_MEMORY

    # Data dir & DB path overrides
    custom_data = tmp_path / "data_home"
    monkeypatch.setenv(DATA_DIR_ENV, str(custom_data))
    monkeypatch.delenv(DB_PATH_ENV, raising=False)
    assert get_data_dir() == custom_data
    assert get_db_path() == custom_data / "mist.db"

    custom_db = tmp_path / "custom" / "cache.sqlite"
    monkeypatch.setenv(DB_PATH_ENV, str(custom_db))
    assert get_db_path() == custom_db


async def test_app_model_uses_sqlite_file_mode_and_config_screen_toggles_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "app_cache.db"
    monkeypatch.setenv(DB_PATH_ENV, str(db_file))

    cfg = ConfigRepository(tmp_path / "cfg")
    cfg.set_storage_mode(StorageMode.SQLITE_FILE)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/meta":
            return httpx.Response(200, json={"name": "Test", "version": "2026"})
        if request.url.path == "/api/notes/local-timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "disk_n1",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "cached on disk",
                        "visibility": "public",
                        "user": {"id": "u1", "username": "alice", "name": "Alice"},
                    }
                ],
            )
        return httpx.Response(404)

    api1 = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    model1 = AppModel(config=cfg, api=api1)
    assert model1.database is not None
    assert model1.database.is_memory is False
    assert model1.database.path == db_file

    await model1.fetch_timeline(TimelineType.LOCAL)
    await model1.aclose()
    assert model1.database.is_closed is True
    assert db_file.exists()

    # Launch a fresh AppModel pointing at the same config & DB file -> cached note is already present
    api2 = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    model2 = AppModel(config=ConfigRepository(tmp_path / "cfg"), api=api2)
    cached = model2.note_store.get_timeline_notes("misskey.io", TimelineType.LOCAL)
    assert [n.id for n in cached] == ["disk_n1"]
    assert cached[0].text == "cached on disk"

    # ConfigScreen opens with zero spurious save events and can toggle storage mode cleanly
    app = MistTuiApp(model=model2, auto_load_timeline=False)
    info_events: list[InfoFeedbackEvent] = []
    app.config_vm.subscribe(
        lambda ev: info_events.append(ev) if isinstance(ev, InfoFeedbackEvent) else None
    )

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.open_config_screen()
        await pilot.pause()
        await pilot.pause()

        # Opening ConfigScreen must NOT emit any spurious storage/theme save toast
        assert info_events == []

        sel_storage = app.screen.query_one("#sel-storage", Select)
        assert sel_storage.value == StorageMode.SQLITE_FILE.value

        sel_storage.value = StorageMode.SQLITE_MEMORY.value
        await pilot.pause()
        assert model2.config.storage_mode == StorageMode.SQLITE_MEMORY
        assert any(ev.code == "config.storage_mode_updated" for ev in info_events)
