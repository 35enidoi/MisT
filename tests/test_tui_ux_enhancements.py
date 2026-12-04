import json
import tomllib
from pathlib import Path

import httpx
from textual.widgets import Button, Input, ListView, OptionList, Select, Static, TextArea

from mist import __version__
from mist.i18n.translator import Translator
from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.model.domain import Note, User, Visibility
from mist.view.tui.app import MistTuiApp
from mist.view.tui.css import NOTIFICATION_LIST_ITEM_CSS, TIMELINE_SCREEN_CSS
from mist.view.tui.screens.config import ConfigScreen
from mist.view.tui.screens.confirm_modal import ConfirmModal
from mist.view.tui.screens.create_note import CreateNoteScreen
from mist.view.tui.screens.drafts_modal import DraftsModal
from mist.view.tui.screens.notification import NotificationScreen, _NotificationListItem
from mist.view.tui.screens.timeline import TimelineScreen
from mist.view.tui.widgets.note_widgets import NoteDetailPanel, NoteListItem
from mist.view.tui.widgets.splitter import PaneSplitter
from mist.viewmodel.base import InfoFeedbackEvent
from mist.viewmodel.timeline import NoteViewItem


def test_version_is_single_sourced_from_pyproject_and_used_in_user_agent() -> None:
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    declared_version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert __version__ == declared_version

    client = MisskeyApiClient()
    assert client._client.headers["User-Agent"] == f"MisT/{declared_version}"


def test_pure_renote_omits_stats_and_visibility_badges_are_shown() -> None:
    tr = Translator("ja")
    orig = Note(
        id="n_orig",
        instance="misskey.io",
        created_at="2026-01-01T00:00:00Z",
        user=User(id="u2", username="bob", name="Bob"),
        text="original body",
        visibility=Visibility.FOLLOWERS,
        renote_count=4,
        replies_count=2,
        reactions={"👍": 7},
    )
    pure_rn = Note(
        id="n_rn",
        instance="misskey.io",
        created_at="2026-01-01T00:01:00Z",
        user=User(id="u1", username="alice", name="Alice"),
        text=None,
        renote_id="n_orig",
        renote=orig,
        visibility=Visibility.PUBLIC,
    )
    home_note = Note(
        id="n_home",
        instance="misskey.io",
        created_at="2026-01-01T00:02:00Z",
        user=User(id="u1", username="alice", name="Alice"),
        text="home only",
        visibility=Visibility.HOME,
    )
    dm_note = Note(
        id="n_dm",
        instance="misskey.io",
        created_at="2026-01-01T00:03:00Z",
        user=User(id="u1", username="alice", name="Alice"),
        text="secret dm",
        visibility=Visibility.SPECIFIED,
    )

    # Pure renote row in TL list displays the renoted target note's stats & visibility badge
    rn_item_widget = NoteListItem(NoteViewItem.from_note(pure_rn), tr)
    rn_preview = rn_item_widget._build_preview_text().plain
    assert "RN:4  Re:2  ★:7" in rn_preview
    assert "🔒鍵" in rn_preview

    # Pure renote without an embedded target omits the stats line
    dangling_rn = Note(
        id="n_rn_dangling",
        instance="misskey.io",
        created_at="2026-01-01T00:01:00Z",
        user=User(id="u1", username="alice", name="Alice"),
        text=None,
        renote_id="missing_id",
        renote=None,
    )
    dangling_preview = NoteListItem(NoteViewItem.from_note(dangling_rn), tr)._build_preview_text().plain
    assert "RN:" not in dangling_preview

    home_preview = NoteListItem(NoteViewItem.from_note(home_note), tr)._build_preview_text().plain
    assert "🏠ホーム" in home_preview
    assert "RN:0" in home_preview

    dm_preview = NoteListItem(NoteViewItem.from_note(dm_note), tr)._build_preview_text().plain
    assert "✉ダイレクト" in dm_preview

    # Detail panel for pure renote omits stats on the outer renote header, keeps original note's stats,
    # and shows visibility only in the metadata line (not duplicated beside the author name).
    detail = NoteDetailPanel(tr)
    detail_text = detail._format_note_tree(NoteViewItem.from_note(pure_rn)).plain
    assert detail_text.count("RN:") == 1
    assert "RN: 4" in detail_text
    assert "[🔒鍵] Bob" not in detail_text
    assert "🔒鍵" in detail_text

    home_detail = detail._format_note_tree(NoteViewItem.from_note(home_note)).plain
    first_line = home_detail.splitlines()[0]
    assert "🏠ホーム" not in first_line
    assert "🏠ホーム" in home_detail.splitlines()[1]

    # NoteListItem has a bottom border separator in CSS
    assert "border-bottom:" in NoteListItem.DEFAULT_CSS


def _build_full_ux_mock(tmp_path: Path):
    drafts_db: list[dict] = []
    api_calls: list[tuple[str, dict]] = []
    draft_counter = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal draft_counter
        path = request.url.path
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.method == "POST" and request.content
            else {}
        )
        api_calls.append((path, body))

        if path == "/api/meta":
            return httpx.Response(200, json={"name": "UxKey", "version": "2026.3"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path in ("/api/notes/timeline", "/api/notes/local-timeline"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n1",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "hello home",
                        "visibility": "home",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                    }
                ],
            )
        if path == "/api/notes/drafts/list":
            return httpx.Response(200, json=list(drafts_db))
        if path == "/api/notes/drafts/create":
            draft_counter += 1
            created = {
                "id": f"draft_{draft_counter}",
                "createdAt": "2026-01-01T00:10:00Z",
                "text": body.get("text"),
                "cw": body.get("cw"),
                "visibility": body.get("visibility", "public"),
                "visibleUserIds": body.get("visibleUserIds", []),
                "replyId": body.get("replyId"),
                "renoteId": body.get("renoteId"),
            }
            drafts_db.insert(0, created)
            return httpx.Response(200, json={"createdDraft": created})
        if path == "/api/notes/drafts/update":
            target_id = body["draftId"]
            updated = {
                "id": target_id,
                "createdAt": "2026-01-01T00:10:00Z",
                "text": body.get("text"),
                "cw": body.get("cw"),
                "visibility": body.get("visibility", "public"),
                "visibleUserIds": body.get("visibleUserIds", []),
                "replyId": body.get("replyId"),
                "renoteId": body.get("renoteId"),
            }
            for i, d in enumerate(drafts_db):
                if d["id"] == target_id:
                    drafts_db[i] = updated
                    break
            return httpx.Response(200, json={"updatedDraft": updated})
        if path == "/api/notes/drafts/delete":
            target_id = body["draftId"]
            drafts_db[:] = [d for d in drafts_db if d["id"] != target_id]
            return httpx.Response(204)
        if path == "/api/users/search":
            q = body.get("query", "")
            users = [
                {"id": "u_bob", "username": "bob", "name": "Bob"},
                {"id": "u_carol", "username": "carol", "name": "Carol", "host": "remote.tld"},
            ]
            matched = [u for u in users if q.lower() in u["username"].lower()]
            return httpx.Response(200, json=matched)
        if path == "/api/users/show":
            all_users = {
                "u_bob": {"id": "u_bob", "username": "bob", "name": "Bob"},
                "u_carol": {"id": "u_carol", "username": "carol", "name": "Carol", "host": "remote.tld"},
            }
            return httpx.Response(
                200,
                json=[all_users[uid] for uid in body.get("userIds", []) if uid in all_users],
            )
        if path == "/api/notes/create":
            return httpx.Response(
                200,
                json={
                    "createdNote": {
                        "id": "n_posted",
                        "createdAt": "2026-01-01T00:20:00Z",
                        "text": body.get("text"),
                        "visibility": body.get("visibility", "public"),
                        "user": {"id": "u1", "username": "alice", "name": "Alice"},
                    }
                },
            )
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    acc = config.add_account(instance="misskey.io", token="tok-1", name="Alice", username="alice")
    config.set_default_account(acc.account_id)
    return AppModel(config=config, api=api), api_calls, drafts_db


async def test_drafts_leave_confirmation_and_direct_user_search_flow(tmp_path: Path) -> None:
    model, api_calls, drafts_db = _build_full_ux_mock(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(130, 42)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)

        # 1. Open compose empty -> Escape closes immediately with no confirmation
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, CreateNoteScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)

        # 2. Reply to n1 ('a') -> has reply target -> Escape opens leave confirmation -> Save Draft
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, CreateNoteScreen)
        app.screen.query_one("#ta-note-text", TextArea).text = "reply draft text"
        await pilot.pause()

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)

        app.screen.query_one("#confirm-save_draft", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert len(drafts_db) == 1
        assert drafts_db[0]["replyId"] == "n1"
        assert drafts_db[0]["text"] == "reply draft text"

        # 3. Open compose -> Drafts modal -> Load draft -> switch to Direct & search/add user -> Post
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#btn-drafts", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, DraftsModal)
        assert app.screen.query_one("#drafts-list", OptionList).option_count == 1

        app.screen.query_one("#btn-drafts-load", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, CreateNoteScreen)
        assert app.create_note_vm.active_draft_id == "draft_1"
        assert app.create_note_vm.text == "reply draft text"

        # Switch visibility to SPECIFIED (Direct) -> search "bob" -> pick from results -> post
        app.screen.query_one("#sel-visibility", Select).value = "specified"
        await pilot.pause()
        assert app.screen.query_one("#direct-users-box").display is True

        app.screen.query_one("#inp-user-search", Input).value = "bob"
        app.screen.query_one("#btn-search-users", Button).press()
        await pilot.pause()
        await pilot.pause()
        results = app.screen.query_one("#direct-search-results", OptionList)
        assert results.option_count == 1
        results.focus()
        await pilot.press("enter")
        await pilot.pause()
        assert app.create_note_vm.visible_user_ids == ["u_bob"]

        # Update draft once via Save Draft button -> calls notes/drafts/update
        app.screen.query_one("#btn-save-draft", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert any(p == "/api/notes/drafts/update" and b["visibleUserIds"] == ["u_bob"] for p, b in api_calls)

        # Reload updated draft (resolves visibleUserIds via users/show) and publish -> deletes draft
        await pilot.press("n")
        await pilot.pause()
        app.screen.query_one("#btn-drafts", Button).press()
        await pilot.pause()
        await pilot.pause()
        app.screen.query_one("#btn-drafts-load", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert app.create_note_vm.visible_user_ids == ["u_bob"]

        app.screen.query_one("#btn-submit", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert any(
            p == "/api/notes/create"
            and b.get("visibility") == "specified"
            and b.get("visibleUserIds") == ["u_bob"]
            for p, b in api_calls
        )
        assert drafts_db == []


async def test_timeline_splitter_resize_and_quit_confirmation(tmp_path: Path) -> None:
    model, _, _ = _build_full_ux_mock(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert app.screen.query_one("#tl-splitter", PaneSplitter) is not None

        initial_ratio = app.screen.split_ratio
        await pilot.press("]")
        await pilot.pause()
        assert app.screen.split_ratio > initial_ratio
        assert app.config_vm.get_frontend_config("tui")["timeline_split_ratio"] == round(
            app.screen.split_ratio, 3
        )

        # Press 'q' -> opens ConfirmModal instead of quitting immediately
        await pilot.press("q")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        assert app.is_running is True

        # Cancel keeps app running
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert app.is_running is True

        # Confirm exits app
        await pilot.press("q")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        app.screen.query_one("#confirm-confirm", Button).press()
        await pilot.pause()
        assert app._exit is True


async def test_guest_mode_disables_auth_only_buttons_and_actions(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "GuestKey", "version": "2026.3"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path in ("/api/notes/local-timeline", "/api/notes/timeline"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n1",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "public note",
                        "visibility": "public",
                        "user": {"id": "u2", "username": "bob", "name": "Bob"},
                    }
                ],
            )
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    model = AppModel(config=ConfigRepository(config_dir=tmp_path), api=api)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    auth_only_ids = (
        "#btn-tl-HTL",
        "#btn-tl-STL",
        "#btn-new-note",
        "#btn-notifications",
        "#btn-act-rn",
        "#btn-act-react",
        "#btn-act-reply",
        "#btn-act-quote",
    )
    guest_allowed_ids = (
        "#btn-tl-LTL",
        "#btn-tl-GTL",
        "#btn-refresh",
        "#btn-config",
    )

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert app.model.is_logged_in is False
        assert app.timeline_vm.target_note_id == "n1"

        # All auth-only buttons are disabled in guest mode
        for btn_id in auth_only_ids:
            assert app.screen.query_one(btn_id, Button).disabled is True, f"{btn_id} should be disabled"
        for btn_id in guest_allowed_ids:
            assert app.screen.query_one(btn_id, Button).disabled is False, f"{btn_id} should be enabled"

        # Auth-only shortcuts do not open screens or switch to HTL/STL while logged out
        for key in ("n", "f", "e", "a", "u", "b", "1", "3"):
            await pilot.press(key)
            await pilot.pause()
            assert isinstance(app.screen, TimelineScreen)

        # Logging in enables all auth-only buttons (after timeline has a selected note)
        await model.register_account_with_token("misskey.io", "tok-guest-to-auth")
        await app.timeline_vm.refresh()
        await pilot.pause()
        await pilot.pause()
        for btn_id in auth_only_ids:
            assert app.screen.query_one(btn_id, Button).disabled is False, f"{btn_id} should be enabled after login"

        # Logging out disables them again immediately
        model.logout()
        await pilot.pause()
        for btn_id in auth_only_ids:
            assert app.screen.query_one(btn_id, Button).disabled is True, f"{btn_id} should be disabled after logout"


async def test_config_screen_renders_accounts_synchronously_and_supports_arrow_walk(
    tmp_path: Path,
) -> None:
    model, _, _ = _build_full_ux_mock(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)

        # Initial focus lands on Back button, not on the outer VerticalScroll container
        assert app.focused is app.screen.query_one("#btn-back", Button)

        # Account OptionList is populated immediately on mount (never skipped by is_mounted=False)
        acc_list = app.screen.query_one("#account-list", OptionList)
        assert acc_list.display is True
        assert app.screen.query_one("#accounts-empty", Static).display is False
        assert acc_list.option_count == 1
        assert "[使用中]" in acc_list.get_option_at_index(0).prompt.plain

        # Arrow down advances through sections instead of stalling on #config-scroll
        await pilot.press("down")
        await pilot.pause()
        assert app.focused is app.screen.query_one("#btn-refresh-meta", Button)

        # Connecting unauthenticated to an instance refreshes account badges immediately
        app.screen.query_one("#btn-connect", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert "[使用中]" not in acc_list.get_option_at_index(0).prompt.plain


async def test_tl_labels_bindings_translation_and_no_spurious_config_save(
    tmp_path: Path,
) -> None:
    model, _, _ = _build_full_ux_mock(tmp_path)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    saved_notices: list[InfoFeedbackEvent] = []
    app.config_vm.subscribe(
        lambda ev: saved_notices.append(ev)
        if isinstance(ev, InfoFeedbackEvent) and ev.code == "config.frontend_config_saved"
        else None
    )

    assert TimelineScreen.DEFAULT_CSS == TIMELINE_SCREEN_CSS
    assert _NotificationListItem.DEFAULT_CSS == NOTIFICATION_LIST_ITEM_CSS
    assert "border-bottom:" in NOTIFICATION_LIST_ITEM_CSS

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)

        # Japanese TL button labels & status bar
        assert str(app.screen.query_one("#btn-tl-HTL", Button).label) == "ホーム"
        assert str(app.screen.query_one("#btn-tl-LTL", Button).label) == "ローカル"
        assert str(app.screen.query_one("#btn-tl-STL", Button).label) == "ソーシャル"
        assert str(app.screen.query_one("#btn-tl-GTL", Button).label) == "グローバル"
        assert "[ホーム]" in str(app.screen.query_one("#tl-status", Static).render())

        # Japanese Footer/BINDINGS descriptions
        r_desc = app.screen._bindings.key_to_bindings["r"][0].description
        q_desc = app.screen._bindings.key_to_bindings["q"][0].description
        assert r_desc == "更新"
        assert q_desc == "終了"

        # Opening ConfigScreen MUST NOT spuriously save frontend config / emit toast!
        await pilot.press("c")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        assert saved_notices == []
        assert app.screen._bindings.key_to_bindings["escape"][0].description == "戻る"

        # Explicitly changing theme saves once and emits toast
        app.screen.query_one("#sel-theme", Select).value = "nord"
        await pilot.pause()
        assert len(saved_notices) == 1

        # Switch language to English -> bindings & TL names update dynamically
        app.screen.query_one("#sel-lang", Select).value = "en"
        await pilot.pause()
        assert app.screen._bindings.key_to_bindings["escape"][0].description == "Back"

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, TimelineScreen)
        assert str(app.screen.query_one("#btn-tl-HTL", Button).label) == "Home"
        assert str(app.screen.query_one("#btn-tl-STL", Button).label) == "Social"
        assert app.screen._bindings.key_to_bindings["r"][0].description == "Refresh"
        assert app.screen._bindings.key_to_bindings["q"][0].description == "Quit"


async def test_notification_screen_auto_loads_and_supports_splitter(tmp_path: Path) -> None:
    ntf_requests: list[dict] = []

    def make_ntf(idx: int) -> dict:
        return {
            "id": f"ntf_{idx}",
            "createdAt": f"2026-01-01T00:{idx:02d}:00Z",
            "type": "follow",
            "user": {"id": f"u{idx}", "username": f"user{idx}", "name": f"User {idx}"},
        }

    page1 = [make_ntf(i) for i in range(1, 11)]  # ntf_1..ntf_10
    page2 = [make_ntf(i) for i in range(11, 15)]  # ntf_11..ntf_14

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.method == "POST" and request.content
            else {}
        )
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "NtfKey"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u0", "username": "alice", "name": "Alice"})
        if path == "/api/notes/timeline":
            return httpx.Response(200, json=[])
        if path == "/api/i/notifications":
            ntf_requests.append(body)
            until_id = body.get("untilId")
            if until_id is None:
                return httpx.Response(200, json=page1)
            if until_id == "ntf_10":
                return httpx.Response(200, json=page2)
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    api = MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    config = ConfigRepository(config_dir=tmp_path)
    acc = config.add_account(instance="misskey.io", token="tok-1", name="Alice", username="alice")
    config.set_default_account(acc.account_id)
    model = AppModel(config=config, api=api)
    app = MistTuiApp(model=model, open_browser=lambda _url: None)

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        await pilot.press("f")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, NotificationScreen)
        assert app.screen.query_one("#ntf-splitter", PaneSplitter) is not None
        assert len(ntf_requests) == 1
        assert len(app.notification_vm.notifications) == 10

        # Splitter adjusts ratio and persists to tui.json
        initial_ratio = app.screen.split_ratio
        await pilot.press("]")
        await pilot.pause()
        assert app.screen.split_ratio > initial_ratio
        assert app.config_vm.get_frontend_config("tui")["notification_split_ratio"] == round(
            app.screen.split_ratio, 3
        )

        # Move down 4 items -> index 4 (5 remaining <= threshold 5): triggers auto load_more!
        for _ in range(4):
            await pilot.press("down")
            await pilot.pause()
        await pilot.pause()
        assert len(ntf_requests) == 2
        assert ntf_requests[1]["untilId"] == "ntf_10"
        assert len(app.notification_vm.notifications) == 14
        assert len(app.screen.query_one("#ntf-list", ListView).children) == 14

        # Move down into empty tail -> stops spamming requests
        for _ in range(5):
            await pilot.press("down")
            await pilot.pause()
        await pilot.pause()
        assert len(ntf_requests) == 3
        assert app.notification_vm.has_more is False
        for _ in range(2):
            await pilot.press("down")
            await pilot.pause()
        assert len(ntf_requests) == 3
