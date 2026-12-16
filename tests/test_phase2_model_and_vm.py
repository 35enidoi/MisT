import json
import random
from pathlib import Path

import httpx

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel, format_reaction_value
from mist.model.config import ConfigRepository
from mist.model.domain import NotificationType, TimelineType, Visibility
from mist.model.errors import ErrorCode
from mist.viewmodel.base import ActionCompletedEvent, ErrorFeedbackEvent, ViewModelEvent
from mist.viewmodel.create_note import HUG_PUNCH_KAOMOJIS, CreateNoteViewModel
from mist.viewmodel.notification import NotificationViewModel
from mist.viewmodel.reaction_select import ReactionSelectMode, ReactionSelectViewModel
from mist.viewmodel.timeline import TimelineViewModel


def _setup_phase2_model(tmp_path: Path):
    recorded_posts: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            recorded_posts.append((path, body))
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path == "/api/notes/timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n1",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "hello target",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                        "reactions": {"👍": 1},
                    }
                ],
            )
        if path == "/api/notes/create":
            return httpx.Response(
                200,
                json={
                    "createdNote": {
                        "id": "n_created",
                        "createdAt": "2026-01-01T00:05:00Z",
                        "text": body.get("text"),
                        "cw": body.get("cw"),
                        "visibility": body.get("visibility", "public"),
                        "replyId": body.get("replyId"),
                        "renoteId": body.get("renoteId"),
                        "user": {"id": "u1", "username": "alice", "name": "Alice"},
                    }
                },
            )
        if path == "/api/notes/reactions/create":
            return httpx.Response(204)
        if path == "/api/emojis":
            return httpx.Response(
                200,
                json={
                    "emojis": [
                        {"name": "blobcat", "category": "cats", "aliases": ["cat"]},
                        {"name": "blobfox", "category": "foxes", "aliases": ["fox"]},
                    ]
                },
            )
        if path == "/api/i/notifications":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "ntf_follow",
                        "createdAt": "2026-01-01T00:01:00Z",
                        "type": "follow",
                        "user": {"id": "u3", "username": "carol", "name": "Carol"},
                    },
                    {
                        "id": "ntf_react",
                        "createdAt": "2026-01-01T00:02:00Z",
                        "type": "reaction",
                        "reaction": ":blobcat@.:",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                        "note": {
                            "id": "n1",
                            "createdAt": "2026-01-01T00:00:00Z",
                            "text": "hello target",
                            "user": {"id": "u1", "username": "alice", "name": "Alice"},
                            "reactions": {"👍": 1},
                        },
                    },
                ],
            )
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    model = AppModel(config=config, api=api)
    return model, recorded_posts


def test_format_reaction_value() -> None:
    assert format_reaction_value("blobcat") == ":blobcat:"
    assert format_reaction_value(":blobcat:") == ":blobcat:"
    assert format_reaction_value("👍") == "👍"


async def test_create_note_viewmodel_flow(tmp_path: Path) -> None:
    model, posts = _setup_phase2_model(tmp_path)
    vm = CreateNoteViewModel(model)
    events: list[ViewModelEvent] = []
    vm.subscribe(events.append)

    # Unauthenticated submit emits AUTH_REQUIRED
    vm.set_text("draft")
    assert await vm.submit() is False
    assert any(isinstance(e, ErrorFeedbackEvent) and e.code is ErrorCode.AUTH_REQUIRED for e in events)

    await model.register_account_with_token("misskey.io", "tok")
    await model.fetch_timeline(TimelineType.HOME)

    vm.reset()
    assert await vm.submit() is False  # empty text and no renote -> VALIDATION_ERROR

    vm.set_reply_target("n1")
    assert vm.reply_preview is not None
    assert vm.reply_preview.note_id == "n1"

    vm.set_cw("spoiler")
    vm.set_visibility(Visibility.HOME)
    vm.set_text("hi ")
    kaomoji = vm.insert_random_kaomoji(rng=random.Random(0))
    assert kaomoji in HUG_PUNCH_KAOMOJIS
    vm.insert_emoji("blobcat")
    assert vm.text.endswith(":blobcat:")

    assert await vm.submit() is True
    assert vm.text == ""
    assert vm.cw is None
    assert vm.reply_id is None
    assert any(isinstance(e, ActionCompletedEvent) and e.action == "note_submitted" for e in events)

    create_calls = [body for path, body in posts if path == "/api/notes/create"]
    assert len(create_calls) == 1
    assert create_calls[0]["cw"] == "spoiler"
    assert create_calls[0]["visibility"] == "home"
    assert create_calls[0]["replyId"] == "n1"
    vm.dispose()


async def test_reaction_select_all_three_modes_and_store_propagation(tmp_path: Path) -> None:
    model, _ = _setup_phase2_model(tmp_path)
    await model.register_account_with_token("misskey.io", "tok")

    tl_vm = TimelineViewModel(model)
    rx_vm = ReactionSelectViewModel(model)
    events: list[ViewModelEvent] = []
    rx_vm.subscribe(events.append)

    await tl_vm.refresh()
    assert await rx_vm.refresh_emojis() is True
    assert rx_vm.total_emoji_count == 2

    rx_vm.set_query("cat")
    assert [e.name for e in rx_vm.results] == ["blobcat"]

    # Mode 1: REACT_NOTE updates NoteStore -> TimelineViewModel sees updated reactions
    rx_vm.configure(ReactionSelectMode.REACT_NOTE, target_note_id="n1")
    assert await rx_vm.choose("blobcat") is True
    assert tl_vm.selected_note is not None
    assert (":blobcat:", 1) in tl_vm.selected_note.reactions

    # Mode 2: ADD_TO_DECK persists into account reaction_deck
    rx_vm.configure(ReactionSelectMode.ADD_TO_DECK)
    assert await rx_vm.choose("blobfox") is True
    assert ":blobfox:" in rx_vm.deck

    # Mode 3: INSERT_EMOJI emits ActionCompletedEvent with formatted emoji
    rx_vm.configure(ReactionSelectMode.INSERT_EMOJI)
    assert await rx_vm.choose("blobcat") is True
    completed = [e for e in events if isinstance(e, ActionCompletedEvent)]
    assert completed[-1].payload["mode"] == ReactionSelectMode.INSERT_EMOJI.value
    assert completed[-1].payload["value"] == ":blobcat:"

    tl_vm.dispose()
    rx_vm.dispose()


async def test_notification_viewmodel_filtering_and_actions(tmp_path: Path) -> None:
    model, posts = _setup_phase2_model(tmp_path)
    await model.register_account_with_token("misskey.io", "tok")

    vm = NotificationViewModel(model)
    assert await vm.refresh() is True
    assert len(vm.notifications) == 2

    # Filter out FOLLOW -> only REACTION remains
    vm.toggle_filter(NotificationType.FOLLOW)
    assert [n.id for n in vm.notifications] == ["ntf_react"]
    assert vm.selected_notification is not None
    assert vm.selected_notification.reaction == ":blobcat:"
    assert vm.target_note_id == "n1"

    # Reacting to notification target note updates embedded note via centralized NoteStore
    assert await vm.react_selected("❤️") is True
    assert vm.selected_notification.note is not None
    assert ("❤️", 1) in vm.selected_notification.note.reactions

    assert await vm.renote_selected() is True
    assert any(path == "/api/notes/create" and body.get("renoteId") == "n1" for path, body in posts)

    vm.enable_all_filters()
    assert len(vm.notifications) == 2
    vm.dispose()
