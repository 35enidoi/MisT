from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from textual.widgets import ListView, Static

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel
from mist.model.config import ConfigRepository
from mist.model.domain import Note, Notification, NotificationType, TimelineType, User
from mist.model.sqlite_store import SqliteDatabase, SqliteNoteStore, SqliteNotificationStore
from mist.view.tui.app import MistTuiApp
from mist.viewmodel.notification import (
    DEFAULT_MAX_VISIBLE_NOTIFICATIONS,
    NotificationViewModel,
)
from mist.viewmodel.timeline import DEFAULT_MAX_VISIBLE_NOTES, TimelineViewModel


def _make_note_dict(note_id: str, text: str) -> dict[str, Any]:
    return {
        "id": note_id,
        "createdAt": "2026-01-01T00:00:00Z",
        "text": text,
        "visibility": "public",
        "user": {"id": "u1", "username": "alice", "name": "Alice"},
        "reactions": {},
    }


def _make_note(note_id: str, text: str, *, renote: Note | None = None) -> Note:
    return Note(
        id=note_id,
        instance="misskey.io",
        created_at="2026-01-01T00:00:00Z",
        user=User(id="u1", username="alice", name="Alice"),
        text=text if renote is None else None,
        renote_id=renote.id if renote is not None else None,
        renote=renote,
    )


def _paginated_api(pages: dict[str | None, list[dict[str, Any]]]) -> MisskeyApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.method == "POST" and request.content
            else {}
        )
        if path == "/api/meta":
            return httpx.Response(200, json={"name": "CapTest", "version": "2026.1"})
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "alice", "name": "Alice"})
        if path in ("/api/notes/local-timeline", "/api/notes/timeline"):
            until_id = body.get("untilId")
            return httpx.Response(200, json=pages.get(until_id, []))
        if path == "/api/i/notifications":
            until_id = body.get("untilId")
            return httpx.Response(200, json=pages.get(f"ntf:{until_id}", []))
        return httpx.Response(404)

    return MisskeyApiClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_timeline_caps_visible_notes_at_100_and_slides_window_without_fetching_latest(
    tmp_path: Path,
) -> None:
    page1 = [_make_note_dict(f"n{i:03d}", f"note {i}") for i in range(100)]  # n000..n099
    page2 = [_make_note_dict(f"n{i:03d}", f"note {i}") for i in range(100, 130)]  # n100..n129
    page3 = [_make_note_dict(f"n{i:03d}", f"note {i}") for i in range(130, 160)]  # n130..n159

    cfg = ConfigRepository(tmp_path)
    api = _paginated_api({None: page1, "n099": page2, "n129": page3})
    model = AppModel(config=cfg, api=api)
    vm = TimelineViewModel(model)
    assert vm.max_visible_notes == DEFAULT_MAX_VISIBLE_NOTES == 100

    # Initial load -> 100 notes (n000..n099)
    assert await vm.refresh(limit=100) is True
    assert len(vm.notes) == 100
    assert vm.notes[0].note_id == "n000"
    assert vm.notes[-1].note_id == "n099"
    assert vm.window_offset == 0

    # Idle streaming at latest: prepending 25 notes keeps strictly 100 visible notes
    for i in range(25):
        model.note_store.prepend_timeline_note(
            "misskey.io",
            TimelineType.LOCAL,
            _make_note(f"live_a_{i:02d}", f"live a {i}"),
        )
    assert len(vm.notes) == 100
    assert vm.notes[0].note_id == "live_a_24"
    assert vm.notes[-1].note_id == "n074"
    assert vm.window_offset == 0

    # Now slide into older cached notes (n075..n099 in DB) -> still 100 visible, latest 25 dropped!
    vm.select_note("n070")
    assert await vm.load_more(limit=30) is True
    assert len(vm.notes) == 100
    assert vm.window_offset == 25
    assert vm.notes[0].note_id == "n000"
    assert vm.notes[-1].note_id == "n099"
    assert vm.selected_note_id == "n070"

    # Fetch older page from API (n100..n129) -> window slides to n030..n129 (100 notes!)
    vm.select_note("n095")
    assert await vm.load_more(limit=30) is True
    assert len(vm.notes) == 100
    assert vm.window_offset == 55  # 25 live_a + 30 dropped n000..n029
    assert vm.notes[0].note_id == "n030"
    assert vm.notes[-1].note_id == "n129"
    assert vm.selected_note_id == "n095"

    # While viewing past notes (window_offset > 0), live streaming MUST NOT fetch notes from DB
    # or alter the visible window!
    orig_get_note = model.note_store.get_note
    orig_get_tl = model.note_store.get_timeline_notes
    read_calls: list[str] = []

    def spy_get_note(instance: str, note_id: str) -> Note | None:
        read_calls.append(f"get_note:{note_id}")
        return orig_get_note(instance, note_id)

    def spy_get_tl(
        instance: str,
        timeline: TimelineType,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Note]:
        read_calls.append(f"get_tl:{limit}:{offset}")
        return orig_get_tl(instance, timeline, limit=limit, offset=offset)

    model.note_store.get_note = spy_get_note  # type: ignore[method-assign]
    model.note_store.get_timeline_notes = spy_get_tl  # type: ignore[method-assign]

    for i in range(10):
        model.note_store.prepend_timeline_note(
            "misskey.io",
            TimelineType.LOCAL,
            _make_note(f"live_b_{i:02d}", f"live b {i}"),
        )

    assert read_calls == []
    assert [n.note_id for n in vm.notes[:2]] == ["n030", "n031"]
    assert len(vm.notes) == 100
    assert vm.window_offset == 65

    # Load one more older page from API (n130..n159) -> DB query strictly requests limit=100!
    assert await vm.load_more(limit=30) is True
    assert any(c.startswith("get_tl:100:") for c in read_calls)
    assert len(vm.notes) == 100
    assert vm.notes[0].note_id == "n060"
    assert vm.notes[-1].note_id == "n159"

    # Sliding back UP with load_newer reads bounded 100-note window from DB (no API call)
    assert vm.load_newer(step=30) is True
    assert len(vm.notes) == 100
    assert vm.notes[0].note_id == "n030"
    assert vm.notes[-1].note_id == "n129"

    # Enabling follow_latest jumps straight back to window_offset=0 (newest live note)
    vm.set_follow_latest(True)
    assert vm.window_offset == 0
    assert len(vm.notes) == 100
    assert vm.notes[0].note_id == "live_b_09"
    assert vm.selected_note_id == "live_b_09"

    vm.dispose()
    await model.aclose()


def test_sqlite_memory_store_prunes_old_streamed_notes_and_gcs_orphans(tmp_path: Path) -> None:
    mem_db = SqliteDatabase(":memory:")
    try:
        store = SqliteNoteStore(mem_db, max_timeline_entries=20)
        assert store.max_timeline_entries == 20

        # Prepend 60 notes including a pure renote near the top so we verify nested GC safety
        for i in range(55):
            store.prepend_timeline_note(
                "misskey.io",
                TimelineType.GLOBAL,
                _make_note(f"g{i:03d}", f"global {i}"),
            )
        nested_target = _make_note("rn_target", "must survive GC")
        store.prepend_timeline_note(
            "misskey.io",
            TimelineType.GLOBAL,
            _make_note("rn_wrapper", "ignored", renote=nested_target),
        )
        for i in range(55, 65):
            store.prepend_timeline_note(
                "misskey.io",
                TimelineType.GLOBAL,
                _make_note(f"g{i:03d}", f"global {i}"),
            )

        assert store.get_timeline_count("misskey.io", TimelineType.GLOBAL) == 20
        # Trigger explicit GC check and verify total notes table stays strictly bounded
        store.gc_orphan_notes("misskey.io")
        with mem_db.read() as conn:
            notes_rows = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        # 20 timeline notes + 1 nested renote target = 21 rows (NOT 66!)
        assert notes_rows == 21
        assert store.get_note("misskey.io", "rn_target") is not None
        assert store.get_note("misskey.io", "g000") is None
    finally:
        mem_db.close()

    # On-disk SQLite store defaults to unbounded persistent cache (max_timeline_entries=None)
    disk_db = SqliteDatabase(tmp_path / "disk.db")
    try:
        disk_store = SqliteNoteStore(disk_db)
        assert disk_store.max_timeline_entries is None
    finally:
        disk_db.close()


async def test_notification_viewmodel_caps_at_100_and_slides_window(tmp_path: Path) -> None:
    cfg = ConfigRepository(tmp_path)
    acc = cfg.add_account(instance="misskey.io", token="tok_n", name="Me", username="me")
    cfg.set_default_account(acc.account_id)

    page1 = [
        {
            "id": f"ntf{i:03d}",
            "createdAt": "2026-01-01T00:00:00Z",
            "type": "follow",
            "user": {"id": f"u{i}", "username": f"user{i}", "name": f"User {i}"},
        }
        for i in range(100)
    ]
    page2 = [
        {
            "id": f"ntf{i:03d}",
            "createdAt": "2025-12-31T00:00:00Z",
            "type": "follow",
            "user": {"id": f"u{i}", "username": f"user{i}", "name": f"User {i}"},
        }
        for i in range(100, 140)
    ]
    api = _paginated_api({"ntf:None": page1, "ntf:ntf099": page2})
    model = AppModel(config=cfg, api=api)
    vm = NotificationViewModel(model)
    assert vm.max_visible_notifications == DEFAULT_MAX_VISIBLE_NOTIFICATIONS == 100

    assert await vm.refresh(limit=100) is True
    assert len(vm.notifications) == 100
    assert vm.notifications[0].id == "ntf000"

    # Load 40 older notifications -> window slides to ntf040..ntf139 (still 100!)
    assert await vm.load_more(limit=40) is True
    assert len(vm.notifications) == 100
    assert vm.window_offset == 40
    assert vm.notifications[0].id == "ntf040"
    assert vm.notifications[-1].id == "ntf139"

    # Streaming notification while viewing history does NOT displace current past window
    model.notification_store.prepend_notification(
        "misskey.io",
        Notification(
            id="ntf_live",
            instance="misskey.io",
            created_at="2026-01-02T00:00:00Z",
            type=NotificationType.FOLLOW,
            raw_type="follow",
            user=User(id="ulive", username="live"),
        ),
    )
    assert vm.notifications[0].id == "ntf040"
    assert vm.window_offset == 41

    # follow_latest jumps back to newest notification
    vm.set_follow_latest(True)
    assert vm.window_offset == 0
    assert vm.notifications[0].id == "ntf_live"
    assert len(vm.notifications) == 100

    vm.dispose()
    await model.aclose()


async def test_tui_listview_stays_bounded_at_100_and_slides_incrementally(tmp_path: Path) -> None:
    page1 = [_make_note_dict(f"n{i:03d}", f"note {i}") for i in range(100)]
    page2 = [_make_note_dict(f"n{i:03d}", f"note {i}") for i in range(100, 130)]

    cfg = ConfigRepository(tmp_path)
    api = _paginated_api({None: page1, "n099": page2})
    model = AppModel(config=cfg, api=api)
    app = MistTuiApp(model=model, auto_load_timeline=False)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert await app.timeline_vm.refresh(limit=100) is True
        await pilot.pause()
        await pilot.pause()

        note_list = app.screen.query_one("#note-list", ListView)
        assert len(note_list.children) == 100
        # Grab widget identity of n050 (index 50) which stays inside the sliding window
        widget_n050 = note_list.children[50]

        # Load 30 older notes -> window slides downward to n030..n129 (still 100 widgets!)
        # And n050 shifts from index 50 to index 20 WITHOUT recreating its DOM widget!
        app.timeline_vm.select_note("n095")
        await pilot.pause()
        assert await app.timeline_vm.load_more(limit=30) is True
        await pilot.pause()
        await pilot.pause()

        assert len(note_list.children) == 100
        assert note_list.children[20] is widget_n050
        status_text = str(app.screen.query_one("#tl-status", Static).render())
        assert "⏪過去閲覧" in status_text

        # Slide back up via load_newer -> n050 returns to index 50 with SAME DOM widget!
        assert app.timeline_vm.load_newer(step=30) is True
        await pilot.pause()
        await pilot.pause()
        assert len(note_list.children) == 100
        assert note_list.children[50] is widget_n050
        status_text_back = str(app.screen.query_one("#tl-status", Static).render())
        assert "⏪過去閲覧" not in status_text_back


async def test_selected_note_and_viewport_stay_anchored_on_streaming_prepend(
    tmp_path: Path,
) -> None:
    """Streaming prepends must keep selected note's screen position fixed and never
    yank the viewport back to an off-screen selected note."""
    page1 = [_make_note_dict(f"n{i:03d}", f"note body {i}") for i in range(40)]
    cfg = ConfigRepository(tmp_path)
    api = _paginated_api({None: page1})
    model = AppModel(config=cfg, api=api)
    app = MistTuiApp(model=model, auto_load_timeline=False)

    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert await app.timeline_vm.refresh(limit=40) is True
        await pilot.pause()
        await pilot.pause()

        note_list = app.screen.query_one("#note-list", ListView)
        assert len(note_list.children) == 40

        # 1) Select n002 (visible on screen) and record its exact screen-relative Y
        app.timeline_vm.select_note("n002")
        await pilot.pause()
        w_n002 = note_list.children[2]
        screen_y_before = float(w_n002.virtual_region.y) - float(note_list.scroll_y)

        # Prepend 5 new streaming notes while follow_latest is OFF
        for i in range(5):
            model.note_store.prepend_timeline_note(
                "misskey.io",
                TimelineType.LOCAL,
                _make_note(f"live_a_{i}", f"live arrival {i}"),
            )
        await pilot.pause(0.15)
        await pilot.pause()

        assert app.timeline_vm.selected_note_id == "n002"
        assert note_list.index == 7
        assert note_list.children[7] is w_n002
        screen_y_after = float(w_n002.virtual_region.y) - float(note_list.scroll_y)
        assert screen_y_after == screen_y_before

        # 2) Scroll far down so selected n002 is OFF-SCREEN above, viewing around n025
        w_n025 = note_list.children[30]  # 5 live + 25
        target_scroll = float(w_n025.virtual_region.y)
        note_list.scroll_to(y=target_scroll, animate=False, immediate=True, force=True)
        await pilot.pause()
        n025_screen_y_before = float(w_n025.virtual_region.y) - float(note_list.scroll_y)
        assert float(note_list.scroll_y) > float(w_n002.virtual_region.bottom)

        # Prepend 4 more streaming notes: viewport MUST stay on n025 and NOT jump back to n002!
        for i in range(4):
            model.note_store.prepend_timeline_note(
                "misskey.io",
                TimelineType.LOCAL,
                _make_note(f"live_b_{i}", f"live arrival b {i}"),
            )
        await pilot.pause(0.15)
        await pilot.pause()

        assert app.timeline_vm.selected_note_id == "n002"
        assert note_list.index == 11
        assert float(note_list.scroll_y) > float(w_n002.virtual_region.bottom)
        n025_screen_y_after = float(w_n025.virtual_region.y) - float(note_list.scroll_y)
        assert n025_screen_y_after == n025_screen_y_before

        # 3) Enabling follow_latest immediately jumps to newest note at top (scroll_y == 0)
        app.timeline_vm.set_follow_latest(True)
        await pilot.pause()
        assert app.timeline_vm.selected_note_id == "live_b_3"
        assert note_list.index == 0
        assert note_list.scroll_y == 0

        # Streaming while follow_latest=True keeps index 0 at scroll_y == 0
        model.note_store.prepend_timeline_note(
            "misskey.io",
            TimelineType.LOCAL,
            _make_note("live_top", "newest on top"),
        )
        await pilot.pause(0.15)
        await pilot.pause()
        assert app.timeline_vm.selected_note_id == "live_top"
        assert note_list.index == 0
        assert note_list.scroll_y == 0


async def test_selected_note_near_bottom_of_100_window_is_not_evicted_by_streaming(
    tmp_path: Path,
) -> None:
    page1 = [_make_note_dict(f"n{i:03d}", f"note {i}") for i in range(100)]
    cfg = ConfigRepository(tmp_path)
    api = _paginated_api({None: page1})
    model = AppModel(config=cfg, api=api)
    vm = TimelineViewModel(model)

    assert await vm.refresh(limit=100) is True
    vm.select_note("n098")
    assert vm.window_offset == 0

    # Prepend 5 notes: n098 would be pushed to index 103 (> 99) if not protected!
    for i in range(5):
        model.note_store.prepend_timeline_note(
            "misskey.io",
            TimelineType.LOCAL,
            _make_note(f"evict_guard_{i}", f"guard {i}"),
        )

    assert vm.selected_note_id == "n098"
    assert any(n.note_id == "n098" for n in vm.notes)
    assert len(vm.notes) == 100
    assert vm.window_offset > 0

    vm.dispose()
    await model.aclose()

