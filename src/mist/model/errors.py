"""UI 非依存のドメインエラーコードおよび例外階層。"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Optional


class ErrorCode(StrEnum):
    """View 層で翻訳メッセージへ変換される構造化エラーコード。"""

    AUTH_REQUIRED = "auth_required"
    INVALID_INSTANCE = "invalid_instance"
    NETWORK_ERROR = "network_error"
    TIMEOUT = "timeout"
    API_ERROR = "api_error"
    UNAUTHORIZED = "unauthorized"
    MIAUTH_FAILED = "miauth_failed"
    NOT_FOUND = "not_found"
    VALIDATION_ERROR = "validation_error"
    UNKNOWN = "unknown"


class MistError(Exception):
    """構造化エラーコード `ErrorCode` を保持するドメイン基底例外。"""

    def __init__(
        self,
        code: ErrorCode,
        detail: Optional[str] = None,
        *,
        params: Optional[dict[str, Any]] = None,
    ) -> None:
        """エラーコード・詳細情報・翻訳用パラメータを設定して例外を初期化する。"""
        self.code = code
        self.detail = detail
        self.params: dict[str, Any] = dict(params) if params else {}

        error_message = f"{code.value}: {detail}" if detail else code.value
        super().__init__(error_message)


class AuthRequiredError(MistError):
    """認証済みアカウントが必要な操作を未ログイン状態で実行した際の例外。"""

    def __init__(self, detail: Optional[str] = None) -> None:
        """認証必須エラー（`AUTH_REQUIRED`）を初期化する。"""
        super().__init__(ErrorCode.AUTH_REQUIRED, detail)


class InvalidInstanceError(MistError):
    """インスタンスのホスト名または URL が空・不正な形式だった際の例外。"""

    def __init__(self, instance: str) -> None:
        """不正インスタンスエラー（`INVALID_INSTANCE`）を初期化する。"""
        super().__init__(
            ErrorCode.INVALID_INSTANCE,
            f"Invalid instance: {instance!r}",
            params={"instance": instance},
        )


class NetworkError(MistError):
    """通信接続エラーやトランスポート障害が発生した際の例外。"""

    def __init__(self, detail: Optional[str] = None, *, timed_out: bool = False) -> None:
        """タイムアウト有無に応じてエラーコードを選択し、通信例外を初期化する。"""
        error_code = ErrorCode.TIMEOUT if timed_out else ErrorCode.NETWORK_ERROR

        super().__init__(error_code, detail)


class ApiError(MistError):
    """Misskey API がエラーステータスを返却した際の例外。"""

    def __init__(
        self,
        detail: Optional[str] = None,
        *,
        status_code: Optional[int] = None,
        api_code: Optional[str] = None,
    ) -> None:
        """HTTP ステータスコードに応じて適切な `ErrorCode` を割り当てて初期化する。"""
        if status_code in (401, 403):
            # 認証失敗・権限不足のステータスは UNAUTHORIZED として分類する
            error_code = ErrorCode.UNAUTHORIZED
        elif status_code == 404:
            # 対象リソース未検出のステータスは NOT_FOUND として分類する
            error_code = ErrorCode.NOT_FOUND
        else:
            # その他の HTTP エラーは汎用 API エラーとして分類する
            error_code = ErrorCode.API_ERROR

        self.status_code = status_code
        self.api_code = api_code

        super().__init__(
            error_code,
            detail,
            params={
                "status_code": status_code,
                "api_code": api_code or "",
                "detail": detail or "",
            },
        )


class MiAuthFailedError(MistError):
    """MiAuth 認証の検証に失敗した際の例外。"""

    def __init__(self, detail: Optional[str] = None) -> None:
        """MiAuth 認証失敗エラー（`MIAUTH_FAILED`）を初期化する。"""
        super().__init__(ErrorCode.MIAUTH_FAILED, detail)
