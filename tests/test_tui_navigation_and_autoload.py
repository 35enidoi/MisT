import asyncio
import json
import logging
from pathlib import Path

import httpx
from textual.widgets import Button, Input, ListView, OptionList, Select, TextArea

from mist.logging_config import configure_logging
from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.view.tui.app import MistTuiApp
from mist.view.tui.screens.config import ConfigScreen
from mist.view.tui.screens.create_note import CreateNoteScreen
from mist.view.tui.screens.reaction_select import ReactionSelectScreen
from mist.view.tui.screens.timeline import TimelineScreen
from mist.viewmodel.timeline import TimelineViewModel


def _make_note_dict(note_id: str, idx: int) -> dict:
    return {
        "id": note_id,
        "createdAt": f"2026-01-01T00:{idx:02d}:00Z",
        "text": f"note body {note_id}",
        "user": {"id": "u1", "username": "alice", "name": "Alice"},
        "reactions": {},
    }


def _build_paginated_model(tmp_path: Path):
    tl_requests: list[dict] = []
    page1 = [_make_note_dict(f"n{i}", 30 - i) for i in range(1, 11)]  # n1..n10
    page2 = [_make_note_dict(f"n{i}", 30 - i) for i in range(11, 16)]  # n11..n15

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.method == "POST" and request.content
            else {}
        )
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "NavKey", "version": "2026.1"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path in ("/api/notes/local-timeline", "/api/notes/timeline"):
            tl_requests.append(body)
            until_id = body.get("untilId")
            if until_id is None:
                return httpx.Response(200, json=page1)
            if until_id == "n10":
                return httpx.Response(200, json=page2)
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    return AppModel(config=config, api=api), tl_requests


async def test_arrow_key_navigation_on_timeline_config_and_create_note(tmp_path: Path) -> None:
    model, _ = _build_paginated_model(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)

        note_list = app.screen.query_one("#note-list", ListView)
        assert app.focused is note_list
        assert note_list.index == 0

        # Down inside ListView moves to next item, keeping focus on ListView
        await pilot.press("down")
        await pilot.pause()
        assert app.focused is note_list
        assert note_list.index == 1

        # Up back to index 0, then Up moves to follow-latest button above list, then Up to toolbar
        await pilot.press("up")
        await pilot.pause()
        assert app.focused is note_list
        assert note_list.index == 0

        await pilot.press("up")
        await pilot.pause()
        assert isinstance(app.focused, Button)
        assert app.focused.id == "btn-tl-follow-latest"

        await pilot.press("up")
        await pilot.pause()
        assert isinstance(app.focused, Button)
        first_toolbar_btn = app.focused

        # Right on toolbar moves to neighboring button on the same row
        await pilot.press("right")
        await pilot.pause()
        assert isinstance(app.focused, Button)
        assert app.focused is not first_toolbar_btn
        assert app.focused.region.x > first_toolbar_btn.region.x

        # Left returns to previous button
        await pilot.press("left")
        await pilot.pause()
        assert app.focused is first_toolbar_btn

        # Down from toolbar returns via follow-latest button to note list
        await pilot.press("down")
        await pilot.pause()
        assert isinstance(app.focused, Button)
        assert app.focused.id == "btn-tl-follow-latest"

        await pilot.press("down")
        await pilot.pause()
        assert app.focused is note_list

        # Right from note list moves into right-hand detail/action pane
        await pilot.press("right")
        await pilot.pause()
        assert app.focused is not note_list
        assert app.focused is not None
        assert app.focused.region.x >= note_list.region.right

        # Left moves back to note list
        await pilot.press("left")
        await pilot.pause()
        assert app.focused is note_list

        # Test Input boundary & Select behavior on ConfigScreen
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)

        inp = app.screen.query_one("#inp-instance", Input)
        inp.focus()
        inp.value = "abc"
        await pilot.pause()
        inp.cursor_position = 1

        # Right inside Input moves cursor (does not jump focus yet)
        await pilot.press("right")
        await pilot.pause()
        assert app.focused is inp
        assert inp.cursor_position == 2

        # At end of Input, Right jumps to the Connect button beside it
        inp.cursor_position = len(inp.value)
        await pilot.press("right")
        await pilot.pause()
        assert app.focused is app.screen.query_one("#btn-connect", Button)

        # Closed Select allows arrow navigation away
        sel = app.screen.query_one("#sel-lang", Select)
        sel.focus()
        await pilot.pause()
        await pilot.press("down")
        await pilot.pause()
        assert app.focused is app.screen.query_one("#sel-theme", Select)

        await pilot.press("escape")
        await pilot.pause()

        # Sign in so CreateNoteScreen can be opened to verify TextArea arrow boundaries
        await model.register_account_with_token("misskey.io", "tok-nav")
        await pilot.pause()

        # Test TextArea row-boundary behavior on CreateNoteScreen
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, CreateNoteScreen)

        ta = app.screen.query_one("#ta-note-text", TextArea)
        ta.focus()
        ta.text = "line1\nline2"
        ta.cursor_location = (0, 0)
        await pilot.pause()

        # Down on line 1 moves cursor to line 2 without leaving TextArea
        await pilot.press("down")
        await pilot.pause()
        assert app.focused is ta
        assert ta.cursor_location[0] == 1

        # Down on final line moves focus to action buttons below
        await pilot.press("down")
        await pilot.pause()
        assert isinstance(app.focused, Button)


async def test_timeline_auto_loads_older_notes_near_bottom_without_duplication(
    tmp_path: Path,
) -> None:
    model, tl_requests = _build_paginated_model(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert len(tl_requests) == 1
        assert len(app.timeline_vm.notes) == 10

        # Move down 3 times -> index 3 (6 notes remaining > threshold 5): no auto-load yet
        for _ in range(3):
            await pilot.press("down")
            await pilot.pause()
        assert app.timeline_vm.selected_note_id == "n4"
        assert len(tl_requests) == 1

        # Move down once more -> index 4 (5 notes remaining <= threshold 5): triggers auto-load!
        await pilot.press("down")
        await pilot.pause()
        await pilot.pause()
        assert app.timeline_vm.selected_note_id == "n5"
        assert len(tl_requests) == 2
        assert tl_requests[1]["untilId"] == "n10"
        assert len(app.timeline_vm.notes) == 15
        assert len(app.screen.query_one("#note-list", ListView).children) == 15

        # Move down to index 9 (remaining 5) -> fetches empty page -> has_more becomes False
        for _ in range(5):
            await pilot.press("down")
            await pilot.pause()
        await pilot.pause()
        assert len(tl_requests) == 3
        assert tl_requests[2]["untilId"] == "n15"
        assert app.timeline_vm.has_more is False

        # Moving further down does NOT spam more requests
        for _ in range(3):
            await pilot.press("down")
            await pilot.pause()
        assert len(tl_requests) == 3

        # Manual refresh resets has_more back to True
        await pilot.press("r")
        await pilot.pause()
        await pilot.pause()
        assert app.timeline_vm.has_more is True


async def test_timeline_viewmodel_prevents_retry_storm_after_load_more_error(
    tmp_path: Path,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/api/notes/local-timeline":
            calls += 1
            body = json.loads(request.content.decode("utf-8"))
            if body.get("untilId") is None:
                return httpx.Response(200, json=[_make_note_dict(f"n{i}", i) for i in range(6)])
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "err"}})
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    model = AppModel(config=ConfigRepository(config_dir=tmp_path), api=api)
    vm = TimelineViewModel(model, auto_load_threshold=5)

    assert await vm.refresh() is True
    assert vm.should_auto_load_more() is True

    # Failed load_more records the tail ID so auto-load pauses until refresh
    assert await vm.load_more() is False
    assert vm.should_auto_load_more() is False

    # Refresh clears the failed tail marker
    assert await vm.refresh() is True
    assert vm.should_auto_load_more() is True
    assert calls == 3
    vm.dispose()


async def test_emoji_search_rapid_typing_does_not_crash_and_option_list_navigates(
    tmp_path: Path,
) -> None:
    log_path = configure_logging(level=logging.INFO, log_dir=tmp_path / "logs")
    emojis = [
        {"name": f"emoji_{i:04d}_cat", "category": "cats", "aliases": [f"a{i}"]}
        for i in range(1500)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "FastKey"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path in ("/api/notes/timeline", "/api/notes/local-timeline"):
            return httpx.Response(200, json=[_make_note_dict("n1", 1)])
        if path == "/api/emojis":
            return httpx.Response(200, json={"emojis": emojis})
        if path == "/api/notes/reactions/create":
            return httpx.Response(204)
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    acc = config.add_account(instance="misskey.io", token="tok", name="Alice", username="alice")
    config.set_default_account(acc.account_id)
    model = AppModel(config=config, api=api)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.pause()
        await pilot.press("e")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, ReactionSelectScreen)

        inp = app.screen.query_one("#inp-rx-search", Input)
        assert app.focused is inp

        # Rapidly burst 30 query mutations in quick succession (previously hung/crashed ListView)
        burst = ["e", "em", "emo", "zzz", "cat", "emoji_00", "emoji_001", "emoji_0012"] * 4
        for q in burst:
            inp.value = q
            await asyncio.sleep(0.002)

        # Wait past the debounce window
        await pilot.pause(0.15)
        results = app.screen.query_one("#rx-results-list", OptionList)
        assert results.option_count == 1

        # Arrow down from search Input moves into OptionList; Enter selects the emoji
        await pilot.press("down")
        await pilot.pause()
        assert app.focused is results
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)

    # Verify application lifecycle log entries were actually written to mist.log
    for handler_obj in logging.getLogger("mist").handlers:
        handler_obj.flush()
    log_text = log_path.read_text(encoding="utf-8")
    assert "TUI mounted" in log_text

