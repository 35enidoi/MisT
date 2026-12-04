"""UI-independent ConfigViewModel for accounts, instance info, lang, and frontend config."""

from __future__ import annotations

from typing import Any

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.config import ConfigChangedEvent
from mist.model.domain import AccountConfig, InstanceMeta, MiAuthSession, StorageMode
from mist.model.errors import ErrorCode, MistError
from mist.viewmodel.base import BaseViewModel


class ConfigViewModel(BaseViewModel):
    """Coordinates account/instance management and opaque frontend config pass-through."""

    def __init__(self, model: AppModel) -> None:
        super().__init__()
        self._model = model
        self._pending_miauth: MiAuthSession | None = None
        self._is_busy: bool = False

        self._track_subscription(
            model.config.events.subscribe(self._on_config_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )

    @property
    def accounts(self) -> list[AccountConfig]:
        return self._model.config.accounts

    @property
    def current_account_id(self) -> str | None:
        return self._model.current_account_id

    @property
    def current_account(self) -> AccountConfig | None:
        return self._model.current_account

    @property
    def default_account_id(self) -> str | None:
        return self._model.config.default_account_id

    @property
    def current_instance(self) -> str:
        return self._model.current_instance

    @property
    def is_logged_in(self) -> bool:
        return self._model.is_logged_in

    @property
    def current_meta(self) -> InstanceMeta | None:
        return self._model.current_meta

    @property
    def current_icon_bytes(self) -> bytes | None:
        return self._model.current_icon_bytes

    @property
    def lang(self) -> str:
        return self._model.config.lang

    @property
    def storage_mode(self) -> StorageMode:
        return self._model.config.storage_mode

    @property
    def available_storage_modes(self) -> tuple[StorageMode, ...]:
        return (StorageMode.SQLITE_MEMORY, StorageMode.SQLITE_FILE)

    @property
    def pending_miauth(self) -> MiAuthSession | None:
        return self._pending_miauth

    @property
    def is_busy(self) -> bool:
        return self._is_busy

    @property
    def reaction_deck(self) -> list[str]:
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    async def connect_instance(self, instance: str) -> bool:
        self._is_busy = True
        self._notify_state_changed("busy")
        try:
            meta = await self._model.connect_instance(instance)
            self._pending_miauth = None
            self._notify_info("config.instance_connected", instance=meta.instance)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    async def refresh_instance_info(self, *, include_icon: bool = True) -> bool:
        self._is_busy = True
        self._notify_state_changed("busy")
        try:
            await self._model.fetch_instance_meta()
            if include_icon:
                try:
                    await self._model.fetch_instance_icon()
                except MistError:
                    # Icon fetch failure is non-fatal when metadata succeeds.
                    pass
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    async def add_account_by_token(self, instance: str, token: str) -> bool:
        self._is_busy = True
        self._notify_state_changed("busy")
        try:
            account = await self._model.register_account_with_token(instance, token)
            self._notify_info("config.account_added", label=account.label)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    def start_miauth(self, instance: str | None = None) -> MiAuthSession | None:
        try:
            session = self._model.start_miauth(instance)
        except MistError as exc:
            self._notify_exception(exc)
            return None
        self._pending_miauth = session
        self._notify_state_changed("miauth")
        return session

    def cancel_miauth(self) -> None:
        if self._pending_miauth is not None:
            self._pending_miauth = None
            self._notify_state_changed("miauth")

    async def complete_miauth(self) -> bool:
        if self._pending_miauth is None:
            self._notify_error(ErrorCode.MIAUTH_FAILED)
            return False

        self._is_busy = True
        self._notify_state_changed("busy")
        try:
            account = await self._model.complete_miauth(self._pending_miauth)
            self._pending_miauth = None
            self._notify_info("config.account_added", label=account.label)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    async def select_account(self, account_id: str) -> bool:
        self._is_busy = True
        self._notify_state_changed("busy")
        try:
            account = await self._model.select_account(account_id)
            self._notify_info("config.account_selected", label=account.label)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    def logout(self) -> None:
        self._model.logout()
        self._notify_info("config.logged_out")

    def remove_account(self, account_id: str) -> bool:
        try:
            self._model.remove_account(account_id)
            self._notify_info("config.account_removed")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def set_default_account(self, account_id: str | None) -> bool:
        try:
            self._model.config.set_default_account(account_id)
            self._notify_info("config.default_account_updated")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def set_lang(self, lang: str) -> bool:
        try:
            self._model.config.set_lang(lang)
            self._notify_info("config.lang_updated", lang=lang)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def set_storage_mode(self, mode: StorageMode | str) -> bool:
        try:
            updated = self._model.config.set_storage_mode(mode)
            self._notify_info("config.storage_mode_updated", mode=updated.value)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def get_frontend_config(
        self,
        frontend: str,
        default: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._model.config.load_frontend_config(frontend, default)

    def save_frontend_config(
        self,
        frontend: str,
        data: dict[str, Any],
        *,
        notify: bool = True,
    ) -> bool:
        try:
            self._model.config.save_frontend_config(frontend, data)
            if notify:
                self._notify_info("config.frontend_config_saved", frontend=frontend)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def add_reaction_to_deck(self, reaction: str) -> bool:
        try:
            self._model.add_reaction_to_deck(reaction)
            self._notify_info("config.deck_added", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def remove_reaction_from_deck(self, reaction: str) -> bool:
        try:
            self._model.remove_reaction_from_deck(reaction)
            self._notify_info("config.deck_removed", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def _on_config_event(self, event: ConfigChangedEvent) -> None:
        self._notify_state_changed(event.reason)

    def _on_session_event(self, event: SessionChangedEvent) -> None:
        self._notify_state_changed(event.reason)
