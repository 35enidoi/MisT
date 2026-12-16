from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest
from brcore import Bromine
from brcore.enum import MisskeyChannelNames
from textual.widgets import Button, ListView, Static

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.model.domain import TimelineType
from mist.model.errors import MistError
from mist.model.store import InMemoryNoteStore, InMemoryNotificationStore
from mist.model.streaming import StreamingService, StreamStatus
from mist.view.tui.app import MistTuiApp
from mist.view.tui.screens.notification import NotificationScreen
from mist.view.tui.screens.timeline import TimelineScreen
from mist.viewmodel.notification import NotificationViewModel
from mist.viewmodel.timeline import TimelineViewModel


class FakeBromine:
    """Deterministic in-memory fake mirroring `brcore.Bromine` validation & dispatch."""

    def __init__(
        self,
        instance: str,
        token: str | None = None,
        *,
        fail_with: Exception | None = None,
    ) -> None:
        self.instance = instance
        self.token = token
        self.fail_with = fail_with
        self._is_running = False
        self._comebacks: dict[str, Callable[[], Coroutine[Any, Any, None]]] = {}
        self.channels: dict[str, tuple[str, Callable[[dict[str, Any]], Coroutine[Any, Any, None]]]] = {}
        self.subnotes: dict[str, Callable[[dict[str, Any]], Coroutine[Any, Any, None]]] = {}
        self.disconnected_channel_ids: list[str] = []
        self.unsubbed_note_ids: list[str] = []
        self.connected_event = asyncio.Event()
        self.stopped_event = asyncio.Event()

    @property
    def is_running(self) -> bool:
        return self._is_running

    async def main(self) -> None:
        self._is_running = True
        try:
            if self.fail_with is not None:
                raise self.fail_with
            for cb in list(self._comebacks.values()):
                await cb()
            self.connected_event.set()
            await asyncio.Event().wait()
        finally:
            self._is_running = False
            self.stopped_event.set()

    def add_comeback(
        self,
        func: Callable[[], Coroutine[Any, Any, None]],
        block: bool = False,
        id: str | None = None,
    ) -> str:
        if not inspect.iscoroutinefunction(func):
            raise TypeError("comeback must be coroutine function")
        cid = id or uuid.uuid4().hex
        if cid in self._comebacks:
            raise ValueError("duplicate comeback id")
        self._comebacks[cid] = func
        return cid

    def ws_connect(
        self,
        channel: str,
        func: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
        id: str | None = None,
        **params: Any,
    ) -> str:
        if not inspect.iscoroutinefunction(func):
            raise TypeError("channel handler must be coroutine function")
        cid = id or uuid.uuid4().hex
        if cid in self.channels:
            raise ValueError("duplicate channel id")
        self.channels[cid] = (channel, func)
        return cid

    def ws_disconnect(self, id: str) -> None:
        if id not in self.channels:
            raise ValueError(f"unknown channel id: {id}")
        self.channels.pop(id)
        self.disconnected_channel_ids.append(id)

    def ws_subnote(
        self,
        noteid: str,
        func: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
    ) -> None:
        if not inspect.iscoroutinefunction(func):
            raise TypeError("subnote handler must be coroutine function")
        if noteid in self.subnotes:
            raise ValueError(f"already subscribed: {noteid}")
        self.subnotes[noteid] = func

    def ws_unsubnote(self, noteid: str) -> None:
        if noteid not in self.subnotes:
            raise ValueError(f"not subscribed: {noteid}")
        self.subnotes.pop(noteid)
        self.unsubbed_note_ids.append(noteid)

    def active_channel_names(self) -> list[str]:
        return [ch for ch, _ in self.channels.values()]

    async def emit_channel(self, channel_name: str, body: dict[str, Any]) -> None:
        for cid, (ch, cb) in list(self.channels.items()):
            if ch == channel_name:
                payload = dict(body)
                payload.setdefault("id", cid)
                await cb(payload)

    async def emit_note_updated(self, note_id: str, update_type: str, body: dict[str, Any] | None = None) -> None:
        cb = self.subnotes.get(note_id)
        if cb is not None:
            await cb({"id": note_id, "type": update_type, "body": body or {}})


def _make_note(
    note_id: str,
    text: str | None,
    *,
    reactions: dict[str, int] | None = None,
    renote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": note_id,
        "createdAt": "2026-01-01T00:00:00Z",
        "text": text,
        "visibility": "public",
        "user": {"id": "u_author", "username": "author", "name": "Author"},
        "reactions": dict(reactions or {}),
        "renoteCount": 0,
        "repliesCount": 0,
    }
    if renote is not None:
        data["renoteId"] = renote["id"]
        data["renote"] = renote
    return data


def _mock_api(
    *,
    notes_by_tl: dict[str, list[dict[str, Any]]] | None = None,
    notifications: list[dict[str, Any]] | None = None,
    fail_reaction: bool = False,
) -> MisskeyApiClient:
    tl_data = notes_by_tl or {}
    notif_data = notifications or []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "StreamTest", "version": "2026.1"})
        if path == "/api/i":
            return httpx.Response(
                200,
                json={"id": "u_me", "username": "me", "name": "Me User"},
            )
        if path == "/api/notes/timeline":
            return httpx.Response(200, json=tl_data.get("HTL", []))
        if path == "/api/notes/local-timeline":
            return httpx.Response(200, json=tl_data.get("LTL", []))
        if path == "/api/notes/hybrid-timeline":
            return httpx.Response(200, json=tl_data.get("STL", []))
        if path == "/api/notes/global-timeline":
            return httpx.Response(200, json=tl_data.get("GTL", []))
        if path == "/api/i/notifications":
            return httpx.Response(200, json=notif_data)
        if path == "/api/notes/reactions/create":
            if fail_reaction:
                return httpx.Response(400, json={"error": {"message": "already reacted"}})
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"message": path}})

    return MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_streaming_timeline_prepend_channel_switch_and_notifications(tmp_path: Path) -> None:
    cfg = ConfigRepository(tmp_path)
    acc = cfg.add_account(instance="misskey.io", token="tok_123", name="Me", username="me")
    cfg.set_default_account(acc.account_id)

    created: list[FakeBromine] = []

    def factory(instance: str, token: str | None) -> FakeBromine:
        brm = FakeBromine(instance, token)
        created.append(brm)
        return brm

    base_note = _make_note("n1", "initial note", reactions={"👍": 1})
    pure_rn = _make_note("rn1", None, renote=base_note)
    api = _mock_api(
        notes_by_tl={"HTL": [pure_rn, base_note], "LTL": [_make_note("l1", "local note")]},
        notifications=[
            {
                "id": "ntf1",
                "createdAt": "2026-01-01T00:00:00Z",
                "type": "reaction",
                "reaction": "👍",
                "user": {"id": "u2", "username": "bob", "name": "Bob"},
                "note": base_note,
            }
        ],
    )
    model = AppModel(config=cfg, api=api, enable_streaming=True)
    model.streaming = StreamingService(
        note_store=model.note_store,
        notification_store=model.notification_store,
        bromine_factory=factory,
    )

    tl_vm = TimelineViewModel(model)
    ntf_vm = NotificationViewModel(model)

    await model.initialize()
    assert len(created) == 1
    brm = created[0]
    await asyncio.wait_for(brm.connected_event.wait(), timeout=2.0)

    assert tl_vm.stream_status == StreamStatus.CONNECTED
    assert brm.instance == "misskey.io"
    assert brm.token == "tok_123"
    assert set(brm.active_channel_names()) == {
        MisskeyChannelNames.MAIN,
        MisskeyChannelNames.HOME_TIMELINE,
    }

    # Fetch initial notes and select n1 (second item)
    assert await tl_vm.refresh() is True
    assert await ntf_vm.refresh() is True
    tl_vm.select_note("n1")
    assert tl_vm.selected_note_id == "n1"
    assert {"rn1", "n1"}.issubset(brm.subnotes.keys())

    # Realtime note arrives on homeTimeline -> prepended, selection stays on n1
    await brm.emit_channel(
        MisskeyChannelNames.HOME_TIMELINE,
        {"type": "note", "body": _make_note("n_live", "brand new live note")},
    )
    assert [n.note_id for n in tl_vm.notes] == ["n_live", "rn1", "n1"]
    assert tl_vm.selected_note_id == "n1"
    assert "n_live" in brm.subnotes

    # Realtime reaction from another user propagates to direct note, pure renote, and notification
    await brm.emit_note_updated(
        "n1",
        "reacted",
        {"reaction": ":blobcat@.:", "userId": "u_other"},
    )
    n1_item = next(n for n in tl_vm.notes if n.note_id == "n1")
    rn1_item = next(n for n in tl_vm.notes if n.note_id == "rn1")
    assert dict(n1_item.reactions) == {"👍": 1, ":blobcat:": 1}
    assert n1_item.my_reaction is None
    assert rn1_item.renote is not None
    assert dict(rn1_item.renote.reactions) == {"👍": 1, ":blobcat:": 1}
    assert ntf_vm.notifications[0].note is not None
    assert dict(ntf_vm.notifications[0].note.reactions) == {"👍": 1, ":blobcat:": 1}

    # Realtime unreaction removes reaction when count drops to 0
    await brm.emit_note_updated(
        "n1",
        "unreacted",
        {"reaction": ":blobcat@.:", "userId": "u_other"},
    )
    n1_after = next(n for n in tl_vm.notes if n.note_id == "n1")
    assert dict(n1_after.reactions) == {"👍": 1}

    # Realtime notification on MAIN channel prepends while keeping selection on ntf1
    assert ntf_vm.selected_notification_id == "ntf1"
    await brm.emit_channel(
        MisskeyChannelNames.MAIN,
        {
            "type": "notification",
            "body": {
                "id": "ntf_live",
                "createdAt": "2026-01-01T00:05:00Z",
                "type": "follow",
                "user": {"id": "u3", "username": "carol", "name": "Carol"},
            },
        },
    )
    assert [n.id for n in ntf_vm.notifications] == ["ntf_live", "ntf1"]
    assert ntf_vm.selected_notification_id == "ntf1"

    # Realtime delete removes note from store, timeline, and unsubscribes capture
    await brm.emit_note_updated("n_live", "deleted", {})
    assert [n.note_id for n in tl_vm.notes] == ["rn1", "n1"]
    assert "n_live" not in brm.subnotes
    assert "n_live" in brm.unsubbed_note_ids

    # Dynamic timeline switch disconnects homeTimeline and connects localTimeline
    assert await tl_vm.switch_timeline(TimelineType.LOCAL) is True
    assert len(brm.disconnected_channel_ids) == 1
    assert set(brm.active_channel_names()) == {
        MisskeyChannelNames.MAIN,
        MisskeyChannelNames.LOCAL_TIMELINE,
    }
    assert "l1" in brm.subnotes
    assert "n1" not in brm.subnotes

    tl_vm.dispose()
    ntf_vm.dispose()
    assert model.streaming.events.listener_count == 0
    await model.aclose()
    assert brm.stopped_event.is_set()
    assert model.streaming.status == StreamStatus.DISCONNECTED


async def test_streaming_optimistic_reaction_dedup_and_error_rollback(tmp_path: Path) -> None:
    cfg = ConfigRepository(tmp_path)
    acc = cfg.add_account(instance="misskey.io", token="tok_me", name="Me", username="me")
    cfg.set_default_account(acc.account_id)

    created: list[FakeBromine] = []

    def factory(instance: str, token: str | None) -> FakeBromine:
        brm = FakeBromine(instance, token)
        created.append(brm)
        return brm

    api = _mock_api(notes_by_tl={"HTL": [_make_note("n1", "hello", reactions={})]})
    model = AppModel(config=cfg, api=api, enable_streaming=True)
    model.streaming = StreamingService(
        note_store=model.note_store,
        notification_store=model.notification_store,
        bromine_factory=factory,
    )
    tl_vm = TimelineViewModel(model)

    await model.initialize()
    brm = created[0]
    await asyncio.wait_for(brm.connected_event.wait(), timeout=2.0)
    await tl_vm.refresh()

    # Local reaction adds +1 optimistically; echoing WS event from self must NOT double-count
    await model.react_to_note("n1", "blobcat")
    await brm.emit_note_updated(
        "n1",
        "reacted",
        {"reaction": ":blobcat@.:", "userId": "u_me"},
    )
    n1 = model.note_store.get_note("misskey.io", "n1")
    assert n1 is not None
    assert n1.reactions == {":blobcat:": 1}
    assert n1.my_reaction == ":blobcat:"

    # Self-unreact clears my_reaction and count
    await brm.emit_note_updated(
        "n1",
        "unreacted",
        {"reaction": ":blobcat:", "userId": "u_me"},
    )
    n1_after = model.note_store.get_note("misskey.io", "n1")
    assert n1_after is not None
    assert n1_after.reactions == {}
    assert n1_after.my_reaction is None

    tl_vm.dispose()
    await model.aclose()

    # Error rollback: failed REST reaction must unmark optimistic dedup entry
    note_store = InMemoryNoteStore()
    notif_store = InMemoryNotificationStore(note_store=note_store)
    created_err: list[FakeBromine] = []
    streaming_err = StreamingService(
        note_store=note_store,
        notification_store=notif_store,
        bromine_factory=lambda inst, tok: (
            created_err.append(b := FakeBromine(inst, tok)) or b  # type: ignore[func-returns-value]
        ),
        max_captured_notes=3,
    )
    model_err = AppModel(
        config=cfg,
        api=_mock_api(
            notes_by_tl={
                "HTL": [_make_note(f"x{i}", f"note {i}") for i in range(6)],
            },
            fail_reaction=True,
        ),
        note_store=note_store,
        notification_store=notif_store,
        streaming=streaming_err,
        enable_streaming=True,
    )
    tl_err = TimelineViewModel(model_err)
    await model_err.initialize()
    await asyncio.wait_for(created_err[0].connected_event.wait(), timeout=2.0)
    await tl_err.refresh()

    # Capture count is bounded by max_captured_notes=3
    assert len(created_err[0].subnotes) == 3

    with pytest.raises(MistError):
        await model_err.react_to_note("x0", "🎉")
    # Subsequent WS event for 🎉 from self must NOT be swallowed because REST failed
    await created_err[0].emit_note_updated(
        "x0",
        "reacted",
        {"reaction": "🎉", "userId": "u_me"},
    )
    x0 = note_store.get_note("misskey.io", "x0")
    assert x0 is not None
    assert x0.reactions == {"🎉": 1}

    tl_err.dispose()
    await model_err.aclose()


async def test_streaming_session_restarts_and_fatal_error_does_not_crash(tmp_path: Path) -> None:
    cfg = ConfigRepository(tmp_path)
    acc = cfg.add_account(instance="misskey.io", token="tok_1", name="Alice", username="alice")

    created: list[FakeBromine] = []
    next_error: list[Exception | None] = [None]

    def factory(instance: str, token: str | None) -> FakeBromine:
        brm = FakeBromine(instance, token, fail_with=next_error[0])
        next_error[0] = None
        created.append(brm)
        return brm

    api = _mock_api()
    model = AppModel(config=cfg, api=api, enable_streaming=True)
    model.streaming = StreamingService(
        note_store=model.note_store,
        notification_store=model.notification_store,
        bromine_factory=factory,
    )

    # Start in guest mode -> localTimeline only, no MAIN channel
    await model.initialize()
    assert len(created) == 1
    await asyncio.wait_for(created[0].connected_event.wait(), timeout=2.0)
    assert created[0].token is None
    assert created[0].active_channel_names() == [MisskeyChannelNames.LOCAL_TIMELINE]

    # Switching to an authenticated account restarts streaming with token + MAIN + HTL
    await model.select_account(acc.account_id)
    assert len(created) == 2
    assert created[0].stopped_event.is_set()
    await asyncio.wait_for(created[1].connected_event.wait(), timeout=2.0)
    assert created[1].token == "tok_1"
    assert set(created[1].active_channel_names()) == {
        MisskeyChannelNames.MAIN,
        MisskeyChannelNames.HOME_TIMELINE,
    }

    # Logging out schedules restart in guest mode (LTL only)
    model.logout()
    for _ in range(20):
        if len(created) >= 3:
            break
        await asyncio.sleep(0.01)
    assert len(created) == 3
    await asyncio.wait_for(created[2].connected_event.wait(), timeout=2.0)
    assert created[2].token is None
    assert created[2].active_channel_names() == [MisskeyChannelNames.LOCAL_TIMELINE]

    # Fatal Bromine exception sets StreamStatus.ERROR gracefully without crashing
    next_error[0] = RuntimeError("HTTP 403 Forbidden")
    await model.connect_instance("example.org")
    assert len(created) == 4
    await asyncio.wait_for(created[3].stopped_event.wait(), timeout=2.0)
    assert model.streaming.status == StreamStatus.ERROR

    await model.aclose()


async def test_tui_displays_live_stream_badge_and_receives_live_notes(tmp_path: Path) -> None:
    cfg = ConfigRepository(tmp_path)
    created: list[FakeBromine] = []

    def factory(instance: str, token: str | None) -> FakeBromine:
        brm = FakeBromine(instance, token)
        created.append(brm)
        return brm

    api = _mock_api(notes_by_tl={"LTL": [_make_note("n1", "initial local")]})
    model = AppModel(config=cfg, api=api, enable_streaming=True)
    model.streaming = StreamingService(
        note_store=model.note_store,
        notification_store=model.notification_store,
        bromine_factory=factory,
    )
    app = MistTuiApp(model=model, auto_load_timeline=True)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert len(created) >= 1
        brm = created[-1]
        await asyncio.wait_for(brm.connected_event.wait(), timeout=2.0)
        await pilot.pause()

        status_text = str(app.screen.query_one("#tl-status", Static).render())
        assert "●LIVE" in status_text

        await brm.emit_channel(
            MisskeyChannelNames.LOCAL_TIMELINE,
            {"type": "note", "body": _make_note("n_stream", "arrived over websocket")},
        )
        await pilot.pause()
        await pilot.pause()

        note_list = app.screen.query_one("#note-list", ListView)
        assert len(note_list.children) == 2
        assert app.timeline_vm.notes[0].note_id == "n_stream"
        # Selected note remained on initial n1
        assert app.timeline_vm.selected_note_id == "n1"


def test_real_bromine_accepts_streaming_service_callbacks() -> None:
    """Smoke-check real `brcore.Bromine` registration without opening any socket."""
    real_brm = Bromine("misskey.io", "dummy_token")
    svc = StreamingService(
        note_store=AppModel().note_store,
        notification_store=AppModel().notification_store,
    )
    cid = real_brm.ws_connect(MisskeyChannelNames.MAIN, svc._handle_main_channel_event)
    real_brm.ws_subnote("n_test", svc._handle_note_updated)
    real_brm.ws_unsubnote("n_test")
    real_brm.ws_disconnect(cid)


async def test_streaming_updates_patch_dom_incrementally_without_clearing_list(
    tmp_path: Path,
) -> None:
    """Reactions, prepends, bursts, and deletes must preserve existing ListItem widgets."""
    cfg = ConfigRepository(tmp_path)
    acc = cfg.add_account(instance="misskey.io", token="tok_inc", name="Me", username="me")
    cfg.set_default_account(acc.account_id)

    created: list[FakeBromine] = []

    def factory(instance: str, token: str | None) -> FakeBromine:
        brm = FakeBromine(instance, token)
        created.append(brm)
        return brm

    api = _mock_api(
        notes_by_tl={
            "HTL": [
                _make_note("n1", "first note", reactions={"👍": 1}),
                _make_note("n2", "second note", reactions={}),
            ]
        }
    )
    model = AppModel(config=cfg, api=api, enable_streaming=True)
    model.streaming = StreamingService(
        note_store=model.note_store,
        notification_store=model.notification_store,
        bromine_factory=factory,
    )
    app = MistTuiApp(model=model, auto_load_timeline=True)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()
        brm = created[-1]
        await asyncio.wait_for(brm.connected_event.wait(), timeout=2.0)
        await pilot.pause()

        note_list = app.screen.query_one("#note-list", ListView)
        assert len(note_list.children) == 2
        orig_n1_widget = note_list.children[0]
        orig_n2_widget = note_list.children[1]

        # 1) Realtime reaction updates existing widget IN-PLACE (same object identity)
        await brm.emit_note_updated("n2", "reacted", {"reaction": "🎉", "userId": "u_other"})
        await pilot.pause(0.12)
        assert note_list.children[0] is orig_n1_widget
        assert note_list.children[1] is orig_n2_widget
        assert "★:1" in str(orig_n2_widget.query_one(Static).render())

        # 2) Realtime head prepend inserts at index 0 without recreating n1/n2
        await brm.emit_channel(
            MisskeyChannelNames.HOME_TIMELINE,
            {"type": "note", "body": _make_note("n_live", "brand new")},
        )
        await pilot.pause(0.12)
        assert len(note_list.children) == 3
        assert note_list.children[1] is orig_n1_widget
        assert note_list.children[2] is orig_n2_widget

        # 3) Burst of rapid streaming notes is coalesced without destroying existing rows
        for idx in range(5):
            await brm.emit_channel(
                MisskeyChannelNames.HOME_TIMELINE,
                {"type": "note", "body": _make_note(f"burst_{idx}", f"burst {idx}")},
            )
        await pilot.pause(0.15)
        assert len(note_list.children) == 8
        assert note_list.children[-2] is orig_n1_widget
        assert note_list.children[-1] is orig_n2_widget

        # 4) Realtime delete removes only deleted widget; surviving widgets keep identity
        await brm.emit_note_updated("n_live", "deleted", {})
        await pilot.pause(0.15)
        assert len(note_list.children) == 7
        assert note_list.children[-2] is orig_n1_widget
        assert note_list.children[-1] is orig_n2_widget


async def test_follow_latest_toggle_on_timeline_and_notifications(tmp_path: Path) -> None:
    """Follow-latest toggle pins selection to top item and auto-disables on user selection."""
    cfg = ConfigRepository(tmp_path)
    acc = cfg.add_account(instance="misskey.io", token="tok_fl", name="Me", username="me")
    cfg.set_default_account(acc.account_id)

    created: list[FakeBromine] = []

    def factory(instance: str, token: str | None) -> FakeBromine:
        brm = FakeBromine(instance, token)
        created.append(brm)
        return brm

    base_note = _make_note("n1", "initial note 1")
    api = _mock_api(
        notes_by_tl={"HTL": [base_note, _make_note("n2", "initial note 2")]},
        notifications=[
            {
                "id": "ntf1",
                "createdAt": "2026-01-01T00:00:00Z",
                "type": "follow",
                "user": {"id": "u2", "username": "bob", "name": "Bob"},
            },
            {
                "id": "ntf2",
                "createdAt": "2025-12-31T23:59:00Z",
                "type": "reaction",
                "reaction": "👍",
                "user": {"id": "u3", "username": "carol", "name": "Carol"},
                "note": base_note,
            },
        ],
    )
    model = AppModel(config=cfg, api=api, enable_streaming=True)
    model.streaming = StreamingService(
        note_store=model.note_store,
        notification_store=model.notification_store,
        bromine_factory=factory,
    )
    app = MistTuiApp(model=model, auto_load_timeline=True)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        brm = created[-1]
        await asyncio.wait_for(brm.connected_event.wait(), timeout=2.0)
        await pilot.pause()

        # Select second note first, then toggle follow-latest ON via button
        app.timeline_vm.select_note("n2")
        await pilot.pause()
        assert app.timeline_vm.selected_note_id == "n2"
        assert app.timeline_vm.follow_latest is False

        follow_btn = app.screen.query_one("#btn-tl-follow-latest", Button)
        assert follow_btn.variant == "default"
        await pilot.click("#btn-tl-follow-latest")
        await pilot.pause()

        assert app.timeline_vm.follow_latest is True
        assert follow_btn.variant == "success"
        assert app.timeline_vm.selected_note_id == "n1"
        assert "initial note 1" in str(app.screen.query_one("#note-detail-body", Static).render())

        # Incoming WS notes automatically become selected & displayed while follow_latest stays ON
        await brm.emit_channel(
            MisskeyChannelNames.HOME_TIMELINE,
            {"type": "note", "body": _make_note("n_top_1", "live top note 1")},
        )
        await pilot.pause(0.12)
        assert app.timeline_vm.follow_latest is True
        assert app.timeline_vm.selected_note_id == "n_top_1"
        assert "live top note 1" in str(app.screen.query_one("#note-detail-body", Static).render())

        await brm.emit_channel(
            MisskeyChannelNames.HOME_TIMELINE,
            {"type": "note", "body": _make_note("n_top_2", "live top note 2")},
        )
        await pilot.pause(0.12)
        assert app.timeline_vm.follow_latest is True
        assert app.timeline_vm.selected_note_id == "n_top_2"
        assert "live top note 2" in str(app.screen.query_one("#note-detail-body", Static).render())

        # Moving cursor inside ListView automatically disables follow_latest
        note_list = app.screen.query_one("#note-list", ListView)
        note_list.focus()
        await pilot.press("down")
        await pilot.pause()
        assert app.timeline_vm.selected_note_id == "n_top_1"
        assert app.timeline_vm.follow_latest is False
        assert follow_btn.variant == "default"

        # Next incoming WS note preserves pinned selection on n_top_1
        await brm.emit_channel(
            MisskeyChannelNames.HOME_TIMELINE,
            {"type": "note", "body": _make_note("n_top_3", "live top note 3")},
        )
        await pilot.pause(0.12)
        assert app.timeline_vm.selected_note_id == "n_top_1"

        # Pressing 't' turns follow_latest back ON and jumps to n_top_3; Enter on item 0 turns it OFF
        await pilot.press("t")
        await pilot.pause()
        assert app.timeline_vm.follow_latest is True
        assert app.timeline_vm.selected_note_id == "n_top_3"

        note_list.focus()
        await pilot.press("enter")
        await pilot.pause()
        assert app.timeline_vm.follow_latest is False

        # --- Now verify the exact same toggle behavior & incremental DOM on NotificationScreen ---
        await pilot.press("f")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, NotificationScreen)

        ntf_list = app.screen.query_one("#ntf-list", ListView)
        assert len(ntf_list.children) == 2
        orig_ntf1_widget = ntf_list.children[0]

        app.notification_vm.select_notification("ntf2")
        await pilot.pause()
        assert app.notification_vm.selected_notification_id == "ntf2"

        ntf_follow_btn = app.screen.query_one("#btn-ntf-follow-latest", Button)
        assert ntf_follow_btn.variant == "default"
        await pilot.click("#btn-ntf-follow-latest")
        await pilot.pause()
        assert app.notification_vm.follow_latest is True
        assert ntf_follow_btn.variant == "success"
        assert app.notification_vm.selected_notification_id == "ntf1"

        # Live MAIN notification prepends incrementally AND auto-selects top item
        await brm.emit_channel(
            MisskeyChannelNames.MAIN,
            {
                "type": "notification",
                "body": {
                    "id": "ntf_live",
                    "createdAt": "2026-01-01T00:10:00Z",
                    "type": "follow",
                    "user": {"id": "u4", "username": "dave", "name": "Dave"},
                },
            },
        )
        await pilot.pause(0.12)
        assert app.notification_vm.follow_latest is True
        assert app.notification_vm.selected_notification_id == "ntf_live"
        assert len(ntf_list.children) == 3
        assert ntf_list.children[1] is orig_ntf1_widget
        assert "Dave" in str(app.screen.query_one("#ntf-header-summary", Static).render())

        # Selecting an item in notification list turns follow_latest OFF
        ntf_list.focus()
        await pilot.press("down")
        await pilot.pause()
        assert app.notification_vm.selected_notification_id == "ntf1"
        assert app.notification_vm.follow_latest is False
        assert ntf_follow_btn.variant == "default"

        await brm.emit_channel(
            MisskeyChannelNames.MAIN,
            {
                "type": "notification",
                "body": {
                    "id": "ntf_live_2",
                    "createdAt": "2026-01-01T00:11:00Z",
                    "type": "follow",
                    "user": {"id": "u5", "username": "erin", "name": "Erin"},
                },
            },
        )
        await pilot.pause(0.12)
        assert app.notification_vm.selected_notification_id == "ntf1"

