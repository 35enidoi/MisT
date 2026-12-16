"""タイムライン一覧の表示・有界 DB ウィンドウ・選択ノート管理を担う UI 非依存の TimelineViewModel。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from mist.model.app_model import AppModel, SessionChangedEvent
from mist.model.domain import Note, TimelineType, Visibility
from mist.model.errors import ErrorCode, MistError
from mist.model.store import (
    NotesDeletedEvent,
    NotesUpsertedEvent,
    StoreEvent,
    TimelineUpdatedEvent,
)
from mist.model.streaming import StreamStatus, StreamStatusEvent
from mist.viewmodel.base import BaseViewModel


def nyaize(text: str) -> str:
    """`isCat=True` のユーザー向けに Misskey 互換のにゃんぷっぷー変換を適用する。"""
    return text.replace("な", "にゃ").replace("ナ", "ニャ")


@dataclass(frozen=True, slots=True)
class NoteViewItem:
    """レイアウトや幅計算を含まない、View 向けの構造化ノート表現。"""

    note_id: str
    instance: str
    created_at: str
    author_display_name: str
    author_acct: str
    is_bot: bool
    is_cat: bool
    badge_roles: tuple[str, ...]
    cw: Optional[str]
    text: Optional[str]
    visibility: Visibility
    is_pure_renote: bool
    is_quote: bool
    is_reply: bool
    renote: Optional[NoteViewItem]
    reply: Optional[NoteViewItem]
    file_count: int
    renote_count: int
    replies_count: int
    reactions: tuple[tuple[str, int], ...]
    my_reaction: Optional[str]

    @classmethod
    def from_note(cls, note: Note, *, _depth: int = 0) -> NoteViewItem:
        """ドメインモデルの `Note` から `NoteViewItem` を再帰的に構築する（ネストは最大 2 階層まで）。"""
        raw_text = note.text
        display_text = (
            nyaize(raw_text) if (raw_text is not None and note.user.is_cat) else raw_text
        )
        display_cw = (
            nyaize(note.cw) if (note.cw is not None and note.user.is_cat) else note.cw
        )
        cleaned_reactions = tuple(
            (reaction_name.replace("@.", ""), count)
            for reaction_name, count in note.reactions.items()
        )
        renote_item = (
            cls.from_note(note.renote, _depth=_depth + 1)
            if (note.renote is not None and _depth < 2)
            else None
        )
        reply_item = (
            cls.from_note(note.reply, _depth=_depth + 1)
            if (note.reply is not None and _depth < 2)
            else None
        )
        badge_roles = tuple(role.name for role in note.user.badge_roles if role.name)

        return cls(
            note_id=note.id,
            instance=note.instance,
            created_at=note.created_at,
            author_display_name=note.user.display_name,
            author_acct=note.user.acct(note.instance),
            is_bot=note.user.is_bot,
            is_cat=note.user.is_cat,
            badge_roles=badge_roles,
            cw=display_cw,
            text=display_text,
            visibility=note.visibility,
            is_pure_renote=note.is_pure_renote,
            is_quote=note.is_quote,
            is_reply=note.is_reply,
            renote=renote_item,
            reply=reply_item,
            file_count=len(note.files),
            renote_count=note.renote_count,
            replies_count=note.replies_count,
            reactions=cleaned_reactions,
            my_reaction=note.my_reaction,
        )


DEFAULT_AUTO_LOAD_THRESHOLD = 5
DEFAULT_MAX_VISIBLE_NOTES = 100
DEFAULT_WINDOW_SLIDE_STEP = 30


class TimelineViewModel(BaseViewModel):
    """タイムライン種別の切り替え、有界 DB スライディングウィンドウ、および選択ノートカーソルを管理する ViewModel。"""

    def __init__(
        self,
        model: AppModel,
        *,
        auto_load_threshold: int = DEFAULT_AUTO_LOAD_THRESHOLD,
        max_visible_notes: int = DEFAULT_MAX_VISIBLE_NOTES,
    ) -> None:
        """`AppModel` と自動読み込み閾値・最大表示件数を受け取り、タイムライン状態と各種購読を初期化する。"""
        super().__init__()
        self._model = model
        self._auto_load_threshold = max(0, auto_load_threshold)
        self._max_visible_notes = max(1, max_visible_notes)
        self._current_timeline: TimelineType = (
            TimelineType.HOME if model.is_logged_in else TimelineType.LOCAL
        )
        self._selected_note_id: Optional[str] = None
        self._follow_latest: bool = False
        self._is_loading: bool = False
        self._has_more_api: bool = True
        self._window_offset: int = 0
        self._failed_auto_load_until_id: Optional[str] = None
        self._items: list[NoteViewItem] = []

        self._track_subscription(
            model.note_store.events.subscribe(self._on_store_event)
        )
        self._track_subscription(
            model.session_events.subscribe(self._on_session_event)
        )
        self._track_subscription(
            model.streaming.events.subscribe(self._on_stream_event)
        )

        self._model.set_streaming_timeline(self._current_timeline)
        self._rebuild_items()

    @property
    def current_timeline(self) -> TimelineType:
        """現在表示中のタイムライン種別を返す。"""
        return self._current_timeline

    @property
    def available_timelines(self) -> tuple[TimelineType, ...]:
        """クライアントが対応するタイムライン種別の一覧を返す。"""
        return (
            TimelineType.HOME,
            TimelineType.LOCAL,
            TimelineType.HYBRID,
            TimelineType.GLOBAL,
        )

    @property
    def current_instance(self) -> str:
        """現在接続対象となっているインスタンスのホスト名を返す。"""
        return self._model.current_instance

    @property
    def is_logged_in(self) -> bool:
        """アカウントにログイン中であれば `True` を返す。"""
        return self._model.is_logged_in

    @property
    def current_account_label(self) -> Optional[str]:
        """現在アクティブなアカウントの表示用ラベルを返す。未ログイン時は `None`。"""
        account = self._model.current_account
        return account.label if account is not None else None

    @property
    def is_loading(self) -> bool:
        """タイムラインの API 取得処理を実行中であれば `True` を返す。"""
        return self._is_loading

    @property
    def stream_status(self) -> StreamStatus:
        """現在の WebSocket ストリーミング接続状態を返す。"""
        return self._model.streaming.status

    @property
    def max_visible_notes(self) -> int:
        """1 回の DB ウィンドウで保持・表示するノートの最大件数を返す。"""
        return self._max_visible_notes

    @property
    def window_offset(self) -> int:
        """現在の表示ウィンドウの DB 先頭からのオフセット件数を返す。"""
        return self._window_offset

    @property
    def has_newer_in_store(self) -> bool:
        """現在の表示ウィンドウより新しいノートがストア内に存在すれば `True` を返す。"""
        return self._window_offset > 0

    @property
    def total_stored_count(self) -> int:
        """現在のタイムラインに関してストア内に保持されているノート総数を返す。"""
        return self._model.note_store.get_timeline_count(
            self._model.current_instance,
            self._current_timeline,
        )

    @property
    def has_older_in_store(self) -> bool:
        """現在の表示ウィンドウより古いノートがストア内に残っていれば `True` を返す。"""
        return self._window_offset + len(self._items) < self.total_stored_count

    @property
    def has_more(self) -> bool:
        """ストア内またはサーバー側にさらに古いノートが残っている可能性があれば `True` を返す。"""
        return self._has_more_api or self.has_older_in_store

    @property
    def auto_load_threshold(self) -> int:
        """自動読み込みを発動する端からの残り件数閾値を返す。"""
        return self._auto_load_threshold

    @property
    def notes(self) -> list[NoteViewItem]:
        """現在の表示ウィンドウに含まれるノート一覧のコピーを返す。"""
        return list(self._items)

    @property
    def selected_note_id(self) -> Optional[str]:
        """現在選択中のノート ID を返す。未選択時は `None`。"""
        return self._selected_note_id

    @property
    def follow_latest(self) -> bool:
        """最新ノートへの自動追従モードが有効であれば `True` を返す。"""
        return self._follow_latest

    def set_follow_latest(self, enabled: bool) -> None:
        """最新ノートへの自動追従モードを設定する。過去ウィンドウ閲覧中に有効化した場合は最新へ復帰する。"""
        if enabled and self._window_offset > 0:
            # 過去ウィンドウ閲覧中に追従モードを有効化したため、先頭ウィンドウへ戻して最新ノートへ同期する
            self._window_offset = 0
            was_enabled = self._follow_latest
            self._follow_latest = True

            self._rebuild_items()

            if not was_enabled:
                self._notify_state_changed("follow_latest")

            self._notify_state_changed("timeline")
            return

        selection_changed = False

        if enabled and self._items and self._selected_note_id != self._items[0].note_id:
            # 追従モード有効化時に先頭以外のノートが選択されていたため、先頭（最新）ノートへ選択を合わせる
            self._selected_note_id = self._items[0].note_id
            selection_changed = True

        if self._follow_latest == enabled:
            # 追従フラグ自体に変化がない場合は、選択位置が変わったときだけ View へ通知して終了する
            if selection_changed:
                self._notify_state_changed("selection")
            return

        self._follow_latest = enabled
        self._notify_state_changed("follow_latest")

        if selection_changed:
            self._notify_state_changed("selection")

    def toggle_follow_latest(self) -> bool:
        """最新ノートへの自動追従モードを反転し、切り替え後の状態を返す。"""
        self.set_follow_latest(not self._follow_latest)
        return self._follow_latest

    @property
    def selected_note(self) -> Optional[NoteViewItem]:
        """現在選択中のノートアイテムを返す。未選択または表示ウィンドウ外の場合は `None`。"""
        if self._selected_note_id is None:
            return None

        for note_item in self._items:
            if note_item.note_id == self._selected_note_id:
                return note_item

        return None

    @property
    def target_note_id(self) -> Optional[str]:
        """操作対象となる実質的なノート ID を返す。純粋なリノートの場合は元ノートの ID へ展開する。"""
        note_item = self.selected_note

        if note_item is None:
            return None

        if note_item.is_pure_renote and note_item.renote is not None:
            # 純粋なリノートに対するリアクション・リノート等はリノート元のノートへ適用する
            return note_item.renote.note_id

        return note_item.note_id

    @property
    def selected_index(self) -> Optional[int]:
        """現在選択中のノートの表示一覧内インデックスを返す。見つからない場合は `None`。"""
        if self._selected_note_id is None:
            return None

        for idx, note_item in enumerate(self._items):
            if note_item.note_id == self._selected_note_id:
                return idx

        return None

    def can_select_timeline(self, timeline: TimelineType) -> bool:
        """現在のログイン状態で指定タイムラインを選択可能であれば `True` を返す。"""
        return not timeline.requires_auth or self._model.is_logged_in

    def ensure_logged_in(self) -> bool:
        """ログイン状態を確認し、未ログインであれば `AUTH_REQUIRED` エラー通知を発行して `False` を返す。"""
        if self._model.is_logged_in:
            return True

        self._notify_error(ErrorCode.AUTH_REQUIRED)
        return False

    def should_auto_load_more(self) -> bool:
        """選択位置が末尾付近に達し、古いノートを自動読み込みすべきであれば `True` を返す。"""
        if not self.can_auto_load_more_from_scroll():
            return False

        selected_idx = self.selected_index

        if selected_idx is None:
            return False

        remaining_count = len(self._items) - 1 - selected_idx
        return remaining_count <= self._auto_load_threshold

    def can_auto_load_more_from_scroll(self) -> bool:
        """下方向スクロール時に安全に `load_more` を起動できる状態であれば `True` を返す。"""
        if self._is_loading or not self._items:
            return False

        if self.has_older_in_store:
            return True

        if not self._has_more_api:
            return False

        if not self.can_select_timeline(self._current_timeline):
            return False

        oldest_note_id = self._items[-1].note_id
        return self._failed_auto_load_until_id != oldest_note_id

    def should_auto_load_newer(self) -> bool:
        """過去ノートを閲覧中かつ選択位置が先頭付近に近づいた場合に `True` を返す。"""
        if not self.can_auto_load_newer_from_scroll():
            return False

        selected_idx = self.selected_index

        if selected_idx is None:
            return False

        return selected_idx <= self._auto_load_threshold

    def can_auto_load_newer_from_scroll(self) -> bool:
        """上方向スクロールで新しいキャッシュノート側へウィンドウを戻せる状態であれば `True` を返す。"""
        return (not self._is_loading) and self._window_offset > 0 and bool(self._items)

    def load_newer(self, *, step: int = DEFAULT_WINDOW_SLIDE_STEP) -> bool:
        """API 通信を行わずに、表示ウィンドウを新しいキャッシュノート側へスライドする。"""
        if self._is_loading or self._window_offset <= 0:
            return False

        max_slide = max(1, self._max_visible_notes - 1)
        actual_step = min(max(1, step), max_slide, self._window_offset)

        self._window_offset = max(0, self._window_offset - actual_step)
        self._rebuild_items()
        self._notify_state_changed("timeline")
        return True

    async def refresh(self, *, limit: int = 30) -> bool:
        """先頭ウィンドウへ戻したうえで現在のタイムラインを API から再取得する。"""
        if not self.can_select_timeline(self._current_timeline):
            self._notify_error(
                ErrorCode.AUTH_REQUIRED,
                timeline=self._current_timeline.value,
            )
            return False

        self._window_offset = 0
        self._has_more_api = True
        self._failed_auto_load_until_id = None
        self._is_loading = True
        self._notify_state_changed("loading")

        try:
            await self._model.fetch_timeline(self._current_timeline, limit=limit)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def load_more(self, *, limit: int = 30) -> bool:
        """古いノートを追加読み込みする。DB 内に未表示分があれば先にスライドし、尽きたら API から取得する。"""
        if self._is_loading:
            return False

        if not self._items:
            return await self.refresh(limit=limit)

        total_before = self.total_stored_count
        remaining_in_store = total_before - (self._window_offset + len(self._items))

        if remaining_in_store > 0:
            # DB に現在ウィンドウより古いノートが残っているため、API を呼ばずウィンドウをスライドする
            max_slide = max(1, self._max_visible_notes - 1)
            step = min(max(1, limit), max_slide, remaining_in_store)

            self._window_offset += step
            self._rebuild_items()
            self._notify_state_changed("timeline")
            return True

        if not self.can_select_timeline(self._current_timeline):
            self._notify_error(
                ErrorCode.AUTH_REQUIRED,
                timeline=self._current_timeline.value,
            )
            return False

        oldest_note_id = (
            self._model.note_store.get_oldest_timeline_note_id(
                self._model.current_instance,
                self._current_timeline,
            )
            or self._items[-1].note_id
        )

        self._is_loading = True
        self._notify_state_changed("loading")

        try:
            await self._model.fetch_timeline(
                self._current_timeline,
                limit=limit,
                until_id=oldest_note_id,
            )

            self._failed_auto_load_until_id = None

            if self.total_stored_count <= total_before:
                # 取得前後でストア総数が増えていないため、サーバー側にこれ以上古いノートはないと判断する
                self._has_more_api = False

            return True
        except MistError as exc:
            self._failed_auto_load_until_id = oldest_note_id
            self._notify_exception(exc)
            return False
        finally:
            self._is_loading = False
            self._notify_state_changed("loading")

    async def switch_timeline(
        self,
        timeline: TimelineType,
        *,
        auto_refresh: bool = True,
    ) -> bool:
        """表示するタイムライン種別を切り替え、必要に応じて最新ノートを API から取得する。"""
        if not self.can_select_timeline(timeline):
            self._notify_error(ErrorCode.AUTH_REQUIRED, timeline=timeline.value)
            return False

        self._current_timeline = timeline
        self._selected_note_id = None
        self._window_offset = 0
        self._has_more_api = True
        self._failed_auto_load_until_id = None

        self._model.set_streaming_timeline(timeline)
        self._rebuild_items()
        self._notify_state_changed("timeline")

        if auto_refresh:
            return await self.refresh()

        return True

    def select_note(self, note_id: Optional[str]) -> None:
        """指定ノートを選択状態にする。明示選択時は自動追従を解除し、必要に応じてキャプチャ対象を同期する。"""
        if note_id is not None and not any(
            note_item.note_id == note_id for note_item in self._items
        ):
            # 現在の表示ウィンドウに含まれないノート ID は選択不可のため無視する
            return

        disabled_follow = False

        if note_id is not None and self._follow_latest:
            # ユーザーが特定のノートを選択したため、最新ノートへの自動追従モードを解除する
            self._follow_latest = False
            disabled_follow = True

        selection_changed = self._selected_note_id != note_id

        if not selection_changed and not disabled_follow:
            return

        self._selected_note_id = note_id

        if selection_changed and self._model.streaming.is_active:
            # ストリーミング稼働中に未キャプチャのノートを選択した場合、リアクション更新を受け取るため再同期する
            target_note_id = self.target_note_id
            captured_note_ids = self._model.streaming.captured_note_ids

            if (note_id and note_id not in captured_note_ids) or (
                target_note_id and target_note_id not in captured_note_ids
            ):
                # 選択ノートまたはリノート元のいずれかが未キャプチャのため、キャプチャ対象一覧を再同期する
                self._sync_captured_notes()

        if disabled_follow:
            self._notify_state_changed("follow_latest")

        if selection_changed:
            self._notify_state_changed("selection")

    def select_next(self) -> None:
        """現在選択中の次のノートを選択する。未選択の場合は先頭ノートを選択する。"""
        if not self._items:
            return

        selected_idx = self.selected_index

        if selected_idx is None:
            self.select_note(self._items[0].note_id)
        elif selected_idx + 1 < len(self._items):
            self.select_note(self._items[selected_idx + 1].note_id)

    def select_prev(self) -> None:
        """現在選択中の前のノートを選択する。未選択の場合は先頭ノートを選択する。"""
        if not self._items:
            return

        selected_idx = self.selected_index

        if selected_idx is None:
            self.select_note(self._items[0].note_id)
        elif selected_idx > 0:
            self.select_note(self._items[selected_idx - 1].note_id)

    async def renote_selected(self) -> bool:
        """現在選択中のノート（純粋リノート時は元ノート）をリノートし、成功すれば `True` を返す。"""
        target_note_id = self.target_note_id

        if target_note_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False

        try:
            await self._model.renote(target_note_id)
            self._notify_info("timeline.renote_success")
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    async def react_selected(self, reaction: str) -> bool:
        """現在選択中のノート（純粋リノート時は元ノート）へリアクションを送信する。"""
        target_note_id = self.target_note_id

        if target_note_id is None:
            self._notify_error(ErrorCode.NOT_FOUND)
            return False

        return await self.react_to_note(target_note_id, reaction)

    async def react_to_note(self, note_id: str, reaction: str) -> bool:
        """指定ノート ID へリアクションを送信し、成功すれば `True` を返す。"""
        try:
            await self._model.react_to_note(note_id, reaction)
            self._notify_info("timeline.reaction_success", reaction=reaction)
            return True
        except MistError as exc:
            self._notify_exception(exc)
            return False

    def _apply_selection_invariant(self) -> None:
        """一覧が空なら選択解除、自動追従中または選択ノートが範囲外なら先頭ノートを選択する不変条件を適用する。"""
        if not self._items:
            self._selected_note_id = None
        elif (
            self._follow_latest
            or self._selected_note_id is None
            or not any(note_item.note_id == self._selected_note_id for note_item in self._items)
        ):
            # 自動追従中・未選択・または従来の選択ノートがウィンドウ外になった場合は先頭ノートを選択する
            self._selected_note_id = self._items[0].note_id

    def _rebuild_items(self) -> None:
        """現在のタイムラインとウィンドウオフセットに従い、ストアから表示用ノート一覧を再構築する。"""
        if self._window_offset > 0:
            # ストア件数の減少によってオフセットが有効範囲を超えないよう上限へ丸める
            total_count = self.total_stored_count
            max_offset = max(0, total_count - self._max_visible_notes)

            if self._window_offset > max_offset:
                self._window_offset = max_offset

        stored_notes = self._model.note_store.get_timeline_notes(
            self._model.current_instance,
            self._current_timeline,
            limit=self._max_visible_notes,
            offset=self._window_offset,
        )

        self._items = [NoteViewItem.from_note(note) for note in stored_notes]
        self._apply_selection_invariant()
        self._sync_captured_notes()

    def _sync_captured_notes(self) -> None:
        """ストリーミング稼働中に選択中および表示中ノートの ID を最大 60 件収集し、キャプチャ対象を同期する。"""
        if not self._model.streaming.is_active:
            return

        ordered_note_ids: list[str] = []
        target_note_id = self.target_note_id

        if target_note_id:
            ordered_note_ids.append(target_note_id)

        if self._selected_note_id:
            ordered_note_ids.append(self._selected_note_id)

        for note_item in self._items:
            ordered_note_ids.append(note_item.note_id)

            if note_item.renote is not None:
                ordered_note_ids.append(note_item.renote.note_id)

            if note_item.reply is not None:
                ordered_note_ids.append(note_item.reply.note_id)

            if len(ordered_note_ids) >= 60:
                break

        self._model.sync_captured_notes(ordered_note_ids)

    def _on_store_event(self, event: StoreEvent) -> None:
        """ノートストアからのタイムライン更新・ノート更新・ノート削除イベントを差分反映する。"""
        if isinstance(event, TimelineUpdatedEvent):
            if (
                event.instance != self._model.current_instance
                or event.timeline != self._current_timeline
            ):
                # 現在表示中のインスタンス・タイムライン以外の更新イベントは無視する
                return

            if event.operation == "prepend":
                # ストリーミング等で新着ノートが先頭へ追加された場合の差分反映を行う
                if self._window_offset > 0 and self._items:
                    # 過去履歴を閲覧中 (window_offset > 0) のため、先頭の新着を読み込まず表示ウィンドウを固定する
                    new_offset = self._model.note_store.get_timeline_index(
                        event.instance,
                        event.timeline,
                        self._items[0].note_id,
                    )

                    if new_offset is not None:
                        self._window_offset = new_offset
                        return

                    # 基準にしていた先頭ノートがキャッシュから消えた場合は先頭ウィンドウへ戻して再構築する
                    self._window_offset = 0
                    self._rebuild_items()
                    self._notify_state_changed("timeline_stream")
                    return

                # 最新ウィンドウ (window_offset == 0) 閲覧中のため、新着分だけ先頭へ O(1) 追加して上限で切り詰める
                prepend_note_ids = event.added_ids or event.note_ids[:1]
                new_note_items: list[NoteViewItem] = []

                for note_id in prepend_note_ids:
                    fetched_note = self._model.note_store.get_note(event.instance, note_id)

                    if fetched_note is not None:
                        new_note_items.append(NoteViewItem.from_note(fetched_note))

                if not new_note_items:
                    return

                new_note_id_set = {note_item.note_id for note_item in new_note_items}
                merged_note_items = new_note_items + [
                    note_item
                    for note_item in self._items
                    if note_item.note_id not in new_note_id_set
                ]
                trimmed_note_items = merged_note_items[: self._max_visible_notes]

                if (
                    not self._follow_latest
                    and self._selected_note_id is not None
                    and len(merged_note_items) > self._max_visible_notes
                    and any(
                        note_item.note_id == self._selected_note_id for note_item in self._items
                    )
                    and not any(
                        note_item.note_id == self._selected_note_id
                        for note_item in trimmed_note_items
                    )
                ):
                    # 自動追従オフ時に選択中ノートが下端から押し出されるのを防ぐため、現在の表示位置を DB オフセットで固定する
                    new_offset = self._model.note_store.get_timeline_index(
                        event.instance,
                        event.timeline,
                        self._items[0].note_id,
                    )

                    if new_offset is not None and new_offset > 0:
                        # 現在の表示先頭ノートの位置へオフセットをずらしてウィンドウを固定する
                        self._window_offset = new_offset
                        self._notify_state_changed("window")
                        return

                self._items = trimmed_note_items
                self._apply_selection_invariant()
                self._sync_captured_notes()
                scope = "timeline" if self._is_loading else "timeline_stream"
                self._notify_state_changed(scope)
                return

            if event.operation == "append":
                # 古いノートが末尾へ追加された場合、現在表示位置が DB 末尾に接していたときだけウィンドウを下へ進める
                if not event.added_ids:
                    return

                total_count = (
                    event.total_count
                    if event.total_count is not None
                    else self.total_stored_count
                )
                prev_end = self._window_offset + len(self._items)
                prev_total = total_count - len(event.added_ids)

                if prev_end >= prev_total:
                    # DB の末尾付近を閲覧中だったため、追加された古いノートが見える位置までオフセットを進める
                    needed_offset = max(0, total_count - self._max_visible_notes)
                    max_advance = self._window_offset + max(1, self._max_visible_notes - 1)

                    self._window_offset = min(needed_offset, max_advance)
                    self._rebuild_items()
                    self._notify_state_changed("timeline")

                return

            if event.operation == "delete":
                # ノート削除の差分更新は直前に届く NotesDeletedEvent 側で処理済みのためここでは何もしない
                return

            # "replace" または "clear" 操作時は先頭ウィンドウから一覧全体を再構築する
            self._window_offset = 0
            self._rebuild_items()
            scope = "timeline" if self._is_loading else "timeline_stream"
            self._notify_state_changed(scope)

        elif isinstance(event, NotesUpsertedEvent):
            # 表示中ノート（リノート元・返信先を含む）のリアクション数等が更新された場合に差分だけ差し替える
            if event.instance != self._model.current_instance or not self._items:
                return

            changed_note_ids = set(event.note_ids)
            any_changed = False

            for idx, note_item in enumerate(self._items):
                matches_updated_note = (
                    note_item.note_id in changed_note_ids
                    or (
                        note_item.renote is not None
                        and note_item.renote.note_id in changed_note_ids
                    )
                    or (
                        note_item.reply is not None
                        and note_item.reply.note_id in changed_note_ids
                    )
                )

                if not matches_updated_note:
                    continue

                fresh_note = self._model.note_store.get_note(event.instance, note_item.note_id)

                if fresh_note is not None:
                    projected_note = NoteViewItem.from_note(fresh_note)

                    if projected_note != note_item:
                        self._items[idx] = projected_note
                        any_changed = True

            if any_changed:
                self._notify_state_changed("items")

        elif isinstance(event, NotesDeletedEvent):
            # 削除イベントに該当する表示中ノートを除外し、ネスト参照先が削除されたノートは最新状態で再構築する
            if event.instance != self._model.current_instance or not self._items:
                return

            deleted_note_ids = set(event.note_ids)
            any_changed = False
            updated_note_items: list[NoteViewItem] = []

            for note_item in self._items:
                if note_item.note_id in deleted_note_ids:
                    # ノート本体が削除されたため表示一覧から取り除く
                    any_changed = True
                    continue

                nested_deleted = (
                    (
                        note_item.renote is not None
                        and note_item.renote.note_id in deleted_note_ids
                    )
                    or (
                        note_item.reply is not None
                        and note_item.reply.note_id in deleted_note_ids
                    )
                )

                if nested_deleted:
                    # リノート元または返信先が削除されたため、ストアの最新状態からノートを再投影する
                    fresh_note = self._model.note_store.get_note(event.instance, note_item.note_id)

                    if fresh_note is not None:
                        updated_note_items.append(NoteViewItem.from_note(fresh_note))
                        any_changed = True
                        continue

                updated_note_items.append(note_item)

            if any_changed:
                # 表示一覧に変化があったため結果を反映し、件数が減って下に余剰キャッシュがあれば再構築で補充する
                self._items = updated_note_items

                if len(self._items) < self._max_visible_notes and self.has_older_in_store:
                    # 削除で表示件数が上限未満になり下に余剰キャッシュがあるため、再構築して補充する
                    self._rebuild_items()
                else:
                    # 再構築不要なため、選択不変条件とキャプチャ対象だけ更新する
                    self._apply_selection_invariant()
                    self._sync_captured_notes()

                self._notify_state_changed("timeline_stream")
            elif self._window_offset > 0:
                # 表示ウィンドウ外のノートが削除されてオフセットがずれた可能性があるため、先頭ノートの位置を再同期する
                new_offset = self._model.note_store.get_timeline_index(
                    event.instance,
                    self._current_timeline,
                    self._items[0].note_id,
                )

                if new_offset is not None:
                    self._window_offset = new_offset

    def _on_session_event(self, event: SessionChangedEvent) -> None:
        """セッション変更時に認証要件に応じてタイムライン種別を調整し、表示状態とストリーミング購読を初期化する。"""
        if event.reason in ("instance_changed", "account_changed", "logged_out"):
            # インスタンス・アカウント変更またはログアウト時は、タイムライン種別とページング状態をリセットする
            if not self._model.is_logged_in and self._current_timeline.requires_auth:
                # 未ログイン状態で認証必須タイムラインを開いていたためローカルタイムラインへフォールバックする
                self._current_timeline = TimelineType.LOCAL
            elif event.reason == "account_changed" and self._model.is_logged_in:
                # 別アカウントへ切り替えたためホームタイムラインへ移動する
                self._current_timeline = TimelineType.HOME

            self._selected_note_id = None
            self._window_offset = 0
            self._has_more_api = True
            self._failed_auto_load_until_id = None

            self._model.set_streaming_timeline(self._current_timeline)
            self._rebuild_items()
            self._notify_state_changed("session")

    def _on_stream_event(self, event: StreamStatusEvent) -> None:
        """ストリーミング接続状態の変化を受け取り、接続開始・確立時にキャプチャ対象を同期して View へ通知する。"""
        if event.status in (StreamStatus.CONNECTING, StreamStatus.CONNECTED):
            # ストリーミングの接続開始または確立直後に表示中ノートのキャプチャ対象を同期する
            self._sync_captured_notes()

        self._notify_state_changed("stream")
