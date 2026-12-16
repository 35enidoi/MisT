"""コア設定リポジトリおよびフロントエンド固有設定のパススルー永続化ストア。"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Optional

from platformdirs import user_config_dir, user_data_dir

from mist.model.domain import (
    CORE_CONFIG_VERSION,
    DEFAULT_LANG,
    AccountConfig,
    CoreConfig,
    StorageMode,
    normalize_instance,
)
from mist.model.errors import ErrorCode, MistError
from mist.model.events import EventDispatcher

logger = logging.getLogger(__name__)

APP_NAME = "mist"
CONFIG_DIR_ENV = "MIST_CONFIG_DIR"
DATA_DIR_ENV = "MIST_DATA_DIR"
DB_PATH_ENV = "MIST_DB_PATH"
CORE_CONFIG_FILENAME = "config.json"
DEFAULT_DB_FILENAME = "mist.db"
_FRONTEND_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_UNSET: Any = object()


@dataclass(frozen=True, slots=True)
class ConfigChangedEvent:
    """コア設定またはフロントエンド固有設定が変更された際に発火されるイベント。"""

    reason: Literal[
        "accounts_changed",
        "default_account_changed",
        "lang_changed",
        "storage_mode_changed",
        "frontend_config_changed",
    ]
    frontend: Optional[str] = None


def get_config_dir() -> Path:
    """OS 標準の設定ディレクトリを解決する（環境変数 MIST_CONFIG_DIR で上書き可能）。"""
    override_dir = os.environ.get(CONFIG_DIR_ENV)

    if override_dir:
        return Path(override_dir)

    return Path(user_config_dir(APP_NAME))


def get_data_dir() -> Path:
    """OS 標準のデータディレクトリを解決する（環境変数 MIST_DATA_DIR で上書き可能）。"""
    override_dir = os.environ.get(DATA_DIR_ENV)

    if override_dir:
        return Path(override_dir)

    return Path(user_data_dir(APP_NAME))


def get_db_path() -> Path:
    """SQLite データベースファイルの保存先パスを解決する（環境変数 MIST_DB_PATH で上書き可能）。"""
    override_path = os.environ.get(DB_PATH_ENV)

    if override_path:
        return Path(override_path)

    return get_data_dir() / DEFAULT_DB_FILENAME


class ConfigRepository:
    """アプリ共通設定およびフロントエンド固有 JSON 設定の読み書きを管理するリポジトリ。"""

    def __init__(self, config_dir: Optional[Path] = None) -> None:
        """設定ディレクトリを解決し、保存済みのコア設定を読み込む。"""
        self._config_dir = config_dir if config_dir is not None else get_config_dir()
        self._core_path = self._config_dir / CORE_CONFIG_FILENAME
        self.events = EventDispatcher[ConfigChangedEvent]()

        self._config = self._load_core()

    @property
    def config_dir(self) -> Path:
        """設定ファイルのルートディレクトリを返す。"""
        return self._config_dir

    @property
    def core_path(self) -> Path:
        """コア設定ファイル（`config.json`）のパスを返す。"""
        return self._core_path

    @property
    def lang(self) -> str:
        """現在の表示言語コードを返す。"""
        return self._config.lang

    @property
    def storage_mode(self) -> StorageMode:
        """現在の SQLite ストレージモードを返す。"""
        return self._config.storage_mode

    @property
    def default_account_id(self) -> Optional[str]:
        """既定アカウントの ID（未設定時は `None`）を返す。"""
        return self._config.default_account_id

    @property
    def accounts(self) -> list[AccountConfig]:
        """登録済みアカウント一覧のディープコピーを返す。"""
        return [copy.deepcopy(account) for account in self._config.accounts]

    def get_account(self, account_id: str) -> Optional[AccountConfig]:
        """指定 ID に一致するアカウント設定のディープコピーを返す。見つからない場合は `None`。"""
        for account in self._config.accounts:
            if account.account_id == account_id:
                return copy.deepcopy(account)

        return None

    def get_default_account(self) -> Optional[AccountConfig]:
        """既定アカウントの設定を返す。未設定または存在しない場合は `None`。"""
        if self._config.default_account_id is None:
            return None

        return self.get_account(self._config.default_account_id)

    def add_account(
        self,
        *,
        instance: str,
        token: str,
        name: Optional[str] = None,
        username: Optional[str] = None,
        reaction_deck: Optional[list[str]] = None,
    ) -> AccountConfig:
        """新しいアカウント設定を検証・追加して永続化し、変更イベントを発火する。"""
        normalized_instance = normalize_instance(instance)
        cleaned_token = token.strip()

        if not cleaned_token:
            raise MistError(ErrorCode.VALIDATION_ERROR, "Token must not be empty")

        account = AccountConfig(
            account_id=str(uuid.uuid4()),
            instance=normalized_instance,
            token=cleaned_token,
            name=name,
            username=username,
            reaction_deck=list(reaction_deck) if reaction_deck else [],
        )

        self._config.accounts.append(account)
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="accounts_changed"))

        return copy.deepcopy(account)

    def update_account(
        self,
        account_id: str,
        *,
        name: Optional[str] = _UNSET,
        username: Optional[str] = _UNSET,
        reaction_deck: Optional[list[str]] = _UNSET,
    ) -> AccountConfig:
        """既存アカウントのプロフィールやリアクションデッキを更新して永続化する。

        引数を省略した場合（`_UNSET`）は現在値を維持し、`None` を明示指定した場合は値をクリアする。
        """
        target_account = self._find_account_mut(account_id)

        if name is not _UNSET:
            target_account.name = name

        if username is not _UNSET:
            target_account.username = username

        if reaction_deck is not _UNSET:
            # None が明示指定された場合は空リストへリセットし、指定時はコピーして保持する
            target_account.reaction_deck = list(reaction_deck) if reaction_deck is not None else []

        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="accounts_changed"))

        return copy.deepcopy(target_account)

    def remove_account(self, account_id: str) -> None:
        """指定アカウントを削除して永続化する。既定アカウントだった場合は既定設定も解除する。"""
        target_account = self._find_account_mut(account_id)
        self._config.accounts.remove(target_account)
        default_cleared = False

        if self._config.default_account_id == account_id:
            # 削除対象が既定アカウントだったため既定 ID をクリアし、追加通知フラグを立てる
            self._config.default_account_id = None
            default_cleared = True

        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="accounts_changed"))

        if default_cleared:
            self.events.emit(ConfigChangedEvent(reason="default_account_changed"))

    def set_default_account(self, account_id: Optional[str]) -> None:
        """既定アカウントを設定（または `None` で解除）して永続化する。"""
        if account_id is not None:
            # 存在しないアカウント ID が既定値に設定されないよう事前に存在確認する
            self._find_account_mut(account_id)

        self._config.default_account_id = account_id
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="default_account_changed"))

    def set_lang(self, lang: str) -> None:
        """表示言語コードを検証・更新して永続化する。"""
        cleaned_lang = lang.strip()

        if not cleaned_lang:
            raise MistError(ErrorCode.VALIDATION_ERROR, "Language code must not be empty")

        self._config.lang = cleaned_lang
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="lang_changed"))

    def set_storage_mode(self, mode: StorageMode | str) -> StorageMode:
        """SQLite ストレージモードを検証・更新して永続化する。"""
        if isinstance(mode, StorageMode):
            # すでに StorageMode Enum の場合はそのまま採用する
            parsed_mode = mode
        elif isinstance(mode, str):
            # 文字列入力は前後の空白を除去して StorageMode への変換を試みる
            try:
                parsed_mode = StorageMode(mode.strip())
            except ValueError as exc:
                raise MistError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unsupported storage mode: {mode!r}",
                ) from exc
        else:
            # 想定外の型はバリデーションエラーとして拒否する
            raise MistError(ErrorCode.VALIDATION_ERROR, f"Unsupported storage mode: {mode!r}")

        self._config.storage_mode = parsed_mode
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="storage_mode_changed"))

        return parsed_mode

    def save_core(self) -> None:
        """現在のコア設定をパーミッション制限（`0600`）付きでアトミックに保存する。"""
        self._write_json_atomic(
            self._core_path,
            asdict(self._config),
            restrict_permissions=True,
        )

    def load_frontend_config(
        self,
        frontend: str,
        default: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """フロントエンド固有の JSON 設定をスキーマ非解釈で読み込み、任意の既定値へマージする。"""
        config_path = self._frontend_path(frontend)
        merged_config: dict[str, Any] = copy.deepcopy(default) if default else {}

        if not config_path.exists():
            return merged_config

        try:
            raw_config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Failed to read frontend config %s; using defaults", config_path)
            return merged_config

        if isinstance(raw_config, dict):
            merged_config.update(raw_config)

        return merged_config

    def save_frontend_config(self, frontend: str, data: dict[str, Any]) -> None:
        """フロントエンド固有の JSON 設定をスキーマを解釈せずそのまま永続化する。"""
        config_path = self._frontend_path(frontend)

        self._write_json_atomic(config_path, data, restrict_permissions=False)
        self.events.emit(
            ConfigChangedEvent(reason="frontend_config_changed", frontend=frontend)
        )

    def _frontend_path(self, frontend: str) -> Path:
        """フロントエンド名を検証し、対応する設定ファイルのパスを返す。"""
        if not _FRONTEND_NAME_RE.match(frontend) or frontend == "config":
            # パストラバーサルやコア設定ファイル（config.json）の上書きを防ぐため不正名を拒否する
            raise MistError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid frontend config name: {frontend!r}",
            )

        return self._config_dir / f"{frontend}.json"

    def _find_account_mut(self, account_id: str) -> AccountConfig:
        """指定 ID に一致する内部アカウント設定（可変参照）を検索する。未検出時は `NOT_FOUND` を送出する。"""
        for account in self._config.accounts:
            if account.account_id == account_id:
                return account

        raise MistError(ErrorCode.NOT_FOUND, f"Account not found: {account_id}")

    def _load_core(self) -> CoreConfig:
        """ディスク上の `config.json` を防御的に読み込み、`CoreConfig` へ復元する。"""
        if not self._core_path.exists():
            return CoreConfig()

        try:
            raw_config = json.loads(self._core_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Corrupted core config %s; initializing fresh defaults", self._core_path)
            return CoreConfig()

        if not isinstance(raw_config, dict):
            return CoreConfig()

        lang = raw_config.get("lang")

        if not isinstance(lang, str) or not lang.strip():
            # 言語設定が欠落または空白のみの場合は既定言語へフォールバックする
            lang = DEFAULT_LANG

        accounts: list[AccountConfig] = []
        raw_accounts = raw_config.get("accounts")

        if isinstance(raw_accounts, list):
            for raw_account in raw_accounts:
                if not isinstance(raw_account, dict):
                    continue

                account_id = raw_account.get("account_id")
                instance = raw_account.get("instance")
                token = raw_account.get("token")

                if not (
                    isinstance(account_id, str)
                    and account_id
                    and isinstance(instance, str)
                    and instance
                    and isinstance(token, str)
                    and token
                ):
                    # 必須項目（account_id / instance / token）が非空文字列でない壊れたエントリは無視する
                    continue

                try:
                    normalized_instance = normalize_instance(instance)
                except MistError:
                    continue

                raw_deck = raw_account.get("reaction_deck")

                if isinstance(raw_deck, list):
                    # リアクションデッキから文字列要素のみを抽出する
                    reaction_deck = [
                        reaction_name for reaction_name in raw_deck if isinstance(reaction_name, str)
                    ]
                else:
                    reaction_deck = []

                raw_name = raw_account.get("name")
                raw_username = raw_account.get("username")

                accounts.append(
                    AccountConfig(
                        account_id=account_id,
                        instance=normalized_instance,
                        token=token,
                        name=raw_name if isinstance(raw_name, str) else None,
                        username=raw_username if isinstance(raw_username, str) else None,
                        reaction_deck=reaction_deck,
                    )
                )

        valid_account_ids = {account.account_id for account in accounts}
        default_account_id = raw_config.get("default_account_id")

        if not isinstance(default_account_id, str) or default_account_id not in valid_account_ids:
            # 既定アカウント ID が有効な登録済みアカウントに一致しない場合は未設定扱いとする
            default_account_id = None

        raw_version = raw_config.get("version")

        if isinstance(raw_version, int) and not isinstance(raw_version, bool):
            # 真偽値以外の整数バージョンが指定されている場合は現行スキーマバージョン以上を維持する
            normalized_version = max(raw_version, CORE_CONFIG_VERSION)
        else:
            normalized_version = CORE_CONFIG_VERSION

        storage_mode = StorageMode.parse(raw_config.get("storage_mode"))

        return CoreConfig(
            version=normalized_version,
            lang=lang,
            storage_mode=storage_mode,
            default_account_id=default_account_id,
            accounts=accounts,
        )

    def _write_json_atomic(
        self,
        path: Path,
        payload: dict[str, Any],
        *,
        restrict_permissions: bool,
    ) -> None:
        """一時ファイルへ書き出してから `os.replace` で安全に JSON を置換保存する。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(f"{path.suffix}.tmp")
        serialized_json = json.dumps(payload, ensure_ascii=False, indent=2)

        temp_path.write_text(serialized_json, encoding="utf-8")

        if restrict_permissions and os.name == "posix":
            # トークン等の機密情報を含むファイルは POSIX 環境で所有者のみ読み書き可能（0600）に制限する
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                logger.warning("Could not restrict permissions on %s", temp_path)

        os.replace(temp_path, path)
