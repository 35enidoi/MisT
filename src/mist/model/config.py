"""Core configuration repository and frontend-config pass-through storage."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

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
    """Emitted whenever core or frontend configuration changes."""

    reason: Literal[
        "accounts_changed",
        "default_account_changed",
        "lang_changed",
        "storage_mode_changed",
        "frontend_config_changed",
    ]
    frontend: str | None = None


def get_config_dir() -> Path:
    """Resolve the OS-standard configuration directory (overridable via MIST_CONFIG_DIR)."""
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override)
    return Path(user_config_dir(APP_NAME))


def get_data_dir() -> Path:
    """Resolve the OS-standard data directory (overridable via MIST_DATA_DIR)."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override)
    return Path(user_data_dir(APP_NAME))


def get_db_path() -> Path:
    """Resolve the SQLite database file path (overridable via MIST_DB_PATH)."""
    override = os.environ.get(DB_PATH_ENV)
    if override:
        return Path(override)
    return get_data_dir() / DEFAULT_DB_FILENAME


class ConfigRepository:
    """Manages core application settings and opaque frontend-specific JSON configs."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self._config_dir = config_dir if config_dir is not None else get_config_dir()
        self._core_path = self._config_dir / CORE_CONFIG_FILENAME
        self.events = EventDispatcher[ConfigChangedEvent]()
        self._config = self._load_core()

    @property
    def config_dir(self) -> Path:
        return self._config_dir

    @property
    def core_path(self) -> Path:
        return self._core_path

    @property
    def lang(self) -> str:
        return self._config.lang

    @property
    def storage_mode(self) -> StorageMode:
        return self._config.storage_mode

    @property
    def default_account_id(self) -> str | None:
        return self._config.default_account_id

    @property
    def accounts(self) -> list[AccountConfig]:
        return [copy.deepcopy(acc) for acc in self._config.accounts]

    def get_account(self, account_id: str) -> AccountConfig | None:
        for acc in self._config.accounts:
            if acc.account_id == account_id:
                return copy.deepcopy(acc)
        return None

    def get_default_account(self) -> AccountConfig | None:
        if self._config.default_account_id is None:
            return None
        return self.get_account(self._config.default_account_id)

    def add_account(
        self,
        *,
        instance: str,
        token: str,
        name: str | None = None,
        username: str | None = None,
        reaction_deck: list[str] | None = None,
    ) -> AccountConfig:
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
        name: str | None = _UNSET,
        username: str | None = _UNSET,
        reaction_deck: list[str] | None = _UNSET,
    ) -> AccountConfig:
        target = self._find_account_mut(account_id)
        if name is not _UNSET:
            target.name = name
        if username is not _UNSET:
            target.username = username
        if reaction_deck is not _UNSET:
            target.reaction_deck = list(reaction_deck) if reaction_deck is not None else []
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="accounts_changed"))
        return copy.deepcopy(target)

    def remove_account(self, account_id: str) -> None:
        target = self._find_account_mut(account_id)
        self._config.accounts.remove(target)
        default_cleared = False
        if self._config.default_account_id == account_id:
            self._config.default_account_id = None
            default_cleared = True
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="accounts_changed"))
        if default_cleared:
            self.events.emit(ConfigChangedEvent(reason="default_account_changed"))

    def set_default_account(self, account_id: str | None) -> None:
        if account_id is not None:
            self._find_account_mut(account_id)
        self._config.default_account_id = account_id
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="default_account_changed"))

    def set_lang(self, lang: str) -> None:
        cleaned = lang.strip()
        if not cleaned:
            raise MistError(ErrorCode.VALIDATION_ERROR, "Language code must not be empty")
        self._config.lang = cleaned
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="lang_changed"))

    def set_storage_mode(self, mode: StorageMode | str) -> StorageMode:
        if isinstance(mode, StorageMode):
            parsed = mode
        elif isinstance(mode, str):
            try:
                parsed = StorageMode(mode.strip())
            except ValueError as exc:
                raise MistError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unsupported storage mode: {mode!r}",
                ) from exc
        else:
            raise MistError(ErrorCode.VALIDATION_ERROR, f"Unsupported storage mode: {mode!r}")

        self._config.storage_mode = parsed
        self.save_core()
        self.events.emit(ConfigChangedEvent(reason="storage_mode_changed"))
        return parsed

    def save_core(self) -> None:
        self._write_json_atomic(
            self._core_path,
            asdict(self._config),
            restrict_permissions=True,
        )

    def load_frontend_config(
        self,
        frontend: str,
        default: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Load an opaque frontend JSON config, merging over optional defaults."""
        path = self._frontend_path(frontend)
        merged: dict[str, Any] = copy.deepcopy(default) if default else {}
        if not path.exists():
            return merged
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Failed to read frontend config %s; using defaults", path)
            return merged
        if isinstance(raw, dict):
            merged.update(raw)
        return merged

    def save_frontend_config(self, frontend: str, data: dict[str, Any]) -> None:
        """Persist an opaque frontend JSON config without interpreting its schema."""
        path = self._frontend_path(frontend)
        self._write_json_atomic(path, data, restrict_permissions=False)
        self.events.emit(
            ConfigChangedEvent(reason="frontend_config_changed", frontend=frontend)
        )

    def _frontend_path(self, frontend: str) -> Path:
        if not _FRONTEND_NAME_RE.match(frontend) or frontend == "config":
            raise MistError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid frontend config name: {frontend!r}",
            )
        return self._config_dir / f"{frontend}.json"

    def _find_account_mut(self, account_id: str) -> AccountConfig:
        for acc in self._config.accounts:
            if acc.account_id == account_id:
                return acc
        raise MistError(ErrorCode.NOT_FOUND, f"Account not found: {account_id}")

    def _load_core(self) -> CoreConfig:
        if not self._core_path.exists():
            return CoreConfig()
        try:
            raw = json.loads(self._core_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Corrupted core config %s; initializing fresh defaults", self._core_path)
            return CoreConfig()
        if not isinstance(raw, dict):
            return CoreConfig()

        lang = raw.get("lang")
        if not isinstance(lang, str) or not lang.strip():
            lang = DEFAULT_LANG

        accounts: list[AccountConfig] = []
        raw_accounts = raw.get("accounts")
        if isinstance(raw_accounts, list):
            for entry in raw_accounts:
                if not isinstance(entry, dict):
                    continue
                account_id = entry.get("account_id")
                instance = entry.get("instance")
                token = entry.get("token")
                if not (
                    isinstance(account_id, str)
                    and account_id
                    and isinstance(instance, str)
                    and instance
                    and isinstance(token, str)
                    and token
                ):
                    continue
                try:
                    normalized_instance = normalize_instance(instance)
                except MistError:
                    continue
                raw_deck = entry.get("reaction_deck")
                deck = (
                    [item for item in raw_deck if isinstance(item, str)]
                    if isinstance(raw_deck, list)
                    else []
                )
                accounts.append(
                    AccountConfig(
                        account_id=account_id,
                        instance=normalized_instance,
                        token=token,
                        name=entry.get("name") if isinstance(entry.get("name"), str) else None,
                        username=(
                            entry.get("username")
                            if isinstance(entry.get("username"), str)
                            else None
                        ),
                        reaction_deck=deck,
                    )
                )

        valid_ids = {a.account_id for a in accounts}
        default_id = raw.get("default_account_id")
        if not isinstance(default_id, str) or default_id not in valid_ids:
            default_id = None

        version = raw.get("version")
        normalized_version = (
            max(version, CORE_CONFIG_VERSION)
            if isinstance(version, int) and not isinstance(version, bool)
            else CORE_CONFIG_VERSION
        )

        storage_mode = StorageMode.parse(raw.get("storage_mode"))

        return CoreConfig(
            version=normalized_version,
            lang=lang,
            storage_mode=storage_mode,
            default_account_id=default_id,
            accounts=accounts,
        )

    def _write_json_atomic(
        self,
        path: Path,
        payload: dict[str, Any],
        *,
        restrict_permissions: bool,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp_path.write_text(serialized, encoding="utf-8")
        if restrict_permissions and os.name == "posix":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                logger.warning("Could not restrict permissions on %s", tmp_path)
        os.replace(tmp_path, path)
