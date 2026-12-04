from pathlib import Path

import httpx
from textual.widgets import Button, Input, ListView, Select, Static

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.view.tui.app import MistTuiApp
from mist.view.tui.screens.config import ConfigScreen
from mist.view.tui.screens.timeline import TimelineScreen


def _build_mock_model(tmp_path: Path) -> AppModel:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "MockKey", "version": "2026.1"})
        if path == "/api/i":
            return httpx.Response(
                200,
                json={"id": "u1", "username": "alice", "name": "Alice [admin]"},
            )
        if path == "/api/notes/local-timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n1",
                        "createdAt": "2026-01-01T00:01:00Z",
                        "text": "なにか [markup] テスト",
                        "user": {
                            "id": "u1",
                            "username": "neko",
                            "name": "Neko [cat]",
                            "isCat": True,
                        },
                        "reactions": {":blobcat:": 2},
                    },
                    {
                        "id": "n2",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "second note",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                    },
                ],
            )
        if path == "/api/notes/timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "h1",
                        "createdAt": "2026-01-01T00:02:00Z",
                        "text": "home only note",
                        "user": {"id": "u1", "username": "alice", "name": "Alice"},
                    }
                ],
            )
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    return AppModel(config=config, api=api)


async def test_tui_mvp_timeline_navigation_and_config_flow(tmp_path: Path) -> None:
    model = _build_mock_model(tmp_path)
    opened_urls: list[str] = []
    app = MistTuiApp(model=model, open_browser=opened_urls.append)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()

        assert isinstance(app.screen, TimelineScreen)
        note_list = app.screen.query_one("#note-list", ListView)
        assert len(note_list.children) == 2
        assert app.timeline_vm.selected_note_id == "n1"

        # Navigate down with 'j'
        await pilot.press("j")
        await pilot.pause()
        assert app.timeline_vm.selected_note_id == "n2"

        # Open Config screen with 'c'
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        assert app.config_vm.events.listener_count == 1

        # Register account with token
        app.screen.query_one("#inp-token-instance", Input).value = "misskey.io"
        app.screen.query_one("#inp-token-value", Input).value = "valid-token"
        app.screen.query_one("#btn-add-token", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert app.model.is_logged_in is True
        assert len(app.config_vm.accounts) == 1

        # Change language to English & theme to nord
        app.screen.query_one("#sel-lang", Select).value = "en"
        app.screen.query_one("#sel-theme", Select).value = "nord"
        await pilot.pause()
        assert app.translator.lang == "en"
        assert app.theme == "nord"
        assert app.config_vm.get_frontend_config("tui")["theme"] == "nord"

        # Close Config screen -> ConfigScreen listener must be unsubscribed!
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert app.config_vm.events.listener_count == 0

        # Logged-in account switched timeline to HTL; refresh fetches home note
        await pilot.press("r")
        await pilot.pause()
        await pilot.pause()
        assert [n.note_id for n in app.timeline_vm.notes] == ["h1"]
        status_text = str(app.screen.query_one("#tl-status", Static).render())
        assert "[Home]" in status_text

    # After app shutdown, all ViewModel -> Model subscriptions are cleaned up
    assert model.note_store.events.listener_count == 0
    assert model.config.events.listener_count == 0
    assert model.session_events.listener_count == 0
