"""UI-independent ReactionSelectViewModel for emoji search, reactions, and deck editing."""

from __future__ import annotations

from enum import StrEnum

from mist.model.app_model import AppModel, SessionChangedEvent, format_reaction_value
from mist.model.config import ConfigChangedEvent
from mist.model.domain import Emoji
from mist.model.errors import ErrorCode, MistError
from mist.model.store import EmojisUpdatedEvent, StoreEvent
from mist.viewmodel.base import BaseViewModel


class ReactionSelectMode(StrEnum):
    """Determines what happens when an emoji/reaction is chosen."""

    REACT_NOTE = "react_note"
    ADD_TO_DECK = "add_to_deck"
    INSERT_EMOJI = "insert_emoji"


class ReactionSelectViewModel(BaseViewModel):
    """Provides incremental emoji search and executes mode-specific selection actions."""

    def __init__(self, model: AppModel) -> None:
        super().__init__()
        self._model = model
        self._mode: ReactionSelectMode = ReactionSelectMode.REACT_NOTE
        self._target_note_id: str | None = None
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
        return self._mode

    @property
    def target_note_id(self) -> str | None:
        return self._target_note_id

    @property
    def query(self) -> str:
        return self._query

    @property
    def results(self) -> list[Emoji]:
        return list(self._results)

    @property
    def total_emoji_count(self) -> int:
        return len(self._model.emoji_store.get_emojis(self._model.current_instance))

    @property
    def deck(self) -> list[str]:
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    @property
    def is_loading(self) -> bool:
        return self._is_loading

    def configure(
        self,
        mode: ReactionSelectMode,
        *,
        target_note_id: str | None = None,
    ) -> None:
        self._mode = mode
        self._target_note_id = target_note_id
        self._query = ""
        self._run_search()
        self._notify_state_changed("mode")

    def set_query(self, query: str) -> None:
        if self._query == query:
            return
        self._query = query
        self._run_search()
        self._notify_state_changed("results")

    async def refresh_emojis(self) -> bool:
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
        try:
            formatted = format_reaction_value(reaction)
        except MistError as exc:
            self._notify_exception(exc)
            return False

        if self._mode is ReactionSelectMode.REACT_NOTE:
            if not self._target_note_id:
                self._notify_error(ErrorCode.NOT_FOUND)
                return False
            try:
                await self._model.react_to_note(self._target_note_id, formatted)
                self._notify_info("timeline.reaction_success", reaction=formatted)
                self._notify_action_completed(
                    "reaction_chosen",
                    mode=self._mode.value,
                    value=formatted,
                    target_note_id=self._target_note_id,
                )
                return True
            except MistError as exc:
                self._notify_exception(exc)
                return False

        if self._mode is ReactionSelectMode.ADD_TO_DECK:
            try:
                self._model.add_reaction_to_deck(formatted)
                self._notify_info("config.deck_added", reaction=formatted)
                self._notify_action_completed(
                    "reaction_chosen",
                    mode=self._mode.value,
                    value=formatted,
                    target_note_id=None,
                )
                return True
            except MistError as exc:
                self._notify_exception(exc)
                return False

        # INSERT_EMOJI: return formatted emoji to the caller via ActionCompletedEvent
        self._notify_action_completed(
            "reaction_chosen",
            mode=self._mode.value,
            value=formatted,
            target_note_id=None,
        )
        return True

    def _run_search(self) -> None:
        self._results = self._model.emoji_store.search_emojis(
            self._model.current_instance,
            self._query,
            limit=80,
        )

    def _on_emoji_store_event(self, event: StoreEvent) -> None:
        if isinstance(event, EmojisUpdatedEvent) and event.instance == self._model.current_instance:
            self._run_search()
            self._notify_state_changed("results")

    def _on_config_event(self, _event: ConfigChangedEvent) -> None:
        self._notify_state_changed("deck")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        self._run_search()
        self._notify_state_changed("session")
