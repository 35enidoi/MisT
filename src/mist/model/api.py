"""httpx.AsyncClient を利用した軽量な非同期 Misskey REST API クライアント。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Optional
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
    """Misskey 互換インスタンス向けの非同期 REST API クライアント。"""

    def __init__(
        self,
        *,
        client: Optional[httpx.AsyncClient] = None,
        timeout: float = 15.0,
    ) -> None:
        """API クライアントを初期化する。

        Args:
            client: 外部から注入する既存の AsyncClient。未指定時は内部生成する。
            timeout: 内部生成するクライアントのタイムアウト秒数。
        """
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
        """内部生成した HTTP クライアントを明示的にクローズする。"""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> MisskeyApiClient:
        """非同期コンテキストマネージャ開始時に自身を返す。"""
        return self

    async def __aexit__(self, *_: object) -> None:
        """非同期コンテキストマネージャ終了時にクライアントをクローズする。"""
        await self.aclose()

    def create_miauth_session(
        self,
        instance: str,
        *,
        app_name: str = DEFAULT_APP_NAME,
        permissions: Sequence[str] = DEFAULT_MIAUTH_PERMISSIONS,
    ) -> MiAuthSession:
        """MiAuth 認証用のセッション ID と認可 URL を生成する。"""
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
        """MiAuth セッションの承認状態を確認し、トークンとユーザー情報を取得する。"""
        response_data = await self._post(
            session.instance,
            f"miauth/{session.session_id}/check",
            {},
        )

        if not isinstance(response_data, Mapping) or not response_data.get("ok"):
            # レスポンス形式が不正、またはユーザーによる承認がまだ完了していない場合は失敗とする
            raise MiAuthFailedError("MiAuth session was not approved yet")

        token = response_data.get("token")
        raw_user = response_data.get("user")

        if not isinstance(token, str) or not token:
            # 承認済みレスポンスに有効なアクセストークンが含まれない場合は失敗とする
            raise MiAuthFailedError("MiAuth response did not include a token")

        user = (
            User.from_dict(raw_user)
            if isinstance(raw_user, Mapping)
            else User(id="", username="unknown")
        )

        return token, user

    async def get_meta(self, instance: str) -> InstanceMeta:
        """対象インスタンスのメタ情報（/api/meta）を取得する。"""
        host = normalize_instance(instance)

        response_data = await self._post(host, "meta", {"detail": False})

        if not isinstance(response_data, Mapping):
            raise ApiError("Unexpected /api/meta response format")

        return InstanceMeta.from_dict(host, response_data)

    async def fetch_bytes(self, url: str) -> bytes:
        """指定 URL からアイコン等のバイナリデータを取得する。"""
        try:
            response = await self._client.get(url, follow_redirects=True)
        except httpx.TimeoutException as exc:
            raise NetworkError(str(exc), timed_out=True) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(str(exc)) from exc

        if response.status_code >= 400:
            # 4xx / 5xx 応答はアセット取得失敗の API エラーとして送出する
            raise ApiError(
                f"Failed to fetch asset ({response.status_code})",
                status_code=response.status_code,
            )

        return response.content

    async def verify_token(self, instance: str, token: str) -> User:
        """アクセストークンを /api/i で検証し、ログイン中ユーザー情報を返す。"""
        host = normalize_instance(instance)
        cleaned_token = token.strip()

        if not cleaned_token:
            raise AuthRequiredError("Token is empty")

        response_data = await self._post(host, "i", {}, token=cleaned_token)

        if not isinstance(response_data, Mapping):
            raise ApiError("Unexpected /api/i response format")

        return User.from_dict(response_data)

    async def get_timeline(
        self,
        instance: str,
        timeline: TimelineType,
        *,
        token: Optional[str] = None,
        limit: int = 30,
        since_id: Optional[str] = None,
        until_id: Optional[str] = None,
    ) -> list[Note]:
        """指定タイムラインのノート一覧を取得する。"""
        host = normalize_instance(instance)

        if timeline.requires_auth and not token:
            # ホーム／ソーシャルなど認証必須タイムラインでトークン未設定の場合は拒否する
            raise AuthRequiredError(f"{timeline.value} requires authentication")

        payload: dict[str, Any] = {"limit": limit}

        if since_id is not None:
            payload["sinceId"] = since_id
        if until_id is not None:
            payload["untilId"] = until_id

        endpoint = _TIMELINE_ENDPOINTS[timeline]

        response_data = await self._post(host, endpoint, payload, token=token)

        if not isinstance(response_data, list):
            raise ApiError(f"Unexpected response format for {endpoint}")

        return [
            Note.from_dict(host, raw_note)
            for raw_note in response_data
            if isinstance(raw_note, Mapping)
        ]

    async def get_note(
        self,
        instance: str,
        note_id: str,
        *,
        token: Optional[str] = None,
    ) -> Note:
        """指定 ID の単一ノート詳細（/api/notes/show）を取得する。"""
        host = normalize_instance(instance)

        response_data = await self._post(host, "notes/show", {"noteId": note_id}, token=token)

        if not isinstance(response_data, Mapping):
            raise ApiError("Unexpected response format for notes/show")

        return Note.from_dict(host, response_data)

    async def create_note(
        self,
        instance: str,
        *,
        token: str,
        text: Optional[str] = None,
        cw: Optional[str] = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Optional[Sequence[str]] = None,
        reply_id: Optional[str] = None,
        renote_id: Optional[str] = None,
    ) -> Note:
        """新規ノート（通常投稿・返信・リノート・ダイレクト投稿）を作成する。"""
        host = normalize_instance(instance)

        if not token:
            raise AuthRequiredError("Creating a note requires authentication")

        payload: dict[str, Any] = {"visibility": visibility.value}

        if text is not None and text != "":
            payload["text"] = text
        if cw is not None and cw != "":
            payload["cw"] = cw
        if visible_user_ids:
            # 順序を維持したまま重複する宛先ユーザー ID を取り除く
            payload["visibleUserIds"] = list(dict.fromkeys(visible_user_ids))
        if reply_id is not None:
            payload["replyId"] = reply_id
        if renote_id is not None:
            payload["renoteId"] = renote_id

        response_data = await self._post(host, "notes/create", payload, token=token)

        if isinstance(response_data, Mapping) and isinstance(response_data.get("createdNote"), Mapping):
            # 標準的な notes/create レスポンスの createdNote オブジェクトからノートを復元する
            return Note.from_dict(host, response_data["createdNote"])

        if isinstance(response_data, Mapping) and response_data.get("id"):
            # 一部の互換実装でノートオブジェクト本体が直接返された場合はそのまま復元する
            return Note.from_dict(host, response_data)

        raise ApiError("Unexpected response format for notes/create")

    async def list_drafts(
        self,
        instance: str,
        *,
        token: str,
        limit: int = 30,
    ) -> list[NoteDraft]:
        """認証ユーザーの下書き一覧（予約投稿を除く）を取得する。"""
        host = normalize_instance(instance)

        if not token:
            raise AuthRequiredError("Listing note drafts requires authentication")

        response_data = await self._post(
            host,
            "notes/drafts/list",
            {"limit": limit, "scheduled": False},
            token=token,
        )

        if not isinstance(response_data, list):
            raise ApiError("Unexpected response format for notes/drafts/list")

        return [
            NoteDraft.from_dict(host, raw_draft)
            for raw_draft in response_data
            if isinstance(raw_draft, Mapping) and raw_draft.get("id")
        ]

    async def create_draft(
        self,
        instance: str,
        *,
        token: str,
        text: Optional[str] = None,
        cw: Optional[str] = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Optional[Sequence[str]] = None,
        reply_id: Optional[str] = None,
        renote_id: Optional[str] = None,
    ) -> NoteDraft:
        """新しいノート下書きをサーバー上に作成する。"""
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

        response_data = await self._post(host, "notes/drafts/create", payload, token=token)

        if isinstance(response_data, Mapping) and isinstance(response_data.get("createdDraft"), Mapping):
            # 標準レスポンスの createdDraft ラッパーから下書きを復元する
            return NoteDraft.from_dict(host, response_data["createdDraft"])

        if isinstance(response_data, Mapping) and response_data.get("id"):
            # 下書きオブジェクト本体が直接返された場合はそのまま復元する
            return NoteDraft.from_dict(host, response_data)

        raise ApiError("Unexpected response format for notes/drafts/create")

    async def update_draft(
        self,
        instance: str,
        draft_id: str,
        *,
        token: str,
        text: Optional[str] = None,
        cw: Optional[str] = None,
        visibility: Visibility = Visibility.PUBLIC,
        visible_user_ids: Optional[Sequence[str]] = None,
        reply_id: Optional[str] = None,
        renote_id: Optional[str] = None,
    ) -> NoteDraft:
        """既存のノート下書きをサーバー上で更新する。"""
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

        response_data = await self._post(host, "notes/drafts/update", payload, token=token)

        if isinstance(response_data, Mapping) and isinstance(response_data.get("updatedDraft"), Mapping):
            # 標準レスポンスの updatedDraft ラッパーから更新後の下書きを復元する
            return NoteDraft.from_dict(host, response_data["updatedDraft"])

        if isinstance(response_data, Mapping) and response_data.get("id"):
            # 更新後の下書きオブジェクトが直接返された場合はそのまま復元する
            return NoteDraft.from_dict(host, response_data)

        # 一部のフォーク実装では更新時に 204 No Content を返すため、送信内容から下書きオブジェクトを構築する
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
        """指定 ID のノート下書きをサーバーから削除する。"""
        host = normalize_instance(instance)

        if not token:
            raise AuthRequiredError("Deleting a note draft requires authentication")

        await self._post(host, "notes/drafts/delete", {"draftId": draft_id}, token=token)

    async def search_users(
        self,
        instance: str,
        query: str,
        *,
        token: Optional[str] = None,
        limit: int = 20,
    ) -> list[User]:
        """キーワードに一致するユーザーをローカル・リモート横断で検索する。"""
        host = normalize_instance(instance)
        cleaned_query = query.strip()

        if not cleaned_query:
            return []

        response_data = await self._post(
            host,
            "users/search",
            {"query": cleaned_query, "limit": limit, "origin": "combined", "detail": False},
            token=token,
        )

        if not isinstance(response_data, list):
            raise ApiError("Unexpected response format for users/search")

        return [
            User.from_dict(raw_user)
            for raw_user in response_data
            if isinstance(raw_user, Mapping) and raw_user.get("id")
        ]

    async def get_users_by_ids(
        self,
        instance: str,
        user_ids: Sequence[str],
        *,
        token: Optional[str] = None,
    ) -> list[User]:
        """複数のユーザー ID からユーザー情報を一括取得する（/api/users/show）。"""
        host = normalize_instance(instance)
        unique_user_ids = list(dict.fromkeys(user_id for user_id in user_ids if user_id))

        if not unique_user_ids:
            return []

        response_data = await self._post(
            host,
            "users/show",
            {"userIds": unique_user_ids},
            token=token,
        )

        if not isinstance(response_data, list):
            return []

        return [
            User.from_dict(raw_user)
            for raw_user in response_data
            if isinstance(raw_user, Mapping) and raw_user.get("id")
        ]

    async def create_reaction(
        self,
        instance: str,
        note_id: str,
        reaction: str,
        *,
        token: str,
    ) -> None:
        """指定ノートに対してリアクションを付与する。"""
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
        """対象インスタンスのカスタム絵文字一覧（/api/emojis）を取得する。"""
        host = normalize_instance(instance)

        response_data = await self._get_json(host, "emojis")
        raw_emojis = response_data.get("emojis") if isinstance(response_data, Mapping) else response_data

        if not isinstance(raw_emojis, list):
            raise ApiError("Unexpected response format for emojis")

        return [
            Emoji.from_dict(host, raw_emoji)
            for raw_emoji in raw_emojis
            if isinstance(raw_emoji, Mapping) and raw_emoji.get("name")
        ]

    async def get_notifications(
        self,
        instance: str,
        *,
        token: str,
        limit: int = 50,
        until_id: Optional[str] = None,
    ) -> list[Notification]:
        """認証ユーザーの通知一覧（/api/i/notifications）を取得する。"""
        host = normalize_instance(instance)

        if not token:
            raise AuthRequiredError("Fetching notifications requires authentication")

        payload: dict[str, Any] = {"limit": limit}

        if until_id is not None:
            payload["untilId"] = until_id

        response_data = await self._post(
            host,
            "i/notifications",
            payload,
            token=token,
        )

        if not isinstance(response_data, list):
            raise ApiError("Unexpected response format for i/notifications")

        return [
            Notification.from_dict(host, raw_notification)
            for raw_notification in response_data
            if isinstance(raw_notification, Mapping)
        ]

    async def _get_json(self, host: str, endpoint: str) -> Any:
        """指定エンドポイントへ GET リクエストを送り JSON レスポンスを返す。"""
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
            # エラーレスポンスを解析してログ出力し ApiError を送出する
            api_error = self._build_api_error(response)
            logger.warning(
                "GET /api/%s on %s returned HTTP %s (%s)",
                endpoint,
                host,
                api_error.status_code,
                api_error.api_code,
            )
            raise api_error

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
        token: Optional[str] = None,
    ) -> Any:
        """指定エンドポイントへ JSON ボディ付き POST リクエストを送信する。"""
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
            # エラーレスポンスを解析してログ出力し ApiError を送出する
            api_error = self._build_api_error(response)
            logger.warning(
                "POST /api/%s on %s returned HTTP %s (%s)",
                endpoint,
                host,
                api_error.status_code,
                api_error.api_code,
            )
            raise api_error

        if response.status_code == 204 or not response.content:
            # 204 No Content または空ボディ応答の場合は None を返す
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
        """HTTP エラーレスポンスから Misskey API エラーコードと詳細文言を抽出する。"""
        api_code: Optional[str] = None
        detail = f"HTTP {response.status_code}"

        try:
            error_json = response.json()
        except ValueError:
            error_json = None

        if isinstance(error_json, Mapping):
            # Misskey 標準の {"error": {"code": ..., "message": ...}} 構造から詳細を取り出す
            error_body = error_json.get("error")

            if isinstance(error_body, Mapping):
                raw_code = error_body.get("code")
                raw_message = error_body.get("message")

                if isinstance(raw_code, str):
                    api_code = raw_code
                if isinstance(raw_message, str):
                    detail = raw_message

        return ApiError(
            detail,
            status_code=response.status_code,
            api_code=api_code,
        )


def _build_draft_payload(
    *,
    text: Optional[str],
    cw: Optional[str],
    visibility: Visibility,
    visible_user_ids: Optional[Sequence[str]],
    reply_id: Optional[str],
    renote_id: Optional[str],
) -> dict[str, Any]:
    """Misskey の minLength 制約を満たす notes/drafts/{create,update} 用ペイロードを構築する。"""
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
