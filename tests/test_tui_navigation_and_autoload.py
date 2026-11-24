import json
from pathlib import Path

import httpx
from textual.widgets import Button, Input, ListView, Select, TextArea

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.view.tui.app import MistTuiApp
from mist.view.tui.screens.config import ConfigScreen
from mist.view.tui.screens.create_note import CreateNoteScreen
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
        if path == "/api/notes/local-timeline":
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

        # Up back to index 0, then Up again moves focus to toolbar button above
        await pilot.press("up")
        await pilot.pause()
        assert app.focused is note_list
        assert note_list.index == 0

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

        # Down from toolbar returns to note list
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
