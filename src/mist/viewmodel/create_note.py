"""ノート作成・下書き管理・ダイレクト宛先選択・顔文字挿入を担う UI 非依存の CreateNoteViewModel。"""

from __future__ import annotations

import logging
import random
from typing import Optional

from mist.model.app_model import AppModel, SessionChangedEvent, format_reaction_value
from mist.model.domain import NoteDraft, User, Visibility
from mist.model.errors import ErrorCode, MistError
from mist.viewmodel.base import BaseViewModel
from mist.viewmodel.timeline import NoteViewItem

logger = logging.getLogger(__name__)

# 旧 MisT (old_misskey_tui.py の hug_punch) から移植したランダム顔文字セット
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
    """作成中ノートの編集状態、サーバー下書き一覧、ダイレクト投稿の宛先ユーザー選択を管理する ViewModel。"""

    def __init__(self, model: AppModel) -> None:
        """`AppModel` を受け取り、ノート作成状態とセッション変更イベント購読を初期化する。"""
        super().__init__()
        self._model = model
        self._active_draft_id: Optional[str] = None
        self._text: str = ""
        self._cw: Optional[str] = None
        self._visibility: Visibility = Visibility.PUBLIC
        self._reply_id: Optional[str] = None
        self._renote_id: Optional[str] = None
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
    def active_draft_id(self) -> Optional[str]:
        """現在編集中のサーバー下書き ID を返す。新規作成時は `None`。"""
        return self._active_draft_id

    @property
    def current_instance(self) -> str:
        """現在接続対象となっているインスタンスのホスト名を返す。"""
        return self._model.current_instance

    @property
    def text(self) -> str:
        """入力中のノート本文を返す。"""
        return self._text

    @property
    def cw(self) -> Optional[str]:
        """入力中の CW（注釈）文字列を返す。未設定時は `None`。"""
        return self._cw

    @property
    def visibility(self) -> Visibility:
        """現在選択されている公開範囲を返す。"""
        return self._visibility

    @property
    def available_visibilities(self) -> tuple[Visibility, ...]:
        """投稿フォームで選択可能な公開範囲の一覧を返す。"""
        return (
            Visibility.PUBLIC,
            Visibility.HOME,
            Visibility.FOLLOWERS,
            Visibility.SPECIFIED,
        )

    @property
    def reply_id(self) -> Optional[str]:
        """返信先ノート ID を返す。返信でない場合は `None`。"""
        return self._reply_id

    @property
    def renote_id(self) -> Optional[str]:
        """引用・リノート対象ノート ID を返す。未指定時は `None`。"""
        return self._renote_id

    @property
    def reply_preview(self) -> Optional[NoteViewItem]:
        """返信先ノートがキャッシュに存在すれば表示用プレビューを返す。"""
        if not self._reply_id:
            return None

        reply_note = self._model.note_store.get_note(self._model.current_instance, self._reply_id)

        return NoteViewItem.from_note(reply_note) if reply_note is not None else None

    @property
    def renote_preview(self) -> Optional[NoteViewItem]:
        """リノート対象ノートがキャッシュに存在すれば表示用プレビューを返す。"""
        if not self._renote_id:
            return None

        renote_note = self._model.note_store.get_note(self._model.current_instance, self._renote_id)

        return NoteViewItem.from_note(renote_note) if renote_note is not None else None

    @property
    def visible_users(self) -> list[User]:
        """ダイレクト投稿の公開先ユーザー一覧のコピーを返す。"""
        return list(self._visible_users)

    @property
    def visible_user_ids(self) -> list[str]:
        """ダイレクト投稿の公開先ユーザー ID 一覧を返す。"""
        return [user.id for user in self._visible_users]

    @property
    def user_search_results(self) -> list[User]:
        """直近のダイレクト宛先ユーザー検索結果のコピーを返す。"""
        return list(self._user_search_results)

    @property
    def drafts(self) -> list[NoteDraft]:
        """取得済みのサーバー下書き一覧のコピーを返す。"""
        return list(self._drafts)

    @property
    def is_submitting(self) -> bool:
        """ノート投稿または下書き保存を実行中であれば `True` を返す。"""
        return self._is_submitting

    @property
    def is_loading_drafts(self) -> bool:
        """サーバー下書き一覧の読み込み中であれば `True` を返す。"""
        return self._is_loading_drafts

    @property
    def is_searching_users(self) -> bool:
        """ダイレクト宛先ユーザーの検索中であれば `True` を返す。"""
        return self._is_searching_users

    @property
    def is_logged_in(self) -> bool:
        """アカウントにログイン中であれば `True` を返す。"""
        return self._model.is_logged_in

    @property
    def reaction_deck(self) -> list[str]:
        """現在アカウントのリアクションデッキ一覧をコピーして返す。未ログイン時は空リスト。"""
        account = self._model.current_account
        return list(account.reaction_deck) if account is not None else []

    @property
    def has_unsaved_content(self) -> bool:
        """作成画面を離れる際に保存または破棄の確認が必要であれば `True` を返す。"""
        return bool(
            self._text.strip()
            or self._cw
            or self._reply_id
            or self._renote_id
            or self._visible_users
            or self._active_draft_id
        )

    def set_text(self, text: str) -> None:
        """ノート本文を更新し、内容が変化した場合のみ View へ通知する。"""
        if self._text != text:
            self._text = text
            self._notify_state_changed("draft")

    def set_cw(self, cw: Optional[str]) -> None:
        """CW 文字列を前後空白除去のうえで正規化して更新する。空白のみの場合は `None` になる。"""
        normalized_cw = cw.strip() if isinstance(cw, str) and cw.strip() else None

        if self._cw != normalized_cw:
            self._cw = normalized_cw
            self._notify_state_changed("draft")

    def set_visibility(self, visibility: Visibility) -> None:
        """ノートの公開範囲を更新し、変化した場合のみ View へ通知する。"""
        if self._visibility != visibility:
            self._visibility = visibility
            self._notify_state_changed("visibility")

    def set_reply_target(self, note_id: Optional[str]) -> None:
        """返信先ノート ID を設定または解除し、View へ通知する。"""
        cleaned_note_id = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None

        self._reply_id = cleaned_note_id
        self._notify_state_changed("target")

    def set_renote_target(self, note_id: Optional[str]) -> None:
        """リノート・引用対象ノート ID を設定または解除し、View へ通知する。"""
        cleaned_note_id = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None

        self._renote_id = cleaned_note_id
        self._notify_state_changed("target")

    def insert_random_kaomoji(self, *, rng: Optional[random.Random] = None) -> str:
        """定義済み顔文字セットからランダムに 1 つ選んで本文末尾へ追記し、選ばれた顔文字を返す。"""
        picker = rng if rng is not None else random
        chosen_kaomoji = picker.choice(HUG_PUNCH_KAOMOJIS)

        self._text = f"{self._text}{chosen_kaomoji}"
        self._notify_state_changed("draft")
        return chosen_kaomoji

    def insert_emoji(self, emoji: str) -> Optional[str]:
        """絵文字文字列を正規化して本文末尾へ追記し、整形済み文字列を返す。"""
        try:
            formatted_emoji = format_reaction_value(emoji)
        except MistError as exc:
            self._notify_exception(exc)
            return None

        self._text = f"{self._text}{formatted_emoji}"
        self._notify_state_changed("draft")
        return formatted_emoji

    def add_visible_user(self, user: User) -> None:
        """ダイレクト投稿の公開先ユーザー一覧へ重複なしでユーザーを追加する。"""
        if any(existing_user.id == user.id for existing_user in self._visible_users):
            # 同じユーザー ID が既に宛先一覧へ含まれているため重複追加しない
            return

        self._visible_users.append(user)
        self._notify_state_changed("visible_users")

    def remove_visible_user(self, user_id: str) -> None:
        """指定ユーザー ID をダイレクト投稿の公開先ユーザー一覧から除外する。"""
        previous_count = len(self._visible_users)

        self._visible_users = [user for user in self._visible_users if user.id != user_id]

        if len(self._visible_users) != previous_count:
            self._notify_state_changed("visible_users")

    async def search_users(self, query: str) -> bool:
        """指定クエリでダイレクト投稿の宛先候補ユーザーを検索し、成功すれば `True` を返す。"""
        cleaned_query = query.strip()

        if not cleaned_query:
            # 空クエリの場合は API 呼び出しを行わず検索結果のみクリアする
            self._user_search_results = []
            self._notify_state_changed("user_search")
            return True

        self._is_searching_users = True
        self._notify_state_changed("user_search")

        try:
            self._user_search_results = await self._model.search_users(cleaned_query)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_searching_users = False
            self._notify_state_changed("user_search")

    async def refresh_drafts(self, *, limit: int = 30) -> bool:
        """ログイン中アカウントのサーバー下書き一覧を再取得し、成功すれば `True` を返す。"""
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
        """取得済み下書き一覧から指定 ID の下書きを読み込み、編集フォームへ反映する。"""
        target_draft = next((draft for draft in self._drafts if draft.id == draft_id), None)

        if target_draft is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False

        self._active_draft_id = target_draft.id
        self._text = target_draft.text or ""
        self._cw = target_draft.cw
        self._visibility = target_draft.visibility
        self._reply_id = target_draft.reply_id
        self._renote_id = target_draft.renote_id
        self._visible_users = (
            await self._model.resolve_users(target_draft.visible_user_ids)
            if target_draft.visible_user_ids
            else []
        )
        self._user_search_results = []

        self._notify_state_changed("draft_loaded")
        self._notify_info("create_note.draft_loaded")
        return True

    async def save_as_draft(self) -> bool:
        """現在の編集内容をサーバー下書きとして保存し、成功時はフォームを初期化する。"""
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        self._is_submitting = True
        self._notify_state_changed("submitting")

        try:
            visible_user_ids = (
                self.visible_user_ids if self._visibility is Visibility.SPECIFIED else []
            )

            saved_draft = await self._model.save_draft(
                draft_id=self._active_draft_id,
                text=self._text if self._text != "" else None,
                cw=self._cw,
                visibility=self._visibility,
                visible_user_ids=visible_user_ids,
                reply_id=self._reply_id,
                renote_id=self._renote_id,
            )

            # 保存した下書きを先頭へ配置しつつ、同 ID の旧エントリを置き換える
            self._drafts = [
                saved_draft,
                *[draft for draft in self._drafts if draft.id != saved_draft.id],
            ]
            self.reset()
            self._notify_info("create_note.draft_saved")
            self._notify_action_completed("draft_saved", draft_id=saved_draft.id)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_submitting = False
            self._notify_state_changed("submitting")

    async def delete_draft(self, draft_id: str) -> bool:
        """指定したサーバー下書きを削除し、ローカルの下書き一覧からも取り除く。"""
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        try:
            await self._model.delete_draft(draft_id)
        except MistError as exc:
            self._notify_exception(exc)
            return False

        self._drafts = [draft for draft in self._drafts if draft.id != draft_id]

        if self._active_draft_id == draft_id:
            self._active_draft_id = None

        self._notify_state_changed("drafts")
        self._notify_info("create_note.draft_deleted")
        return True

    async def discard_current(self) -> bool:
        """現在の編集内容を破棄する。下書きを編集中かつログイン中であればサーバー下書きも削除する。"""
        draft_id = self._active_draft_id

        if draft_id is not None and self._model.is_logged_in:
            # サーバー下書きを編集中かつログイン中のため、対応する下書きをサーバー側からも削除する
            try:
                await self._model.delete_draft(draft_id)
                self._drafts = [draft for draft in self._drafts if draft.id != draft_id]
            except MistError as exc:
                self._notify_exception(exc)
                return False

        self.reset()
        self._notify_action_completed("draft_discarded")
        return True

    def reset(self) -> None:
        """編集中のノート内容とダイレクト宛先検索状態を初期状態へリセットする。"""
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
        """現在の編集内容でノートを投稿し、成功時は紐づく下書きを削除してフォームを初期化する。"""
        if not self._model.is_logged_in:
            self._notify_error(ErrorCode.AUTH_REQUIRED)
            return False

        if not self._text.strip() and not self._renote_id:
            # 本文もリノート対象も指定されていない場合は投稿不可のためバリデーションエラーを通知する
            self._notify_error(ErrorCode.VALIDATION_ERROR)
            return False

        self._is_submitting = True
        self._notify_state_changed("submitting")
        backing_draft_id = self._active_draft_id

        try:
            visible_user_ids = (
                self.visible_user_ids
                if self._visibility is Visibility.SPECIFIED and self._visible_users
                else None
            )

            created_note = await self._model.create_note(
                text=self._text if self._text.strip() else None,
                cw=self._cw,
                visibility=self._visibility,
                visible_user_ids=visible_user_ids,
                reply_id=self._reply_id,
                renote_id=self._renote_id,
            )

            if backing_draft_id is not None:
                # サーバー下書きから投稿に成功したため、元の下書きを後始末として削除する（失敗時は警告のみ）
                try:
                    await self._model.delete_draft(backing_draft_id)
                    self._drafts = [
                        draft for draft in self._drafts if draft.id != backing_draft_id
                    ]
                except MistError as exc:
                    logger.warning("Failed to remove published draft %s: %s", backing_draft_id, exc)

            self.reset()
            self._notify_info("create_note.submitted")
            self._notify_action_completed("note_submitted", note_id=created_note.id)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_submitting = False
            self._notify_state_changed("submitting")

    def _on_session_event(self, _event: SessionChangedEvent) -> None:
        """セッション変更時に下書き一覧と宛先検索結果を破棄して View へ通知する。"""
        self._drafts = []
        self._user_search_results = []

        self._notify_state_changed("session")
