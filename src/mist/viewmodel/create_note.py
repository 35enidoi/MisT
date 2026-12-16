"""UI-independent CreateNoteViewModel (compose, drafts, direct recipients, kaomoji)."""

from __future__ import annotations

import logging
import random

from mist.model.app_model import AppModel, SessionChangedEvent, format_reaction_value
from mist.model.domain import NoteDraft, User, Visibility
from mist.model.errors import ErrorCode, MistError
from mist.viewmodel.base import BaseViewModel
from mist.viewmodel.timeline import NoteViewItem

logger = logging.getLogger(__name__)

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
    """Holds draft note state, server drafts, and direct-post user selection."""

    def __init__(self, model: AppModel) -> None:
        super().__init__()
        self._model = model
        self._active_draft_id: str | None = None
        self._text: str = ""
        self._cw: str | None = None
        self._visibility: Visibility = Visibility.PUBLIC
        self._reply_id: str | None = None
        self._renote_id: str | None = None
        self._visible_users: list[User] = []
        self._user_search_results: list[User] = []
        self._drafts: list[NoteDraft] = []
        self._is_submitting: bool = False
        self._is_loading_drafts: bool = False
        self._is_searching_users: bool = False

        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )

    @property
    def active_draft_id(self) -> str | None:
        return self._active_draft_id

    @property
    def current_instance(self) -> str:
        return self._model.current_instance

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
    def visible_users(self) -> list[User]:
        return list(self._visible_users)

    @property
    def visible_user_ids(self) -> list[str]:
        return [u.id for u in self._visible_users]

    @property
    def user_search_results(self) -> list[User]:
        return list(self._user_search_results)

    @property
    def drafts(self) -> list[NoteDraft]:
        return list(self._drafts)

    @property
    def is_submitting(self) -> bool:
        return self._is_submitting

    @property
    def is_loading_drafts(self) -> bool:
        return self._is_loading_drafts

    @property
    def is_searching_users(self) -> bool:
        return self._is_searching_users

    @property
    def is_logged_in(self) -> bool:
        return self._model.is_logged_in

    @property
    def reaction_deck(self) -> list[str]:
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    @property
    def has_unsaved_content(self) -> bool:
        """True when leaving the compose screen should prompt to save or discard."""
        return bool(
            self._text.strip()
            or self._cw
            or self._reply_id
            or self._renote_id
            or self._visible_users
            or self._active_draft_id
        )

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
            self._notify_state_changed("visibility")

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

    def add_visible_user(self, user: User) -> None:
        if any(u.id == user.id for u in self._visible_users):
            return
        self._visible_users.append(user)
        self._notify_state_changed("visible_users")

    def remove_visible_user(self, user_id: str) -> None:
        before = len(self._visible_users)
        self._visible_users = [u for u in self._visible_users if u.id != user_id]
        if len(self._visible_users) != before:
            self._notify_state_changed("visible_users")

    async def search_users(self, query: str) -> bool:
        cleaned = query.strip()
        if not cleaned:
            self._user_search_results = []
            self._notify_state_changed("user_search")
            return True

        self._is_searching_users = True
        self._notify_state_changed("user_search")
        try:
            self._user_search_results = await self._model.search_users(cleaned)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_searching_users = False
            self._notify_state_changed("user_search")

    async def refresh_drafts(self, *, limit: int = 30) -> bool:
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        self._is_loading_drafts = True
        self._notify_state_changed("drafts")
        try:
            self._drafts = await self._model.list_drafts(limit=limit)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading_drafts = False
            self._notify_state_changed("drafts")

    async def load_draft(self, draft_id: str) -> bool:
        target = next((d for d in self._drafts if d.id == draft_id), None)
        if target is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False

        self._active_draft_id = target.id
        self._text = target.text or ""
        self._cw = target.cw
        self._visibility = target.visibility
        self._reply_id = target.reply_id
        self._renote_id = target.renote_id
        self._visible_users = (
            await self._model.resolve_users(target.visible_user_ids)
            if target.visible_user_ids
            else []
        )
        self._user_search_results = []
        self._notify_state_changed("draft_loaded")
        self._notify_info("create_note.draft_loaded")
        return True

    async def save_as_draft(self) -> bool:
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        self._is_submitting = True
        self._notify_state_changed("submitting")
        try:
            visible_ids = (
                self.visible_user_ids if self._visibility is Visibility.SPECIFIED else []
            )
            saved = await self._model.save_draft(
                draft_id=self._active_draft_id,
                text=self._text if self._text != "" else None,
                cw=self._cw,
                visibility=self._visibility,
                visible_user_ids=visible_ids,
                reply_id=self._reply_id,
                renote_id=self._renote_id,
            )
            self._drafts = [saved, *[d for d in self._drafts if d.id != saved.id]]
            self.reset()
            self._notify_info("create_note.draft_saved")
            self._notify_action_completed("draft_saved", draft_id=saved.id)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_submitting = False
            self._notify_state_changed("submitting")

    async def delete_draft(self, draft_id: str) -> bool:
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        try:
            await self._model.delete_draft(draft_id)
        except MistError as exc:
            self._notify_exception(exc)
            return False

        self._drafts = [d for d in self._drafts if d.id != draft_id]
        if self._active_draft_id == draft_id:
            self._active_draft_id = None
        self._notify_state_changed("drafts")
        self._notify_info("create_note.draft_deleted")
        return True

    async def discard_current(self) -> bool:
        """Discard the active compose state; also deletes the backing draft if editing one."""
        draft_id = self._active_draft_id
        if draft_id is not None and self._model.is_logged_in:
            try:
                await self._model.delete_draft(draft_id)
                self._drafts = [d for d in self._drafts if d.id != draft_id]
            except MistError as exc:
                self._notify_exception(exc)
                return False
        self.reset()
        self._notify_action_completed("draft_discarded")
        return True

    def reset(self) -> None:
        self._active_draft_id = None
        self._text = ""
        self._cw = None
        self._visibility = Visibility.PUBLIC
        self._reply_id = None
        self._renote_id = None
        self._visible_users = []
        self._user_search_results = []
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
        backing_draft_id = self._active_draft_id
        try:
            visible_ids = (
                self.visible_user_ids
                if self._visibility is Visibility.SPECIFIED and self._visible_users
                else None
            )
            created = await self._model.create_note(
                text=self._text if self._text.strip() else None,
                cw=self._cw,
                visibility=self._visibility,
                visible_user_ids=visible_ids,
                reply_id=self._reply_id,
                renote_id=self._renote_id,
            )
            if backing_draft_id is not None:
                try:
                    await self._model.delete_draft(backing_draft_id)
                    self._drafts = [d for d in self._drafts if d.id != backing_draft_id]
                except MistError as exc:
                    logger.warning("Failed to remove published draft %s: %s", backing_draft_id, exc)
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
        self._drafts = []
        self._user_search_results = []
        self._notify_state_changed("session")
