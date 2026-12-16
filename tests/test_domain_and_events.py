import logging

import pytest

from mist.model.domain import (
    InstanceMeta,
    Note,
    Notification,
    NotificationType,
    TimelineType,
    User,
    Visibility,
    normalize_instance,
)
from mist.model.errors import InvalidInstanceError
from mist.model.events import EventDispatcher


def test_normalize_instance_handles_schemes_and_case() -> None:
    assert normalize_instance("Misskey.IO") == "misskey.io"
    assert normalize_instance("https://misskey.io/") == "misskey.io"
    assert normalize_instance("http://localhost:3000/") == "localhost:3000"


@pytest.mark.parametrize("bad", ["", "   ", "https://misskey.io/path", "bad host"])
def test_normalize_instance_rejects_invalid(bad: str) -> None:
    with pytest.raises(InvalidInstanceError):
        normalize_instance(bad)


def test_note_from_dict_handles_missing_and_nested_fields() -> None:
    payload = {
        "id": "n1",
        "createdAt": "2026-01-01T00:00:00Z",
        "text": None,
        "renoteId": "n0",
        "user": {"id": "u1", "username": "alice"},
        "renote": {
            "id": "n0",
            "createdAt": "2026-01-01T00:00:00Z",
            "text": "hello world",
            "visibility": "unknown_scope",
            "user": {"id": "u2", "username": "bob", "name": "Bob", "isCat": True},
            "reactions": {":blobcat:": 3, "invalid": "not-an-int"},
            "renoteCount": 2,
        },
    }
    note = Note.from_dict("misskey.io", payload)
    assert note.is_pure_renote is True
    assert note.user.display_name == "alice"
    assert note.user.acct("misskey.io") == "@alice@misskey.io"
    assert note.renote is not None
    assert note.renote.visibility is Visibility.PUBLIC
    assert note.renote.user.is_cat is True
    assert note.renote.reactions == {":blobcat:": 3}
    assert note.renote.renote_count == 2


def test_notification_from_dict_falls_back_for_unknown_type() -> None:
    notif = Notification.from_dict(
        "misskey.io",
        {"id": "ntf1", "createdAt": "2026-01-01T00:00:00Z", "type": "achievementEarned"},
    )
    assert notif.type is NotificationType.OTHER
    assert notif.raw_type == "achievementEarned"


def test_instance_meta_and_timeline_auth_flags() -> None:
    meta = InstanceMeta.from_dict("misskey.io", {"name": "Misskey.io", "version": "2025.1"})
    assert meta.name == "Misskey.io"
    assert meta.icon_url is None
    assert TimelineType.HOME.requires_auth is True
    assert TimelineType.HYBRID.requires_auth is True
    assert TimelineType.LOCAL.requires_auth is False
    assert TimelineType.GLOBAL.requires_auth is False


def test_user_remote_acct() -> None:
    user = User.from_dict({"id": "u1", "username": "kuro", "host": "example.social"})
    assert user.acct("misskey.io") == "@kuro@example.social"


def test_event_dispatcher_subscribe_unsubscribe_and_logs_errors(caplog) -> None:
    dispatcher = EventDispatcher[str]()
    received: list[str] = []

    def bad_listener(_event: str) -> None:
        raise RuntimeError("boom")

    def good_listener(event: str) -> None:
        received.append(event)

    unsub_bad = dispatcher.subscribe(bad_listener)
    unsub_good = dispatcher.subscribe(good_listener)
    assert dispatcher.listener_count == 2

    with caplog.at_level(logging.ERROR, logger="mist.model.events"):
        dispatcher.emit("first")

    assert received == ["first"]
    assert "Unhandled exception" in caplog.text

    unsub_bad()
    unsub_good()
    assert dispatcher.listener_count == 0
    dispatcher.emit("second")
    assert received == ["first"]


async def test_event_dispatcher_emit_async_supports_mixed_listeners() -> None:
    dispatcher = EventDispatcher[int]()
    seen: list[int] = []

    def sync_cb(val: int) -> None:
        seen.append(val)

    async def async_cb(val: int) -> None:
        seen.append(val * 10)

    dispatcher.subscribe(sync_cb)
    dispatcher.subscribe(async_cb)
    await dispatcher.emit_async(3)
    assert seen == [3, 30]
