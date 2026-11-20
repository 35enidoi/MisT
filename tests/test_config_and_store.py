import os
import stat
from pathlib import Path

import pytest

from mist.model.config import CONFIG_DIR_ENV, ConfigChangedEvent, ConfigRepository, get_config_dir
from mist.model.domain import Emoji, Note, Notification, NotificationType, TimelineType, User
from mist.model.errors import ErrorCode, MistError
from mist.model.store import (
    InMemoryEmojiStore,
    InMemoryNoteStore,
    InMemoryNotificationStore,
    TimelineUpdatedEvent,
)


def test_config_dir_env_override(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv(CONFIG_DIR_ENV, str(tmp_path))
    assert get_config_dir() == tmp_path


def test_config_repository_account_crud_and_persistence(tmp_path: Path) -> None:
    repo = ConfigRepository(config_dir=tmp_path)
    events: list[ConfigChangedEvent] = []
    repo.events.subscribe(events.append)

    acc1 = repo.add_account(
        instance="https://Misskey.IO/",
        token="secret-token-1",
        name="Alice",
        username="alice",
        reaction_deck=["👍"],
    )
    assert acc1.instance == "misskey.io"
    assert len(repo.accounts) == 1

    repo.set_default_account(acc1.account_id)
    repo.set_lang("en")
    repo.update_account(acc1.account_id, reaction_deck=["👍", "❤️"])

    if os.name == "posix":
        mode = stat.S_IMODE(repo.core_path.stat().st_mode)
        assert mode == 0o600

    reloaded = ConfigRepository(config_dir=tmp_path)
    assert reloaded.lang == "en"
    assert reloaded.default_account_id == acc1.account_id
    loaded_acc = reloaded.get_default_account()
    assert loaded_acc is not None
    assert loaded_acc.reaction_deck == ["👍", "❤️"]

    reloaded.remove_account(acc1.account_id)
    assert reloaded.accounts == []
    assert reloaded.default_account_id is None
    assert any(e.reason == "accounts_changed" for e in events)


def test_config_repository_frontend_passthrough(tmp_path: Path) -> None:
    repo = ConfigRepository(config_dir=tmp_path)
    defaults = {"theme": "textual-dark", "compact": False}
    assert repo.load_frontend_config("tui", defaults) == defaults

    repo.save_frontend_config("tui", {"theme": "nord"})
    loaded = repo.load_frontend_config("tui", defaults)
    assert loaded == {"theme": "nord", "compact": False}

    with pytest.raises(MistError) as exc_info:
        repo.load_frontend_config("../evil")
    assert exc_info.value.code is ErrorCode.VALIDATION_ERROR


def test_config_repository_handles_corrupted_file(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("{broken json", encoding="utf-8")
    repo = ConfigRepository(config_dir=tmp_path)
    assert repo.accounts == []
    assert repo.default_account_id is None


def _make_note(note_id: str, text: str = "hi", *, renote: Note | None = None) -> Note:
    return Note(
        id=note_id,
        instance="misskey.io",
        created_at="2026-01-01T00:00:00Z",
        user=User(id="u1", username="alice"),
        text=text,
        renote_id=renote.id if renote else None,
        renote=renote,
    )


def test_in_memory_note_store_centralizes_nested_updates() -> None:
    store = InMemoryNoteStore()
    tl_events: list[TimelineUpdatedEvent] = []
    store.events.subscribe(lambda e: tl_events.append(e) if isinstance(e, TimelineUpdatedEvent) else None)

    original = _make_note("n1", "original")
    rn = _make_note("n2", text="", renote=original)
    store.set_timeline("misskey.io", TimelineType.LOCAL, [rn])

    # Updating n1's reactions automatically reflects inside n2.renote
    store.update_note_reactions(
        "misskey.io",
        "n1",
        {"👍": 5},
        my_reaction="👍",
        update_my_reaction=True,
    )
    resolved_tl = store.get_timeline_notes("misskey.io", TimelineType.LOCAL)
    assert len(resolved_tl) == 1
    assert resolved_tl[0].renote is not None
    assert resolved_tl[0].renote.reactions == {"👍": 5}
    assert resolved_tl[0].renote.my_reaction == "👍"

    # Prepending a new streaming note puts it at the top without duplicates
    newest = _make_note("n3", "newest")
    store.prepend_timeline_note("misskey.io", TimelineType.LOCAL, newest)
    assert [n.id for n in store.get_timeline_notes("misskey.io", TimelineType.LOCAL)] == ["n3", "n2"]
    assert len(tl_events) == 2


def test_in_memory_emoji_and_notification_stores() -> None:
    note_store = InMemoryNoteStore()
    notif_store = InMemoryNotificationStore(note_store=note_store)
    emoji_store = InMemoryEmojiStore()

    emoji_store.set_emojis(
        "misskey.io",
        [
            Emoji(name="blobcat_happy", instance="misskey.io", category="cats"),
            Emoji(name="happy_fox", instance="misskey.io", aliases=("joy",)),
            Emoji(name="cat_loaf", instance="misskey.io", category="cats"),
        ],
    )
    results = emoji_store.search_emojis("misskey.io", "happy")
    assert [e.name for e in results] == ["happy_fox", "blobcat_happy"]

    note = _make_note("n10", "mention")
    notif = Notification(
        id="nt1",
        instance="misskey.io",
        created_at="2026-01-01T00:00:00Z",
        type=NotificationType.MENTION,
        raw_type="mention",
        note=note,
    )
    notif_store.set_notifications("misskey.io", [notif])
    note_store.update_note_reactions("misskey.io", "n10", {"❤️": 1})
    loaded_notifs = notif_store.get_notifications("misskey.io")
    assert loaded_notifs[0].note is not None
    assert loaded_notifs[0].note.reactions == {"❤️": 1}
