"""UI-independent CreateNoteViewModel (compose, CW, visibility, reply/quote, kaomoji)."""

from __future__ import annotations

import random

from mist.model.app_model import AppModel, SessionChangedEvent, format_reaction_value
from mist.model.domain import Visibility
from mist.model.errors import ErrorCode, MistError
from mist.viewmodel.base import BaseViewModel
from mist.viewmodel.timeline import NoteViewItem

# Classic MisT random kaomoji set (ported from old_misskey_tui.py hug_punch)
HUG_PUNCH_KAOMOJIS: tuple[str, ...] = (
    "(Δ・x・Δ)",
    "v('ω')v",
    "(=^・・^=)",
    "✌️(´･_･`)✌️",
    "( ‘ω’ و(و “",
    "ԅ( ˘ω˘ ԅ)ﾓﾐﾓﾐ",
    "🐡( '-' 🐡 )ﾌｸﾞﾊﾟﾝﾁ!!!!",
    "(｡>﹏<｡)",
)


class CreateNoteViewModel(BaseViewModel):
    """Holds draft note state and executes note creation against AppModel."""

    def __init__(self, model: AppModel) -> None:
        super().__init__()
        self._model = model
        self._text: str = ""
        self._cw: str | None = None
        self._visibility: Visibility = Visibility.PUBLIC
        self._reply_id: str | None = None
        self._renote_id: str | None = None
        self._is_submitting: bool = False

        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )

    @property
    def text(self) -> str:
        return self._text

    @property
    def cw(self) -> str | None:
        return self._cw

    @property
    def visibility(self) -> Visibility:
        return self._visibility

    @property
    def available_visibilities(self) -> tuple[Visibility, ...]:
        return (
            Visibility.PUBLIC,
            Visibility.HOME,
            Visibility.FOLLOWERS,
            Visibility.SPECIFIED,
        )

    @property
    def reply_id(self) -> str | None:
        return self._reply_id

    @property
    def renote_id(self) -> str | None:
        return self._renote_id

    @property
    def reply_preview(self) -> NoteViewItem | None:
        if not self._reply_id:
            return None
        note = self._model.note_store.get_note(self._model.current_instance, self._reply_id)
        return NoteViewItem.from_note(note) if note is not None else None

    @property
    def renote_preview(self) -> NoteViewItem | None:
        if not self._renote_id:
            return None
        note = self._model.note_store.get_note(self._model.current_instance, self._renote_id)
        return NoteViewItem.from_note(note) if note is not None else None

    @property
    def is_submitting(self) -> bool:
        return self._is_submitting

    @property
    def is_logged_in(self) -> bool:
        return self._model.is_logged_in

    @property
    def reaction_deck(self) -> list[str]:
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    def set_text(self, text: str) -> None:
        if self._text != text:
            self._text = text
            self._notify_state_changed("draft")

    def set_cw(self, cw: str | None) -> None:
        normalized = cw.strip() if isinstance(cw, str) and cw.strip() else None
        if self._cw != normalized:
            self._cw = normalized
            self._notify_state_changed("draft")

    def set_visibility(self, visibility: Visibility) -> None:
        if self._visibility != visibility:
            self._visibility = visibility
            self._notify_state_changed("draft")

    def set_reply_target(self, note_id: str | None) -> None:
        cleaned = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None
        self._reply_id = cleaned
        self._notify_state_changed("target")

    def set_renote_target(self, note_id: str | None) -> None:
        cleaned = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None
        self._renote_id = cleaned
        self._notify_state_changed("target")

    def insert_random_kaomoji(self, *, rng: random.Random | None = None) -> str:
        picker = rng if rng is not None else random
        chosen = picker.choice(HUG_PUNCH_KAOMOJIS)
        self._text = f"{self._text}{chosen}"
        self._notify_state_changed("draft")
        return chosen

    def insert_emoji(self, emoji: str) -> str | None:
        try:
            formatted = format_reaction_value(emoji)
        except MistError as exc:
            self._notify_exception(exc)
            return None
        self._text = f"{self._text}{formatted}"
        self._notify_state_changed("draft")
        return formatted

    def reset(self) -> None:
        self._text = ""
        self._cw = None
        self._visibility = Visibility.PUBLIC
        self._reply_id = None
        self._renote_id = None
        self._notify_state_changed("reset")

    async def submit(self) -> bool:
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False
        if not self._text.strip() and not self._renote_id:
            self._notify_error(ErrorCode.VALIDATION_ERROR)
            return False

        self._is_submitting = True
        self._notify_state_changed("submitting")
        try:
            created = await self._model.create_note(
                text=self._text if self._text.strip() else None,
                cw=self._cw,
                visibility=self._visibility,
                reply_id=self._reply_id,
                renote_id=self._renote_id,
            )
            self.reset()
            self._notify_info("create_note.submitted")
            self._notify_action_completed("note_submitted", note_id=created.id)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_submitting = False
            self._notify_state_changed("submitting")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        self._notify_state_changed("session")
