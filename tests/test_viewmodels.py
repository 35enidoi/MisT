from pathlib import Path

import httpx

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.model.domain import Note, TimelineType, User
from mist.model.errors import ErrorCode
from mist.viewmodel.base import ErrorFeedbackEvent, InfoFeedbackEvent, StateChangedEvent, ViewModelEvent
from mist.viewmodel.config import ConfigViewModel
from mist.viewmodel.timeline import TimelineViewModel, nyaize


def _make_model(tmp_path: Path, handler) -> AppModel:
    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    return AppModel(config=config, api=api)


def test_nyaize_converts_kana() -> None:
    assert nyaize("なにかナイス") == "にゃにかニャイス"


async def test_timeline_viewmodel_preserves_selection_and_handles_auth(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/notes/local-timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n2",
                        "createdAt": "2026-01-01T00:02:00Z",
                        "text": "なにか",
                        "user": {"id": "u1", "username": "neko", "isCat": True},
                    },
                    {
                        "id": "n1",
                        "createdAt": "2026-01-01T00:01:00Z",
                        "text": "normal",
                        "user": {"id": "u2", "username": "inu", "isCat": False},
                    },
                ],
            )
        return httpx.Response(404)

    model = _make_model(tmp_path, handler)
    vm = TimelineViewModel(model)
    events: list[ViewModelEvent] = []
    vm.subscribe(events.append)

    # Unauthenticated starts on LTL
    assert vm.current_timeline is TimelineType.LOCAL
    assert vm.can_select_timeline(TimelineType.HOME) is False

    # Switching to HTL without login emits AUTH_REQUIRED
    ok = await vm.switch_timeline(TimelineType.HOME)
    assert ok is False
    assert any(
        isinstance(e, ErrorFeedbackEvent) and e.code is ErrorCode.AUTH_REQUIRED
        for e in events
    )

    # Refresh LTL succeeds and applies nyaize for isCat user
    assert await vm.refresh() is True
    assert len(vm.notes) == 2
    assert vm.notes[0].text == "にゃにか"
    assert vm.selected_note_id == "n2"

    # Move selection to n1, then simulate a new streaming note prepended to Store
    vm.select_next()
    assert vm.selected_note_id == "n1"
    model.note_store.prepend_timeline_note(
        "misskey.io",
        TimelineType.LOCAL,
        Note(
            id="n3",
            instance="misskey.io",
            created_at="2026-01-01T00:03:00Z",
            user=User(id="u3", username="new"),
            text="fresh",
        ),
    )
    # Cursor stays anchored on n1 by note_id!
    assert [n.note_id for n in vm.notes] == ["n3", "n2", "n1"]
    assert vm.selected_note_id == "n1"
    assert vm.selected_index == 2

    vm.dispose()
    assert model.note_store.events.listener_count == 0
    assert model.session_events.listener_count == 0


async def test_config_viewmodel_account_miauth_and_frontend_config(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "TestKey", "version": "1.0"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if "/api/miauth/" in path and path.endswith("/check"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "token": "mia-tok",
                    "user": {"id": "u2", "username": "bob", "name": "Bob"},
                },
            )
        return httpx.Response(404)

    model = _make_model(tmp_path, handler)
    vm = ConfigViewModel(model)
    events: list[ViewModelEvent] = []
    vm.subscribe(events.append)

    assert await vm.connect_instance("test.example") is True
    assert vm.current_instance == "test.example"

    assert await vm.add_account_by_token("test.example", "tok1") is True
    assert len(vm.accounts) == 1
    assert vm.is_logged_in is True

    session = vm.start_miauth()
    assert session is not None
    assert vm.pending_miauth is session
    assert await vm.complete_miauth() is True
    assert vm.pending_miauth is None
    assert len(vm.accounts) == 2

    # Frontend config pass-through works opaquely
    assert vm.save_frontend_config("tui", {"theme": "gruvbox"}) is True
    assert vm.get_frontend_config("tui", {"theme": "default"}) == {"theme": "gruvbox"}
    assert vm.set_lang("en") is True
    assert vm.lang == "en"

    assert any(isinstance(e, StateChangedEvent) for e in events)
    assert any(isinstance(e, InfoFeedbackEvent) for e in events)

    vm.dispose()
    assert model.config.events.listener_count == 0
    assert model.session_events.listener_count == 0
