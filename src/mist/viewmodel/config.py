"""アカウント・インスタンス情報・言語・フロントエンド設定を管理する UI 非依存の ConfigViewModel。"""

from __future__ import annotations

import contextlib
from typing import Any, Optional

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.config import ConfigChangedEvent
from mist.model.domain import AccountConfig, InstanceMeta, MiAuthSession, StorageMode
from mist.model.errors import ErrorCode, MistError
from mist.viewmodel.base import BaseViewModel


class ConfigViewModel(BaseViewModel):
    """アカウントやインスタンスの管理と、フロントエンド固有設定の透過的な読み書きを調停する ViewModel。"""

    def __init__(self, model: AppModel) -> None:
        """`AppModel` を受け取り、設定変更およびセッション変更イベントの購読を初期化する。"""
        super().__init__()
        self._model = model
        self._pending_miauth: Optional[MiAuthSession] = None
        self._is_busy: bool = False

        self._track_subscription(
            model.config.events.subscribe(self._on_config_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )

    @property
    def accounts(self) -> list[AccountConfig]:
        """登録済みアカウント設定の一覧を返す。"""
        return self._model.config.accounts

    @property
    def current_account_id(self) -> Optional[str]:
        """現在アクティブなアカウント ID を返す。未ログイン時は `None`。"""
        return self._model.current_account_id

    @property
    def current_account(self) -> Optional[AccountConfig]:
        """現在アクティブなアカウント設定を返す。未ログイン時は `None`。"""
        return self._model.current_account

    @property
    def default_account_id(self) -> Optional[str]:
        """起動時のデフォルトアカウント ID を返す。未設定時は `None`。"""
        return self._model.config.default_account_id

    @property
    def current_instance(self) -> str:
        """現在接続対象となっているインスタンスのホスト名を返す。"""
        return self._model.current_instance

    @property
    def is_logged_in(self) -> bool:
        """アカウントにログイン中であれば `True` を返す。"""
        return self._model.is_logged_in

    @property
    def current_meta(self) -> Optional[InstanceMeta]:
        """現在インスタンスのメタ情報を返す。未取得時は `None`。"""
        return self._model.current_meta

    @property
    def current_icon_bytes(self) -> Optional[bytes]:
        """現在インスタンスのアイコン画像バイト列を返す。未取得時は `None`。"""
        return self._model.current_icon_bytes

    @property
    def lang(self) -> str:
        """現在設定されている表示言語コードを返す。"""
        return self._model.config.lang

    @property
    def storage_mode(self) -> StorageMode:
        """現在設定されているキャッシュのストレージモードを返す。"""
        return self._model.config.storage_mode

    @property
    def available_storage_modes(self) -> tuple[StorageMode, ...]:
        """設定画面で選択可能なストレージモード一覧を返す。"""
        return (StorageMode.SQLITE_MEMORY, StorageMode.SQLITE_FILE)

    @property
    def pending_miauth(self) -> Optional[MiAuthSession]:
        """認証完了待ちの MiAuth セッションを返す。存在しない場合は `None`。"""
        return self._pending_miauth

    @property
    def is_busy(self) -> bool:
        """非同期の設定・認証処理を実行中であれば `True` を返す。"""
        return self._is_busy

    @property
    def reaction_deck(self) -> list[str]:
        """現在アカウントのリアクションデッキ一覧をコピーして返す。未ログイン時は空リスト。"""
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    async def connect_instance(self, instance: str) -> bool:
        """指定インスタンスへ接続してメタ情報を取得し、成功すれば `True` を返す。"""
        self._is_busy = True
        self._notify_state_changed("busy")

        try:
            instance_meta = await self._model.connect_instance(instance)

            self._pending_miauth = None
            self._notify_info("config.instance_connected", instance=instance_meta.instance)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    async def refresh_instance_info(self, *, include_icon: bool = True) -> bool:
        """現在インスタンスのメタ情報と、必要に応じてアイコン画像を再取得する。"""
        self._is_busy = True
        self._notify_state_changed("busy")

        try:
            await self._model.fetch_instance_meta()

            if include_icon:
                # メタ情報の取得に成功していればアイコン取得失敗は致命的でないため無視する
                with contextlib.suppress(MistError):
                    await self._model.fetch_instance_icon()

            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_busy = False
            self._notify_state_changed("busy")

    async def add_account_by_token(self, instance: str, token: str) -> bool:
        """API トークンを用いてアカウントを登録し、成功すれば `True` を返す。"""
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

    def start_miauth(self, instance: Optional[str] = None) -> Optional[MiAuthSession]:
        """指定インスタンス向けの MiAuth 認証セッションを開始して保持し、生成したセッションを返す。"""
        try:
            miauth_session = self._model.start_miauth(instance)
        except MistError as exc:
            self._notify_exception(exc)
            return None

        self._pending_miauth = miauth_session
        self._notify_state_changed("miauth")
        return miauth_session

    def cancel_miauth(self) -> None:
        """進行中の MiAuth 認証セッションを破棄し、状態変更を通知する。"""
        if self._pending_miauth is not None:
            # 保留中の認証セッションがある場合のみクリアして View へ通知する
            self._pending_miauth = None
            self._notify_state_changed("miauth")

    async def complete_miauth(self) -> bool:
        """進行中の MiAuth 認証を完了してアカウントを登録し、成功すれば `True` を返す。"""
        if self._pending_miauth is None:
            # 開始済みの MiAuth セッションが存在しないため失敗を通知する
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
        """指定したアカウントへアクティブセッションを切り替え、成功すれば `True` を返す。"""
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
        """現在のアカウントからログアウトして未ログイン状態へ戻す。"""
        self._model.logout()
        self._notify_info("config.logged_out")

    def remove_account(self, account_id: str) -> bool:
        """指定したアカウントを設定から削除し、成功すれば `True` を返す。"""
        try:
            self._model.remove_account(account_id)
            self._notify_info("config.account_removed")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def set_default_account(self, account_id: Optional[str]) -> bool:
        """起動時のデフォルトアカウントを設定または解除し、成功すれば `True` を返す。"""
        try:
            self._model.config.set_default_account(account_id)
            self._notify_info("config.default_account_updated")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def set_lang(self, lang: str) -> bool:
        """表示言語設定を更新し、成功すれば `True` を返す。"""
        try:
            self._model.config.set_lang(lang)
            self._notify_info("config.lang_updated", lang=lang)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def set_storage_mode(self, mode: StorageMode | str) -> bool:
        """キャッシュのストレージモードを更新し、成功すれば `True` を返す。"""
        try:
            updated_mode = self._model.config.set_storage_mode(mode)

            self._notify_info("config.storage_mode_updated", mode=updated_mode.value)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def get_frontend_config(
        self,
        frontend: str,
        default: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """指定フロントエンド向けの不透明な設定辞書を読み込んで返す。"""
        return self._model.config.load_frontend_config(frontend, default)

    def save_frontend_config(
        self,
        frontend: str,
        data: dict[str, Any],
        *,
        notify: bool = True,
    ) -> bool:
        """指定フロントエンド向けの設定辞書を保存し、必要に応じて保存完了を通知する。"""
        try:
            self._model.config.save_frontend_config(frontend, data)

            if notify:
                self._notify_info("config.frontend_config_saved", frontend=frontend)

            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def add_reaction_to_deck(self, reaction: str) -> bool:
        """現在アカウントのリアクションデッキにリアクションを追加し、成功すれば `True` を返す。"""
        try:
            self._model.add_reaction_to_deck(reaction)
            self._notify_info("config.deck_added", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def remove_reaction_from_deck(self, reaction: str) -> bool:
        """現在アカウントのリアクションデッキからリアクションを削除し、成功すれば `True` を返す。"""
        try:
            self._model.remove_reaction_from_deck(reaction)
            self._notify_info("config.deck_removed", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def _on_config_event(self, event: ConfigChangedEvent) -> None:
        """設定変更イベントを受け取り、変更理由をスコープとして View へ通知する。"""
        self._notify_state_changed(event.reason)

    def _on_session_event(self, event: SessionChangedEvent) -> None:
        """セッション変更イベントを受け取り、変更理由をスコープとして View へ通知する。"""
        self._notify_state_changed(event.reason)
