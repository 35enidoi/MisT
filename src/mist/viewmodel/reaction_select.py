"""絵文字検索・リアクション送信・リアクションデッキ編集を担う UI 非依存の ReactionSelectViewModel。"""

from __future__ import annotations

from enum import StrEnum
from typing import Optional

from mist.model.app_model import AppModel, SessionChangedEvent, format_reaction_value
from mist.model.config import ConfigChangedEvent
from mist.model.domain import Emoji
from mist.model.errors import ErrorCode, MistError
from mist.model.store import EmojisUpdatedEvent, StoreEvent
from mist.viewmodel.base import BaseViewModel


class ReactionSelectMode(StrEnum):
    """絵文字またはリアクションを選択した際に実行する動作モードを表す列挙型。"""

    REACT_NOTE = "react_note"
    ADD_TO_DECK = "add_to_deck"
    INSERT_EMOJI = "insert_emoji"


class ReactionSelectViewModel(BaseViewModel):
    """インクリメンタルな絵文字検索と、モード別の選択アクション実行を提供する ViewModel。"""

    def __init__(self, model: AppModel) -> None:
        """`AppModel` を受け取り、検索状態および絵文字ストア・設定・セッションの購読を初期化する。"""
        super().__init__()
        self._model = model
        self._mode: ReactionSelectMode = ReactionSelectMode.REACT_NOTE
        self._target_note_id: Optional[str] = None
        self._query: str = ""
        self._results: list[Emoji] = []
        self._is_loading: bool = False

        self._track_subscription(
            model.emoji_store.events.subscribe(self._on_emoji_store_event)
        )
        self._track_subscription(
            model.config.events.subscribe(self._on_config_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )

        self._run_search()

    @property
    def mode(self) -> ReactionSelectMode:
        """現在設定されているリアクション選択モードを返す。"""
        return self._mode

    @property
    def target_note_id(self) -> Optional[str]:
        """リアクション付与対象となるノート ID を返す。未指定時は `None`。"""
        return self._target_note_id

    @property
    def query(self) -> str:
        """現在の絵文字検索クエリ文字列を返す。"""
        return self._query

    @property
    def results(self) -> list[Emoji]:
        """現在の検索クエリに一致した絵文字一覧のコピーを返す。"""
        return list(self._results)

    @property
    def total_emoji_count(self) -> int:
        """現在インスタンスのストアに保持されているカスタム絵文字総数を返す。"""
        return len(self._model.emoji_store.get_emojis(self._model.current_instance))

    @property
    def deck(self) -> list[str]:
        """現在アカウントのリアクションデッキ一覧をコピーして返す。未ログイン時は空リスト。"""
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    @property
    def is_loading(self) -> bool:
        """カスタム絵文字一覧の再取得中であれば `True` を返す。"""
        return self._is_loading

    def configure(
        self,
        mode: ReactionSelectMode,
        *,
        target_note_id: Optional[str] = None,
    ) -> None:
        """選択モードと対象ノート ID を設定し、検索クエリをリセットして再検索する。"""
        self._mode = mode
        self._target_note_id = target_note_id
        self._query = ""

        self._run_search()
        self._notify_state_changed("mode")

    def set_query(self, query: str) -> None:
        """検索クエリを更新し、変更があった場合のみ絵文字検索を再実行する。"""
        if self._query == query:
            return

        self._query = query
        self._run_search()
        self._notify_state_changed("results")

    async def refresh_emojis(self) -> bool:
        """現在インスタンスからカスタム絵文字一覧を再取得し、検索結果を更新する。"""
        self._is_loading = True
        self._notify_state_changed("loading")

        try:
            await self._model.fetch_emojis()

            self._run_search()
            self._notify_info(
                "reaction.emojis_loaded",
                count=self.total_emoji_count,
            )
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def choose(self, reaction: str) -> bool:
        """指定された絵文字またはリアクションを正規化し、現在のモードに応じた処理を実行する。"""
        try:
            formatted_reaction = format_reaction_value(reaction)
        except MistError as exc:
            self._notify_exception(exc)
            return False

        if self._mode is ReactionSelectMode.REACT_NOTE:
            # ノートへのリアクション送信モード: 対象ノートに対してリアクションを付与する
            if not self._target_note_id:
                self._notify_error(ErrorCode.NOT_FOUND)
                return False

            try:
                await self._model.react_to_note(self._target_note_id, formatted_reaction)

                self._notify_info("timeline.reaction_success", reaction=formatted_reaction)
                self._notify_action_completed(
                    "reaction_chosen",
                    mode=self._mode.value,
                    value=formatted_reaction,
                    target_note_id=self._target_note_id,
                )
                return True
            except MistError as exc:
                self._notify_exception(exc)
                return False

        if self._mode is ReactionSelectMode.ADD_TO_DECK:
            # リアクションデッキ追加モード: 現在アカウントのデッキへ選択したリアクションを登録する
            try:
                self._model.add_reaction_to_deck(formatted_reaction)

                self._notify_info("config.deck_added", reaction=formatted_reaction)
                self._notify_action_completed(
                    "reaction_chosen",
                    mode=self._mode.value,
                    value=formatted_reaction,
                    target_note_id=None,
                )
                return True
            except MistError as exc:
                self._notify_exception(exc)
                return False

        # 絵文字挿入モード (INSERT_EMOJI): 整形済み絵文字を ActionCompletedEvent で呼び出し元へ返す
        self._notify_action_completed(
            "reaction_chosen",
            mode=self._mode.value,
            value=formatted_reaction,
            target_note_id=None,
        )
        return True

    def _run_search(self) -> None:
        """現在のインスタンスとクエリを用いて絵文字ストアを検索し、結果一覧を更新する。"""
        self._results = self._model.emoji_store.search_emojis(
            self._model.current_instance,
            self._query,
            limit=80,
        )

    def _on_emoji_store_event(self, event: StoreEvent) -> None:
        """絵文字ストアの更新イベントを受け取り、現在インスタンス宛てであれば検索結果を更新する。"""
        if isinstance(event, EmojisUpdatedEvent) and event.instance == self._model.current_instance:
            # 現在表示中インスタンスの絵文字辞書が更新されたため、検索結果を再構築して通知する
            self._run_search()
            self._notify_state_changed("results")

    def _on_config_event(self, _event: ConfigChangedEvent) -> None:
        """設定変更時にリアクションデッキ表示の更新を View へ通知する。"""
        self._notify_state_changed("deck")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        """セッション変更時に切り替え先インスタンスの絵文字検索を再実行し、View へ通知する。"""
        self._run_search()
        self._notify_state_changed("session")
