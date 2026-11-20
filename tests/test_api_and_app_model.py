import json
from pathlib import Path

import httpx
import pytest

from mist.model.api import MisskeyApiClient
from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.config import ConfigRepository
from mist.model.domain import TimelineType
from mist.model.errors import ApiError, AuthRequiredError, ErrorCode, MiAuthFailedError, NetworkError


def _mock_api(handler) -> MisskeyApiClient:
    transport = httpx.MockTransport(handler)
    return MisskeyApiClient(client=httpx.AsyncClient(transport=transport))


async def test_api_client_get_timeline_and_auth_check() -> None:
    captured_requests: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((str(request.url), body))
        return httpx.Response(
            200,
            json=[
                {
                    "id": "note1",
                    "createdAt": "2026-01-01T00:00:00Z",
                    "text": "hello",
                    "user": {"id": "u1", "username": "alice"},
                }
            ],
        )

    api = _mock_api(handler)
    # LTL works without token
    notes = await api.get_timeline("misskey.io", TimelineType.LOCAL, limit=10)
    assert len(notes) == 1
    assert notes[0].text == "hello"
    assert captured_requests[0][0] == "https://misskey.io/api/notes/local-timeline"
    assert "i" not in captured_requests[0][1]

    # HTL requires auth
    with pytest.raises(AuthRequiredError):
        await api.get_timeline("misskey.io", TimelineType.HOME)

    # HTL succeeds with token
    notes_htl = await api.get_timeline("misskey.io", TimelineType.HOME, token="tok123")
    assert len(notes_htl) == 1
    assert captured_requests[1][1]["i"] == "tok123"


async def test_api_client_error_mapping() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/i"):
            return httpx.Response(
                401,
                json={"error": {"code": "AUTHENTICATION_FAILED", "message": "Invalid token"}},
            )
        raise httpx.ConnectTimeout("timed out")

    api = _mock_api(handler)
    with pytest.raises(ApiError) as exc_info:
        await api.verify_token("misskey.io", "bad")
    assert exc_info.value.code is ErrorCode.UNAUTHORIZED
    assert exc_info.value.api_code == "AUTHENTICATION_FAILED"

    with pytest.raises(NetworkError) as net_exc:
        await api.get_meta("misskey.io")
    assert net_exc.value.code is ErrorCode.TIMEOUT


async def test_api_client_miauth_flow() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "approved" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "token": "miauth-token",
                    "user": {"id": "u9", "username": "mia", "name": "Mia"},
                },
            )
        return httpx.Response(200, json={"ok": False})

    api = _mock_api(handler)
    session = api.create_miauth_session("misskey.io")
    assert session.url.startswith(f"https://misskey.io/miauth/{session.session_id}?")

    with pytest.raises(MiAuthFailedError):
        await api.check_miauth(session)

    approved_session = session.__class__(
        session_id="approved",
        instance="misskey.io",
        url="https://misskey.io/miauth/approved",
    )
    token, user = await api.check_miauth(approved_session)
    assert token == "miauth-token"
    assert user.username == "mia"


async def test_app_model_end_to_end_session_and_timeline(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/meta":
            return httpx.Response(
                200,
                json={
                    "name": "Example Misskey",
                    "version": "2025.5",
                    "iconUrl": "https://example.social/icon.png",
                },
            )
        if path == "/icon.png":
            return httpx.Response(200, content=b"\x89PNG-fake")
        if path == "/api/i":
            return httpx.Response(200, json={"id": "u1", "username": "takuto", "name": "Takuto"})
        if path == "/api/notes/timeline":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "n100",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "text": "home note",
                        "user": {"id": "u1", "username": "takuto"},
                    }
                ],
            )
        return httpx.Response(404)

    config = ConfigRepository(config_dir=tmp_path)
    model = AppModel(config=config, api=_mock_api(handler))
    session_log: list[SessionChangedEvent] = []
    model.session_events.subscribe(session_log.append)

    meta = await model.connect_instance("example.social")
    assert meta.name == "Example Misskey"
    assert model.current_instance == "example.social"
    assert model.is_logged_in is False

    icon = await model.fetch_instance_icon()
    assert icon == b"\x89PNG-fake"

    acc = await model.register_account_with_token("example.social", "tok-abc")
    assert model.is_logged_in is True
    assert model.current_account_id == acc.account_id
    assert model.current_user is not None
    assert model.current_user.username == "takuto"

    notes = await model.fetch_timeline(TimelineType.HOME)
    assert [n.id for n in notes] == ["n100"]

    # Removing the active account automatically logs out
    model.remove_account(acc.account_id)
    assert model.is_logged_in is False
    assert any(e.reason == "logged_out" for e in session_log)
