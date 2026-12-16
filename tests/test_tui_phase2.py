import json
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image
from textual.widgets import Button, Input, OptionList, TextArea

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.view.tui.app import MistTuiApp
from mist.view.tui.screens.config import ConfigScreen
from mist.view.tui.screens.create_note import CreateNoteScreen
from mist.view.tui.screens.notification import NotificationScreen
from mist.view.tui.screens.reaction_select import ReactionSelectScreen
from mist.view.tui.screens.timeline import TimelineScreen
from mist.view.tui.widgets.icon_widget import render_icon_halfblocks


def _make_sample_png() -> bytes:
    img = Image.new("RGBA", (8, 8), (64, 180, 255, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_icon_halfblock_renderer_and_fallback() -> None:
    png = _make_sample_png()
    rendered = render_icon_halfblocks(png, width=8, height_px=8)
    assert rendered is not None
    assert "▀" in rendered.plain
    assert render_icon_halfblocks(b"not-an-image") is None


def _build_full_mock_model(tmp_path: Path):
    png_bytes = _make_sample_png()
    posted: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.method == "POST" and request.content
            else {}
        )
        if request.method == "POST":
            posted.append((path, body))

        if path == "/api/meta":
            return httpx.Response(
                200,
                json={
                    "name": "Phase2Key",
                    "version": "2026.2",
                    "description": "Friendly Misskey server",
                    "iconUrl": "https://misskey.io/icon.png",
                },
            )
        if path == "/icon.png":
            return httpx.Response(200, content=png_bytes)
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path in ("/api/notes/timeline", "/api/notes/local-timeline"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n1",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "timeline note",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                        "reactions": {},
                    }
                ],
            )
        if path == "/api/notes/create":
            return httpx.Response(
                200,
                json={
                    "createdNote": {
                        "id": "n_new",
                        "createdAt": "2026-01-01T00:05:00Z",
                        "text": body.get("text"),
                        "cw": body.get("cw"),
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
                        {"name": "party_parrot", "category": "fun", "aliases": ["party"]},
                    ]
                },
            )
        if path == "/api/i/notifications":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "ntf1",
                        "createdAt": "2026-01-01T00:01:00Z",
                        "type": "follow",
                        "user": {"id": "u3", "username": "carol", "name": "Carol"},
                    },
                    {
                        "id": "ntf2",
                        "createdAt": "2026-01-01T00:02:00Z",
                        "type": "mention",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                        "note": {
                            "id": "n1",
                            "createdAt": "2026-01-01T00:00:00Z",
                            "text": "timeline note",
                            "user": {"id": "u2", "username": "bob", "name": "Bob"},
                            "reactions": {},
                        },
                    },
                ],
            )
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    acc = config.add_account(instance="misskey.io", token="tok-1", name="Alice", username="alice")
    config.set_default_account(acc.account_id)
    return AppModel(config=config, api=api), posted


async def test_tui_phase2_full_feature_parity(tmp_path: Path) -> None:
    model, posted = _build_full_mock_model(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(130, 42)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert [n.note_id for n in app.timeline_vm.notes] == ["n1"]

        # 1. Open CreateNote ('n'), insert kaomoji + pick emoji, then submit
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, CreateNoteScreen)

        app.screen.query_one("#btn-kaomoji", Button).press()
        await pilot.pause()
        assert app.create_note_vm.text != ""

        app.screen.query_one("#btn-emoji", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, ReactionSelectScreen)
        assert app.reaction_vm.total_emoji_count == 2

        app.screen.query_one("#inp-rx-search", Input).value = "blobcat"
        app.screen.query_one("#btn-use-input", Button).press()
        await pilot.pause()
        assert isinstance(app.screen, CreateNoteScreen)
        assert ":blobcat:" in app.screen.query_one("#ta-note-text", TextArea).text

        app.screen.query_one("#inp-cw", Input).value = "test cw"
        app.screen.query_one("#btn-submit", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert any(p == "/api/notes/create" and b.get("cw") == "test cw" for p, b in posted)

        # 2. React to selected timeline note ('e') -> reflects in TimelineViewModel
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, ReactionSelectScreen)
        app.screen.query_one("#inp-rx-search", Input).value = "party_parrot"
        app.screen.query_one("#btn-use-input", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert app.timeline_vm.selected_note is not None
        assert (":party_parrot:", 1) in app.timeline_vm.selected_note.reactions

        # 3. Open Notifications ('f'), toggle follow filter off, and go back
        await pilot.press("f")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, NotificationScreen)
        assert len(app.notification_vm.notifications) == 2

        app.screen.query_one("#btn-filter-follow", Button).press()
        await pilot.pause()
        assert [n.id for n in app.notification_vm.notifications] == ["ntf2"]

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert app.notification_vm.events.listener_count == 0

        # 4. Open Config ('c'), fetch meta+icon, and add/remove deck reaction
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)

        app.screen.query_one("#btn-refresh-meta", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert app.config_vm.current_icon_bytes is not None

        app.screen.query_one("#inp-deck-value", Input).value = "👍"
        app.screen.query_one("#btn-deck-add", Button).press()
        await pilot.pause()
        assert "👍" in app.config_vm.reaction_deck
        assert app.screen.query_one("#deck-list", OptionList).option_count == 1
        assert app.screen.query_one("#account-list", OptionList).option_count == 1

        app.screen.query_one("#btn-deck-remove", Button).press()
        await pilot.pause()
        assert app.config_vm.reaction_deck == []

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)

    # All listeners cleanly disposed
    assert model.note_store.events.listener_count == 0
    assert model.emoji_store.events.listener_count == 0
    assert model.notification_store.events.listener_count == 0
    assert model.config.events.listener_count == 0
    assert model.session_events.listener_count == 0
