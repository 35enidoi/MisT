"""タイムラインのノート行・ノート詳細ペインおよび ListView 差分同期を提供する共通ウィジェット群。"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Sequence
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import ListItem, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import Visibility
from mist.view.tui.css import NOTE_LIST_ITEM_CSS
from mist.viewmodel.timeline import NoteViewItem

# スクロール位置固定用のアンカー情報（基準 ListItem とビューポート上端からの相対 Y オフセット）
_ScrollAnchor = tuple[ListItem, float]


class ScrollNotifyListView(ListView):
    """上下端接近コールバック、無音スクロール、スクロールを伴わない選択同期を備えた ListView。"""

    def __init__(
        self,
        *,
        on_near_bottom: Callable[[], None],
        on_near_top: Optional[Callable[[], None]] = None,
        id: Optional[str] = None,
    ) -> None:
        """スクロール端到達時のコールバックを受け取り ListView を初期化する。"""
        super().__init__(id=id)
        self._on_near_bottom = on_near_bottom
        self._on_near_top = on_near_top
        self._suppress_index_scroll = False
        self._suppress_scroll_callbacks = False

    def watch_index(self, old_index: Optional[int], new_index: Optional[int]) -> None:
        """選択インデックス変更を監視する。抑止フラグ有効時は自動スクロールせずハイライトのみ更新する。"""
        if not self._suppress_index_scroll:
            super().watch_index(old_index, new_index)
            return

        # 画面外選択アイテムへの強制スクロールを防ぐため、ハイライト状態と通知のみ自前で更新する
        if self._is_valid_index(old_index):
            old_list_item = self._nodes[old_index]
            if isinstance(old_list_item, ListItem):
                old_list_item.highlighted = False

        if (
            new_index is not None
            and self._is_valid_index(new_index)
            and not self._nodes[new_index].disabled
        ):
            # 新しいインデックスが有効かつ操作可能な行を指すため、ハイライトを移して通知する
            new_list_item = self._nodes[new_index]
            if isinstance(new_list_item, ListItem):
                new_list_item.highlighted = True
            self.post_message(self.Highlighted(self, new_list_item))
        else:
            # 選択対象が無効または範囲外のため、未選択として通知する
            self.post_message(self.Highlighted(self, None))

    def set_index_without_scroll(self, new_index: Optional[int]) -> None:
        """ビューポートを自動スクロールさせずに `self.index` を更新する。"""
        previous_suppress = self._suppress_index_scroll
        self._suppress_index_scroll = True

        try:
            self.index = new_index
        finally:
            self._suppress_index_scroll = previous_suppress

    def scroll_to_silent(self, y: float) -> None:
        """端到達コールバックを発火させずに縦スクロール位置を即時設定する。"""
        previous_suppress = self._suppress_scroll_callbacks
        self._suppress_scroll_callbacks = True

        try:
            self.scroll_to(y=max(0.0, y), animate=False, immediate=True, force=True)
        finally:
            self._suppress_scroll_callbacks = previous_suppress

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        """縦スクロール量の変化を監視し、下端・上端付近への到達をコールバックへ通知する。"""
        super().watch_scroll_y(old_value, new_value)

        if self._suppress_scroll_callbacks:
            return

        if new_value > old_value and self.max_scroll_y > 0:
            # 下方向へスクロールして末尾から 6 行以内に入った場合は追加読み込みを要求する
            if self.max_scroll_y - new_value <= 6:
                self._on_near_bottom()
        elif new_value < old_value and self._on_near_top is not None and new_value <= 6:
            # 上方向へスクロールして先頭から 6 行以内に入った場合は新着側の読み込みを要求する
            self._on_near_top()


def _capture_scroll_anchor(
    list_view: ListView,
    surviving_widgets: Sequence[object],
    *,
    preferred_index: Optional[int] = None,
) -> Optional[_ScrollAnchor]:
    """DOM 変更前に、残存する可視 ListItem と画面上端からの相対 Y 座標をアンカーとして記録する。"""
    if not surviving_widgets or list_view.virtual_size.height <= 0:
        return None

    scroll_y = float(list_view.scroll_y)
    viewport_height = float(list_view.scrollable_content_region.height)
    viewport_bottom = scroll_y + viewport_height if viewport_height > 0 else scroll_y + 1.0
    current_children = list(list_view.children)

    if preferred_index is not None and 0 <= preferred_index < len(current_children):
        # 現在ハイライト中の行が残存かつ画面内に見えているなら、その行を最優先アンカーにする
        preferred_widget = current_children[preferred_index]
        if isinstance(preferred_widget, ListItem) and preferred_widget in surviving_widgets:
            virtual_region = preferred_widget.virtual_region
            if virtual_region.height > 0 and virtual_region.bottom > scroll_y and virtual_region.y < viewport_bottom:
                return (preferred_widget, float(virtual_region.y) - scroll_y)

    # ハイライト行が画面外または削除対象の場合は、ビューポート内に見える最初の残存行をアンカーにする
    for surviving_widget in surviving_widgets:
        if not isinstance(surviving_widget, ListItem):
            continue
        virtual_region = surviving_widget.virtual_region
        if virtual_region.height > 0 and virtual_region.bottom > scroll_y:
            return (surviving_widget, float(virtual_region.y) - scroll_y)

    return None


def _restore_scroll_anchor(list_view: ListView, anchor: Optional[_ScrollAnchor]) -> None:
    """`batch_update` 内で同期的に再レイアウトし、アンカー行の画面内 Y 位置を元どおり復元する。"""
    if anchor is None or not list_view.is_attached:
        return

    anchor_widget, desired_screen_y = anchor

    if not anchor_widget.is_attached or anchor_widget.parent is not list_view:
        return

    screen = list_view.screen

    if hasattr(screen, "_refresh_layout"):
        # DOM 挿入・削除直後の最新 virtual_region を取得するためレイアウトを即時更新する
        screen._refresh_layout()

    target_scroll_y = max(0.0, float(anchor_widget.virtual_region.y) - desired_screen_y)

    if isinstance(list_view, ScrollNotifyListView):
        list_view.scroll_to_silent(target_scroll_y)
    else:
        list_view.scroll_to(y=target_scroll_y, animate=False, immediate=True, force=True)


def apply_list_selection(
    list_view: ListView,
    selected_index: Optional[int],
    *,
    ensure_visible: bool = False,
    scroll_to_selection: bool = False,
) -> None:
    """ユーザー起因の Highlighted イベントを発火せずに ListView のハイライトと index を同期する。

    `scroll_to_selection` と `ensure_visible` が両方 False の場合は、画面外の選択行へ
    ビューポートが勝手にジャンプしないよう無音でインデックスのみ更新する。
    """
    list_items = list(list_view.children)

    if selected_index is None or not (0 <= selected_index < len(list_items)):
        return

    should_scroll = scroll_to_selection or ensure_visible

    with list_view.prevent(ListView.Highlighted):
        for item_index, list_item in enumerate(list_items):
            if isinstance(list_item, ListItem):
                is_selected = item_index == selected_index
                if list_item.highlighted != is_selected:
                    list_item.highlighted = is_selected

        if list_view.index != selected_index:
            # インデックスが変わった場合、スクロール不要なら無音更新でビューポート位置を守る
            if not should_scroll and isinstance(list_view, ScrollNotifyListView):
                list_view.set_index_without_scroll(selected_index)
            else:
                list_view.index = selected_index
        elif should_scroll:
            # 既に同一インデックスだが可視化が必要な場合は、レイアウト確定状況に応じてスクロールする
            selected_widget = list_items[selected_index]
            if selected_widget.region:
                list_view.scroll_to_widget(selected_widget, animate=False)
            else:
                list_view.call_after_refresh(
                    list_view.scroll_to_widget,
                    selected_widget,
                    animate=False,
                )


async def sync_list_view_incremental[TItem](
    list_view: ListView,
    items: Sequence[TItem],
    new_signatures: tuple[tuple[str, Hashable], ...],
    prev_signatures: tuple[tuple[str, Hashable], ...],
    *,
    make_widget: Callable[[TItem], ListItem],
    selected_index: Optional[int],
    force_refresh_text: bool = False,
    follow_latest: bool = False,
) -> tuple[tuple[str, Hashable], ...]:
    """Textual ListView を差分更新し、全件クリアによるちらつきとスクロール飛びを防ぐ。

    `follow_latest` が False のときは DOM 編集前後でスクロールアンカーを維持するため、
    ストリーミング新着が流れてきても閲覧中の行が押し流されたり画面外へ引き戻されたりしない。
    """
    if not list_view.is_attached:
        return prev_signatures

    current_children = list(list_view.children)
    old_item_ids = [signature[0] for signature in prev_signatures]
    new_item_ids = [signature[0] for signature in new_signatures]
    is_dom_aligned = len(current_children) == len(old_item_ids)
    previous_index = list_view.index

    # Case 1: 更新後リストが空になった場合
    if not items:
        if current_children:
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                await list_view.clear()
        return ()

    # Case 2: ID 列と順序が完全一致している場合（DOM 追加・削除なしでテキストのみ更新）
    if is_dom_aligned and new_item_ids == old_item_ids:
        if force_refresh_text or new_signatures != prev_signatures:
            # シグネチャが変わった行（リアクション増減・言語切替等）のみインプレース再描画する
            with list_view.app.batch_update():
                for item_index, list_item in enumerate(current_children):
                    if force_refresh_text or new_signatures[item_index] != prev_signatures[item_index]:
                        list_item.update_item(items[item_index])  # type: ignore[attr-defined]

        apply_list_selection(list_view, selected_index, scroll_to_selection=False)
        return new_signatures

    # Case 3: 先頭への追加（ストリーミング新着の到着など）
    if (
        is_dom_aligned
        and len(old_item_ids) > 0
        and len(new_item_ids) > len(old_item_ids)
        and new_item_ids[len(new_item_ids) - len(old_item_ids) :] == old_item_ids
    ):
        # 既存リストの末尾がそのまま残り先頭だけ増加したため、新着分のみ先頭へ挿入する
        prepended_count = len(new_item_ids) - len(old_item_ids)
        prepended_widgets = [make_widget(target_item) for target_item in items[:prepended_count]]
        scroll_anchor = (
            None
            if follow_latest
            else _capture_scroll_anchor(list_view, current_children, preferred_index=previous_index)
        )

        with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
            for existing_index, existing_item in enumerate(current_children):
                if force_refresh_text or new_signatures[prepended_count + existing_index] != prev_signatures[existing_index]:
                    existing_item.update_item(items[prepended_count + existing_index])  # type: ignore[attr-defined]

            await list_view.insert(0, prepended_widgets)

            if not list_view.is_attached:
                return prev_signatures

            apply_list_selection(
                list_view,
                selected_index,
                scroll_to_selection=follow_latest,
            )

            if follow_latest:
                # 最新追従モードでは最上部（Y=0）へ無音スクロールして最新行を表示する
                if isinstance(list_view, ScrollNotifyListView):
                    list_view.scroll_to_silent(0.0)
                else:
                    list_view.scroll_to(y=0.0, animate=False, immediate=True)
            else:
                # 閲覧位置固定モードでは挿入前のアンカー行を同じ画面内位置へ復元する
                _restore_scroll_anchor(list_view, scroll_anchor)

        return new_signatures

    # Case 4: 末尾への追加（無限スクロールや過去ログ追加読み込み）
    if (
        is_dom_aligned
        and len(old_item_ids) > 0
        and len(new_item_ids) > len(old_item_ids)
        and new_item_ids[: len(old_item_ids)] == old_item_ids
    ):
        # 既存リストの先頭部分がそのまま一致しているため、増えた末尾要素だけを extend する
        existing_count = len(old_item_ids)
        appended_widgets = [make_widget(target_item) for target_item in items[existing_count:]]

        with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
            for existing_index, existing_item in enumerate(current_children):
                if force_refresh_text or new_signatures[existing_index] != prev_signatures[existing_index]:
                    existing_item.update_item(items[existing_index])  # type: ignore[attr-defined]

            await list_view.extend(appended_widgets)

            if not list_view.is_attached:
                return prev_signatures

            apply_list_selection(list_view, selected_index, scroll_to_selection=False)

        return new_signatures

    # Case 5: 順序を維持した部分削除（ノート削除イベントやフィルター絞り込み）
    if is_dom_aligned and 0 < len(new_item_ids) < len(old_item_ids):
        # 新リストが旧リストの順序付き部分列になっているか走査し、削除対象と残存ペアを抽出する
        removed_indices: list[int] = []
        kept_index_pairs: list[tuple[int, int]] = []
        new_cursor = 0

        for old_index, old_item_id in enumerate(old_item_ids):
            if new_cursor < len(new_item_ids) and old_item_id == new_item_ids[new_cursor]:
                kept_index_pairs.append((old_index, new_cursor))
                new_cursor += 1
            else:
                removed_indices.append(old_index)

        if new_cursor == len(new_item_ids):
            # すべての新 ID が順序どおり残存していたため、削除対象行のみ DOM から除去する
            surviving_widgets = [current_children[old_index] for old_index, _ in kept_index_pairs]
            scroll_anchor = (
                None
                if follow_latest
                else _capture_scroll_anchor(list_view, surviving_widgets, preferred_index=previous_index)
            )

            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for old_index, new_index in kept_index_pairs:
                    if force_refresh_text or new_signatures[new_index] != prev_signatures[old_index]:
                        current_children[old_index].update_item(items[new_index])  # type: ignore[attr-defined]

                if isinstance(list_view, ScrollNotifyListView):
                    # remove_items 内部の index 再計算に伴う不要なスクロールを抑止する
                    previous_suppress = list_view._suppress_index_scroll
                    list_view._suppress_index_scroll = True
                    try:
                        await list_view.remove_items(removed_indices)
                    finally:
                        list_view._suppress_index_scroll = previous_suppress
                else:
                    await list_view.remove_items(removed_indices)

                if not list_view.is_attached:
                    return prev_signatures

                apply_list_selection(
                    list_view,
                    selected_index,
                    scroll_to_selection=follow_latest,
                )

                if not follow_latest:
                    _restore_scroll_anchor(list_view, scroll_anchor)

            return new_signatures

    # Case 6a: 上方向スライディングウィンドウ（先頭追加＋末尾トリム、100 件上限時の新着や load_newer）
    if is_dom_aligned and old_item_ids and old_item_ids[0] in new_item_ids:
        prepended_count = new_item_ids.index(old_item_ids[0])
        overlap_count = len(new_item_ids) - prepended_count

        if (
            0 < prepended_count < len(new_item_ids)
            and overlap_count <= len(old_item_ids)
            and new_item_ids[prepended_count:] == old_item_ids[:overlap_count]
        ):
            # 旧リスト先頭から続く重複区間を確認できたため、溢れた末尾を削除し新着を先頭へ挿入する
            tail_drop_indices = list(range(overlap_count, len(old_item_ids)))
            prepended_widgets = [make_widget(target_item) for target_item in items[:prepended_count]]
            surviving_widgets = current_children[:overlap_count]
            scroll_anchor = (
                None
                if follow_latest
                else _capture_scroll_anchor(list_view, surviving_widgets, preferred_index=previous_index)
            )

            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for overlap_index in range(overlap_count):
                    new_index = prepended_count + overlap_index
                    if force_refresh_text or new_signatures[new_index] != prev_signatures[overlap_index]:
                        current_children[overlap_index].update_item(items[new_index])  # type: ignore[attr-defined]

                if tail_drop_indices:
                    # ウィンドウ上限を超えた末尾行を自動スクロール抑止状態で除去する
                    if isinstance(list_view, ScrollNotifyListView):
                        previous_suppress = list_view._suppress_index_scroll
                        list_view._suppress_index_scroll = True
                        try:
                            await list_view.remove_items(tail_drop_indices)
                        finally:
                            list_view._suppress_index_scroll = previous_suppress
                    else:
                        await list_view.remove_items(tail_drop_indices)

                    if not list_view.is_attached:
                        return prev_signatures

                await list_view.insert(0, prepended_widgets)

                if not list_view.is_attached:
                    return prev_signatures

                apply_list_selection(
                    list_view,
                    selected_index,
                    scroll_to_selection=follow_latest,
                )

                if follow_latest:
                    # 最新追従モードでは最上部へ移動して先頭の新着を見せる
                    if isinstance(list_view, ScrollNotifyListView):
                        list_view.scroll_to_silent(0.0)
                    else:
                        list_view.scroll_to(y=0.0, animate=False, immediate=True)
                else:
                    # 非追従時は残存行のアンカー位置を復元し、閲覧位置がズレないようにする
                    _restore_scroll_anchor(list_view, scroll_anchor)

            return new_signatures

    # Case 6b: 下方向スライディングウィンドウ（先頭トリム＋末尾追加、100 件上限を超える過去ログ読み込み）
    if is_dom_aligned and new_item_ids and new_item_ids[0] in old_item_ids:
        dropped_head_count = old_item_ids.index(new_item_ids[0])
        overlap_count = len(old_item_ids) - dropped_head_count

        if (
            0 < dropped_head_count < len(old_item_ids)
            and overlap_count <= len(new_item_ids)
            and old_item_ids[dropped_head_count:] == new_item_ids[:overlap_count]
        ):
            # 旧リスト後半と新リスト前半が一致しているため、押し出された先頭を削除し末尾へ追加する
            head_drop_indices = list(range(dropped_head_count))
            appended_widgets = [make_widget(target_item) for target_item in items[overlap_count:]]
            surviving_widgets = current_children[dropped_head_count:]
            scroll_anchor = _capture_scroll_anchor(list_view, surviving_widgets, preferred_index=previous_index)

            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for overlap_index in range(overlap_count):
                    old_index = dropped_head_count + overlap_index
                    if force_refresh_text or new_signatures[overlap_index] != prev_signatures[old_index]:
                        current_children[old_index].update_item(items[overlap_index])  # type: ignore[attr-defined]

                if isinstance(list_view, ScrollNotifyListView):
                    # 先頭行削除に伴う index 変更でスクロール位置が飛ばないよう抑止する
                    previous_suppress = list_view._suppress_index_scroll
                    list_view._suppress_index_scroll = True
                    try:
                        await list_view.remove_items(head_drop_indices)
                    finally:
                        list_view._suppress_index_scroll = previous_suppress
                else:
                    await list_view.remove_items(head_drop_indices)

                if not list_view.is_attached:
                    return prev_signatures

                if appended_widgets:
                    await list_view.extend(appended_widgets)
                    if not list_view.is_attached:
                        return prev_signatures

                apply_list_selection(
                    list_view,
                    selected_index,
                    scroll_to_selection=(scroll_anchor is None),
                )
                _restore_scroll_anchor(list_view, scroll_anchor)

            return new_signatures

    # Case 7: 全件差し替えフォールバック（初回ロード、タイムライン・アカウント切替、大幅な並び替え）
    with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
        if current_children:
            await list_view.clear()
            if not list_view.is_attached:
                return prev_signatures

        await list_view.extend([make_widget(target_item) for target_item in items])

        if not list_view.is_attached:
            return prev_signatures

        apply_list_selection(list_view, selected_index, scroll_to_selection=True)

    return new_signatures


# 公開範囲（パブリック以外）ごとのバッジ装飾スタイル
_VISIBILITY_STYLES: dict[Visibility, str] = {
    Visibility.HOME: "bold cyan",
    Visibility.FOLLOWERS: "bold yellow",
    Visibility.SPECIFIED: "bold magenta",
}


def _append_visibility_badge(
    target_text: Text,
    visibility: Visibility,
    translator: Translator,
) -> None:
    """パブリック以外の公開範囲（ホーム・フォロワー限定・ダイレクト）に視認性の高い色バッジを付与する。"""
    badge_style = _VISIBILITY_STYLES.get(visibility)

    if badge_style is None:
        return

    visibility_label = translator.t(f"timeline.vis_badge.{visibility.value}")
    target_text.append(f"[{visibility_label}] ", style=badge_style)


class NoteListItem(ListItem):
    """タイムライン ListView 内の 1 件分のノートをコンパクトに表示する行ウィジェット。"""

    DEFAULT_CSS = NOTE_LIST_ITEM_CSS

    def __init__(self, item: NoteViewItem, translator: Translator) -> None:
        """表示対象のノート ViewItem と Translator を保持して行ウィジェットを初期化する。"""
        super().__init__()
        self.note_id = item.note_id
        self._item = item
        self._translator = translator
        self._label: Optional[Static] = None

    def compose(self) -> ComposeResult:
        """マークアップ無効化した Static ウィジェットを生成してプレビュー本文を表示する。"""
        self._label = Static(self._build_preview_text(), markup=False)
        yield self._label

    def update_item(self, item: NoteViewItem) -> None:
        """保持するノートデータを差し替え、マウント済みであればプレビュー表示を即時更新する。"""
        self._item = item
        self.note_id = item.note_id

        if self._label is not None and self._label.is_mounted:
            self._label.update(self._build_preview_text())

    def _build_preview_text(self) -> Text:
        """ノート一覧行向けの Rich Text プレビュー（バッジ・投稿者・本文抜粋・統計）を組み立てる。"""
        note = self._item
        displayed_note = note.renote if (note.is_pure_renote and note.renote is not None) else note
        preview_text = Text()

        if note.is_pure_renote:
            # 純粋リノートの場合はリノート実行者ヘッダーを 1 行目に表示し、2 行目以降に元ノートを表示する
            _append_visibility_badge(preview_text, note.visibility, self._translator)
            preview_text.append(
                self._translator.t("timeline.renote_by", author=note.author_display_name) + "\n",
                style="bold cyan",
            )
            _append_visibility_badge(preview_text, displayed_note.visibility, self._translator)
        else:
            # 通常ノート・引用・リプライの場合は公開範囲バッジと種別タグを投稿者名の前に並べる
            _append_visibility_badge(preview_text, displayed_note.visibility, self._translator)
            if note.is_quote:
                preview_text.append(
                    self._translator.t("timeline.quote_by", author=note.author_display_name) + " ",
                    style="bold magenta",
                )
            elif note.is_reply:
                preview_text.append(self._translator.t("timeline.reply_tag") + " ", style="bold blue")

        # 投稿者表示名・アカウント ID・属性タグ（CAT / BOT）を組み立てる
        preview_text.append(displayed_note.author_display_name, style="bold")
        preview_text.append(f" {displayed_note.author_acct}", style="dim")

        if displayed_note.is_cat:
            preview_text.append(" [CAT]", style="yellow")
        if displayed_note.is_bot:
            preview_text.append(" [BOT]", style="green")

        preview_text.append("\n")

        if displayed_note.cw:
            # CW が設定されているノートは本文を隠し、警告バナーのみを 1 行で表示する
            preview_text.append(
                self._translator.t("timeline.cw_banner", cw=_one_line(displayed_note.cw, 70)),
                style="bold yellow",
            )
        elif displayed_note.text:
            preview_text.append(_one_line(displayed_note.text, 90))
        elif displayed_note.file_count:
            preview_text.append(
                self._translator.t("timeline.files_count", count=displayed_note.file_count),
                style="italic dim",
            )
        else:
            preview_text.append("(empty)", style="dim")

        if not note.is_pure_renote or note.renote is not None:
            # 表示対象ノート（純粋リノート時は元ノート）のリノート数・返信数・リアクション総数を表示する
            total_reactions = sum(reaction_count for _, reaction_count in displayed_note.reactions)
            preview_text.append(
                f"\nRN:{displayed_note.renote_count}  Re:{displayed_note.replies_count}  ★:{total_reactions}",
                style="dim",
            )

        return preview_text


class NoteDetailPanel(VerticalScroll):
    """選択中の NoteViewItem をツリー構造（引用・返信含む）で全文表示する右側詳細ペイン。"""

    def __init__(self, translator: Translator, *, id: Optional[str] = None) -> None:
        """Translator を保持してノート詳細ペインを初期化する。"""
        super().__init__(id=id)
        self._translator = translator
        self._current_item: Optional[NoteViewItem] = None

    def compose(self) -> ComposeResult:
        """マークアップ無効化した詳細本文用 Static を配置する。"""
        yield Static(
            self._translator.t("timeline.select_prompt"),
            id="note-detail-body",
            markup=False,
        )

    def show_note(self, item: Optional[NoteViewItem], *, force: bool = False) -> None:
        """指定されたノートを詳細ペインへ描画する。同一ノートかつ強制更新でない場合はスキップする。"""
        if not force and item == self._current_item:
            return

        self._current_item = item
        detail_body_widget = self.query_one("#note-detail-body", Static)

        if item is None:
            detail_body_widget.update(self._translator.t("timeline.select_prompt"))
            return

        detail_body_widget.update(self._format_note_tree(item))

    def refresh_translations(self) -> None:
        """言語切替時に現在表示中のノート詳細を新しい言語で再描画する。"""
        self.show_note(self._current_item, force=True)

    def _format_note_tree(self, item: NoteViewItem, *, header_prefix: str = "") -> Text:
        """ノート本体および紐づく引用元・返信先ノートを再帰的に整形して Rich Text を返す。"""
        note = item
        detail_text = Text()

        if header_prefix:
            detail_text.append(header_prefix + "\n", style="bold cyan")

        if note.is_pure_renote:
            # 純粋リノート自体はリアクション・リノート・返信対象にならないため簡潔なヘッダーのみ描画し、
            # 続けて元ノート本体を再帰的に描画する
            detail_text.append(
                self._translator.t("timeline.renote_by", author=note.author_display_name),
                style="bold cyan",
            )
            detail_text.append(f"  {note.author_acct}", style="dim")

            if note.visibility is not Visibility.PUBLIC:
                visibility_label = self._translator.t(f"timeline.vis_badge.{note.visibility.value}")
                detail_text.append(f"  [{visibility_label}]", style="dim")

            if note.created_at:
                detail_text.append(f"  ({note.created_at})", style="dim")

            detail_text.append("\n")

            if note.renote is not None:
                detail_text.append("─" * 40 + "\n", style="dim")
                detail_text.append(self._format_note_tree(note.renote))

            return detail_text

        # 投稿者情報とメタデータ行（ノート ID・公開範囲・日時・フラグ・ロール）を組み立てる
        detail_text.append(note.author_display_name, style="bold")
        detail_text.append(f"  {note.author_acct}\n", style="dim")

        visibility_label = self._translator.t(f"timeline.vis_badge.{note.visibility.value}")
        meta_badges: list[str] = [f"id:{note.note_id}", visibility_label]

        if note.created_at:
            meta_badges.append(note.created_at)
        if note.is_cat:
            meta_badges.append("isCat")
        if note.is_bot:
            meta_badges.append("isBot")
        if note.badge_roles:
            meta_badges.append("roles:[" + ", ".join(note.badge_roles) + "]")

        detail_text.append(" | ".join(meta_badges) + "\n", style="dim")
        detail_text.append("─" * 40 + "\n", style="dim")

        if note.cw:
            # CW 設定時は詳細ペインでも先頭に注意バナーと区切り線を明示してから本文を表示する
            detail_text.append(
                self._translator.t("timeline.cw_banner", cw=note.cw) + "\n",
                style="bold yellow",
            )
            detail_text.append("~" * 40 + "\n", style="yellow")

        if note.text:
            detail_text.append(note.text + "\n\n")
        else:
            detail_text.append("\n")

        if note.file_count:
            detail_text.append(
                self._translator.t("timeline.files_count", count=note.file_count) + "\n",
                style="italic",
            )

        # リノート数・返信数・リアクション総数およびリアクション種別ごとの内訳を描画する
        total_reactions = sum(reaction_count for _, reaction_count in note.reactions)
        detail_text.append(
            self._translator.t(
                "timeline.stats",
                renotes=note.renote_count,
                replies=note.replies_count,
                reactions=total_reactions,
            )
            + "\n",
            style="dim",
        )

        if note.reactions:
            reaction_summary = "  ".join(
                f"{reaction_name}[{reaction_count}]" for reaction_name, reaction_count in note.reactions
            )
            detail_text.append(reaction_summary + "\n", style="cyan")

        if note.renote is not None:
            # 引用リノート先ノートが存在する場合は引用見出し付きで再帰描画する
            detail_text.append("\n")
            detail_text.append(
                self._format_note_tree(
                    note.renote,
                    header_prefix=self._translator.t(
                        "timeline.quote_by", author=note.author_display_name
                    ),
                )
            )

        if note.reply is not None:
            # 返信先ノートが存在する場合は返信見出し付きで再帰描画する
            detail_text.append("\n")
            detail_text.append(
                self._format_note_tree(
                    note.reply,
                    header_prefix=self._translator.t("timeline.reply_tag"),
                )
            )

        return detail_text


def _one_line(raw: str, max_len: int) -> str:
    """改行を含む文字列を 1 行へ圧縮し、最大文字数を超える場合は末尾を `…` で省略する。"""
    compact_text = " ".join(raw.splitlines()).strip()

    if len(compact_text) <= max_len:
        return compact_text

    return compact_text[: max_len - 1] + "…"
