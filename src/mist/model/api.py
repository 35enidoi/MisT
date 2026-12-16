"""Thin async Misskey REST API client powered by httpx.AsyncClient."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

import httpx

from mist import __version__
from mist.model.domain import (
    Emoji,
    InstanceMeta,
    MiAuthSession,
    Note,
    NoteDraft,
    Notification,
    TimelineType,
    User,
    Visibility,
    normalize_instance,
)
from mist.model.errors import (
    ApiError,
    AuthRequiredError,
    MiAuthFailedError,
    NetworkError,
)

logger = logging.getLogger(__name__)

DEFAULT_APP_NAME = "MisT"
DEFAULT_MIAUTH_PERMISSIONS: tuple[str, ...] = (
    "read:account",
    "write:account",
    "read:notes",
    "write:notes",
    "read:reactions",
    "write:reactions",
    "read:notifications",
    "write:notifications",
)

_TIMELINE_ENDPOINTS: dict[TimelineType, str] = {
    TimelineType.HOME: "notes/timeline",
    TimelineType.LOCAL: "notes/local-timeline",
    TimelineType.HYBRID: "notes/hybrid-timeline",
    TimelineType.GLOBAL: "notes/global-timeline",
}


class MisskeyApiClient:
    """Async REST client for Misskey-compatible instances."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._owns_client = client is None
        self._client = (
            client
            if client is not None
            else httpx.AsyncClient(
                timeout=httpx.Timeout(timeout),
                headers={"User-Agent": f"MisT/{__version__}"},
            )
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> MisskeyApiClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def create_miauth_session(
        self,
        instance: str,
        *,
        app_name: str = DEFAULT_APP_NAME,
        permissions: Sequence[str] = DEFAULT_MIAUTH_PERMISSIONS,
    ) -> MiAuthSession:
        host = normalize_instance(instance)
        session_id = str(uuid.uuid4())
        query = urlencode(
            {
                "name": app_name,
                "permission": ",".join(permissions),
            }
        )
        url = f"https://{host}/miauth/{session_id}?{query}"
        return MiAuthSession(session_id=session_id, instance=host, url=url)

    async def check_miauth(self, session: MiAuthSession) -> tuple[str, User]:
        data = await self._post(
            session.instance,
            f"miauth/{session.session_id}/check",
            {},
        )
        if not isinstance(data, Mapping) or not data.get("ok"):
            raise MiAuthFailedError("MiAuth session was not approved yet")

        token = data.get("token")
        raw_user = data.get("user")
        if not isinstance(token, str) or not token:
            raise MiAuthFailedError("MiAuth response did not include a token")

        user = (
            User.from_dict(raw_user)
            if isinstance(raw_user, Mapping)
            else User(id="", username="unknown")
        )
        return token, user

    async def get_meta(self, instance: str) -> InstanceMeta:
        host = normalize_instance(instance)
        data = await self._post(host, "meta", {"detail": False})
        if not isinstance(data, Mapping):
            raise ApiError("Unexpected /api/meta response format")
        return InstanceMeta.from_dict(host, data)

    async def fetch_bytes(self, url: str) -> bytes:
        try:
            response = await self._client.get(url, follow_redirects=True)
        except httpx.TimeoutException as exc:
            raise NetworkError(str(exc), timed_out=True) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(str(exc)) from exc

        if response.status_code >= 400:
            raise ApiError(
                f"Failed to fetch asset ({response.status_code})",
                status_code=response.status_code,
            )
        return response.content

    async def verify_token(self, instance: str, token: str) -> User:
        host = normalize_instance(instance)
        cleaned_token = token.strip()
        if not cleaned_token:
            raise AuthRequiredError("Token is empty")
        data = await self._post(host, "i", {}, token=cleaned_token)
        if not isinstance(data, Mapping):
            raise ApiError("Unexpected /api/i response format")
        return User.from_dict(data)

    async def get_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        *,
        token: str | None = None,
        limit: int = 30,
        since_id: str | None = None,
        until_id: str | None = None,
    ) -> list[Note]:
        host = normalize_instance(instance)
        if timeline.requires_auth and not token:
            raise AuthRequiredError(f"{timeline.value} requires authentication")

        payload: dict[str, Any] = {"limit": limit}
        if since_id is not None:
            payload["sinceId"] = since_id
        if until_id is not None:
            payload["untilId"] = until_id

        endpoint = _TIMELINE_ENDPOINTS[timeline]
        data = await self._post(host, endpoint, payload, token=token)
        if not isinstance(data, list):
            raise ApiError(f"Unexpected response format for {endpoint}")

        return [
            Note.from_dict(host, item)
            for item in data
            if isinstance(item, Mapping)
        ]

    async def get_note(
        self,
        instance: str,
        note_id: str,
        *,
        token: str | None = None,
    ) -> Note:
        host = normalize_instance(instance)
        data = await self._post(host, "notes/show", {"noteId": note_id}, token=token)
        if not isinstance(data, Mapping):
            raise ApiError("Unexpected response format for notes/show")
        return Note.from_dict(host, data)

    async def create_note(
        self,
        instance: str,
        *,
        token: str,
        text: str | None = None,
        cw: str | None = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Sequence[str] | None = None,
        reply_id: str | None = None,
        renote_id: str | None = None,
    ) -> Note:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Creating a note requires authentication")

        payload: dict[str, Any] = {"visibility": visibility.value}
        if text is not None and text != "":
            payload["text"] = text
        if cw is not None and cw != "":
            payload["cw"] = cw
        if visible_user_ids:
            payload["visibleUserIds"] = list(dict.fromkeys(visible_user_ids))
        if reply_id is not None:
            payload["replyId"] = reply_id
        if renote_id is not None:
            payload["renoteId"] = renote_id

        data = await self._post(host, "notes/create", payload, token=token)
        if isinstance(data, Mapping) and isinstance(data.get("createdNote"), Mapping):
            return Note.from_dict(host, data["createdNote"])
        if isinstance(data, Mapping) and data.get("id"):
            return Note.from_dict(host, data)
        raise ApiError("Unexpected response format for notes/create")

    async def list_drafts(
        self,
        instance: str,
        *,
        token: str,
        limit: int = 30,
    ) -> list[NoteDraft]:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Listing note drafts requires authentication")
        data = await self._post(
            host,
            "notes/drafts/list",
            {"limit": limit, "scheduled": False},
            token=token,
        )
        if not isinstance(data, list):
            raise ApiError("Unexpected response format for notes/drafts/list")
        return [
            NoteDraft.from_dict(host, item)
            for item in data
            if isinstance(item, Mapping) and item.get("id")
        ]

    async def create_draft(
        self,
        instance: str,
        *,
        token: str,
        text: str | None = None,
        cw: str | None = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Sequence[str] | None = None,
        reply_id: str | None = None,
        renote_id: str | None = None,
    ) -> NoteDraft:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Creating a note draft requires authentication")

        payload = _build_draft_payload(
            text=text,
            cw=cw,
            visibility=visibility,
            visible_user_ids=visible_user_ids,
            reply_id=reply_id,
            renote_id=renote_id,
        )
        data = await self._post(host, "notes/drafts/create", payload, token=token)
        if isinstance(data, Mapping) and isinstance(data.get("createdDraft"), Mapping):
            return NoteDraft.from_dict(host, data["createdDraft"])
        if isinstance(data, Mapping) and data.get("id"):
            return NoteDraft.from_dict(host, data)
        raise ApiError("Unexpected response format for notes/drafts/create")

    async def update_draft(
        self,
        instance: str,
        draft_id: str,
        *,
        token: str,
        text: str | None = None,
        cw: str | None = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Sequence[str] | None = None,
        reply_id: str | None = None,
        renote_id: str | None = None,
    ) -> NoteDraft:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Updating a note draft requires authentication")

        payload = _build_draft_payload(
            text=text,
            cw=cw,
            visibility=visibility,
            visible_user_ids=visible_user_ids,
            reply_id=reply_id,
            renote_id=renote_id,
        )
        payload["draftId"] = draft_id
        data = await self._post(host, "notes/drafts/update", payload, token=token)
        if isinstance(data, Mapping) and isinstance(data.get("updatedDraft"), Mapping):
            return NoteDraft.from_dict(host, data["updatedDraft"])
        if isinstance(data, Mapping) and data.get("id"):
            return NoteDraft.from_dict(host, data)
        # Some forks return 204 No Content on update
        return NoteDraft(
            id=draft_id,
            instance=host,
            created_at="",
            text=text,
            cw=cw,
            visibility=visibility,
            visible_user_ids=tuple(visible_user_ids or ()),
            reply_id=reply_id,
            renote_id=renote_id,
        )

    async def delete_draft(
        self,
        instance: str,
        draft_id: str,
        *,
        token: str,
    ) -> None:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Deleting a note draft requires authentication")
        await self._post(host, "notes/drafts/delete", {"draftId": draft_id}, token=token)

    async def search_users(
        self,
        instance: str,
        query: str,
        *,
        token: str | None = None,
        limit: int = 20,
    ) -> list[User]:
        host = normalize_instance(instance)
        cleaned = query.strip()
        if not cleaned:
            return []
        data = await self._post(
            host,
            "users/search",
            {"query": cleaned, "limit": limit, "origin": "combined", "detail": False},
            token=token,
        )
        if not isinstance(data, list):
            raise ApiError("Unexpected response format for users/search")
        return [
            User.from_dict(item)
            for item in data
            if isinstance(item, Mapping) and item.get("id")
        ]

    async def get_users_by_ids(
        self,
        instance: str,
        user_ids: Sequence[str],
        *,
        token: str | None = None,
    ) -> list[User]:
        host = normalize_instance(instance)
        unique_ids = list(dict.fromkeys(uid for uid in user_ids if uid))
        if not unique_ids:
            return []
        data = await self._post(
            host,
            "users/show",
            {"userIds": unique_ids},
            token=token,
        )
        if not isinstance(data, list):
            return []
        return [
            User.from_dict(item)
            for item in data
            if isinstance(item, Mapping) and item.get("id")
        ]

    async def create_reaction(
        self,
        instance: str,
        note_id: str,
        reaction: str,
        *,
        token: str,
    ) -> None:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Creating a reaction requires authentication")
        await self._post(
            host,
            "notes/reactions/create",
            {"noteId": note_id, "reaction": reaction},
            token=token,
        )

    async def get_emojis(self, instance: str) -> list[Emoji]:
        host = normalize_instance(instance)
        data = await self._get_json(host, "emojis")
        raw_emojis = data.get("emojis") if isinstance(data, Mapping) else data
        if not isinstance(raw_emojis, list):
            raise ApiError("Unexpected response format for emojis")
        return [
            Emoji.from_dict(host, item)
            for item in raw_emojis
            if isinstance(item, Mapping) and item.get("name")
        ]

    async def get_notifications(
        self,
        instance: str,
        *,
        token: str,
        limit: int = 50,
        until_id: str | None = None,
    ) -> list[Notification]:
        host = normalize_instance(instance)
        if not token:
            raise AuthRequiredError("Fetching notifications requires authentication")
        payload: dict[str, Any] = {"limit": limit}
        if until_id is not None:
            payload["untilId"] = until_id
        data = await self._post(
            host,
            "i/notifications",
            payload,
            token=token,
        )
        if not isinstance(data, list):
            raise ApiError("Unexpected response format for i/notifications")
        return [
            Notification.from_dict(host, item)
            for item in data
            if isinstance(item, Mapping)
        ]

    async def _get_json(self, host: str, endpoint: str) -> Any:
        url = f"https://{host}/api/{endpoint}"
        try:
            response = await self._client.get(url)
        except httpx.TimeoutException as exc:
            logger.warning("GET /api/%s on %s timed out", endpoint, host)
            raise NetworkError(str(exc), timed_out=True) from exc
        except httpx.HTTPError as exc:
            logger.warning("GET /api/%s on %s failed: %s", endpoint, host, exc)
            raise NetworkError(str(exc)) from exc

        if response.status_code >= 400:
            err = self._build_api_error(response)
            logger.warning("GET /api/%s on %s returned HTTP %s (%s)", endpoint, host, err.status_code, err.api_code)
            raise err
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(
                f"Invalid JSON from /api/{endpoint}",
                status_code=response.status_code,
            ) from exc

    async def _post(
        self,
        host: str,
        endpoint: str,
        payload: Mapping[str, Any],
        *,
        token: str | None = None,
    ) -> Any:
        url = f"https://{host}/api/{endpoint}"
        body = dict(payload)
        if token:
            body["i"] = token

        try:
            response = await self._client.post(url, json=body)
        except httpx.TimeoutException as exc:
            logger.warning("POST /api/%s on %s timed out", endpoint, host)
            raise NetworkError(str(exc), timed_out=True) from exc
        except httpx.HTTPError as exc:
            logger.warning("POST /api/%s on %s failed: %s", endpoint, host, exc)
            raise NetworkError(str(exc)) from exc

        if response.status_code >= 400:
            err = self._build_api_error(response)
            logger.warning("POST /api/%s on %s returned HTTP %s (%s)", endpoint, host, err.status_code, err.api_code)
            raise err

        if response.status_code == 204 or not response.content:
            return None

        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(
                f"Invalid JSON from /api/{endpoint}",
                status_code=response.status_code,
            ) from exc

    @staticmethod
    def _build_api_error(response: httpx.Response) -> ApiError:
        api_code: str | None = None
        detail = f"HTTP {response.status_code}"
        try:
            err_json = response.json()
        except ValueError:
            err_json = None
        if isinstance(err_json, Mapping):
            err_obj = err_json.get("error")
            if isinstance(err_obj, Mapping):
                raw_code = err_obj.get("code")
                raw_msg = err_obj.get("message")
                if isinstance(raw_code, str):
                    api_code = raw_code
                if isinstance(raw_msg, str):
                    detail = raw_msg
        return ApiError(
            detail,
            status_code=response.status_code,
            api_code=api_code,
        )


def _build_draft_payload(
    *,
    text: str | None,
    cw: str | None,
    visibility: Visibility,
    visible_user_ids: Sequence[str] | None,
    reply_id: str | None,
    renote_id: str | None,
) -> dict[str, Any]:
    """Build a Misskey notes/drafts/{create,update} payload honoring minLength constraints."""
    cleaned_cw = cw.strip() if isinstance(cw, str) and cw.strip() else None
    cleaned_text = text if isinstance(text, str) and text != "" else None
    payload: dict[str, Any] = {
        "visibility": visibility.value,
        "text": cleaned_text,
        "cw": cleaned_cw,
        "replyId": reply_id,
        "renoteId": renote_id,
        "visibleUserIds": list(dict.fromkeys(visible_user_ids)) if visible_user_ids else [],
    }
    return payload
