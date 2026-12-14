"""Reusable Textual widgets for rendering timeline note rows and note details."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Sequence
from typing import TypeVar

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import ListItem, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import Visibility
from mist.view.tui.css import NOTE_LIST_ITEM_CSS
from mist.viewmodel.timeline import NoteViewItem

_TItem = TypeVar("_TItem")
_ScrollAnchor = tuple[ListItem, float]


class ScrollNotifyListView(ListView):
    """ListView with near-edge scroll callbacks, silent scroll, and non-jumping index sync."""

    def __init__(
        self,
        *,
        on_near_bottom: Callable[[], None],
        on_near_top: Callable[[], None] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._on_near_bottom = on_near_bottom
        self._on_near_top = on_near_top
        self._suppress_index_scroll = False
        self._suppress_scroll_callbacks = False

    def watch_index(self, old_index: int | None, new_index: int | None) -> None:
        if not self._suppress_index_scroll:
            super().watch_index(old_index, new_index)
            return
        # Update highlight and index state without forcing scroll_to_widget.
        if self._is_valid_index(old_index):
            old_child = self._nodes[old_index]
            if isinstance(old_child, ListItem):
                old_child.highlighted = False
        if (
            new_index is not None
            and self._is_valid_index(new_index)
            and not self._nodes[new_index].disabled
        ):
            new_child = self._nodes[new_index]
            if isinstance(new_child, ListItem):
                new_child.highlighted = True
            self.post_message(self.Highlighted(self, new_child))
        else:
            self.post_message(self.Highlighted(self, None))

    def set_index_without_scroll(self, new_index: int | None) -> None:
        """Update `self.index` silently without auto-scrolling the viewport."""
        prev = self._suppress_index_scroll
        self._suppress_index_scroll = True
        try:
            self.index = new_index
        finally:
            self._suppress_index_scroll = prev

    def scroll_to_silent(self, y: float) -> None:
        """Set vertical scroll position immediately without triggering edge-scroll callbacks."""
        prev = self._suppress_scroll_callbacks
        self._suppress_scroll_callbacks = True
        try:
            self.scroll_to(y=max(0.0, y), animate=False, immediate=True, force=True)
        finally:
            self._suppress_scroll_callbacks = prev

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if self._suppress_scroll_callbacks:
            return
        if new_value > old_value and self.max_scroll_y > 0:
            if self.max_scroll_y - new_value <= 6:
                self._on_near_bottom()
        elif new_value < old_value and self._on_near_top is not None:
            if new_value <= 6:
                self._on_near_top()


def _capture_scroll_anchor(
    list_view: ListView,
    surviving_widgets: Sequence[object],
    *,
    preferred_index: int | None = None,
) -> _ScrollAnchor | None:
    """Capture a visible surviving ListItem and its screen-relative Y offset before DOM edits."""
    if not surviving_widgets or list_view.virtual_size.height <= 0:
        return None
    scroll_y = float(list_view.scroll_y)
    viewport_h = float(list_view.scrollable_content_region.height)
    view_bottom = scroll_y + viewport_h if viewport_h > 0 else scroll_y + 1.0

    # Prefer the currently highlighted widget if it is both surviving and visible on screen.
    all_children = list(list_view.children)
    if preferred_index is not None and 0 <= preferred_index < len(all_children):
        preferred = all_children[preferred_index]
        if isinstance(preferred, ListItem) and preferred in surviving_widgets:
            vr = preferred.virtual_region
            if vr.height > 0 and vr.bottom > scroll_y and vr.y < view_bottom:
                return (preferred, float(vr.y) - scroll_y)

    # Otherwise anchor to the first surviving widget currently visible in the viewport.
    for widget in surviving_widgets:
        if not isinstance(widget, ListItem):
            continue
        vr = widget.virtual_region
        if vr.height > 0 and vr.bottom > scroll_y:
            return (widget, float(vr.y) - scroll_y)
    return None


def _restore_scroll_anchor(list_view: ListView, anchor: _ScrollAnchor | None) -> None:
    """Re-layout synchronously inside batch_update and restore exact screen-relative Y."""
    if anchor is None or not list_view.is_attached:
        return
    widget, desired_screen_y = anchor
    if not widget.is_attached or widget.parent is not list_view:
        return
    screen = list_view.screen
    if hasattr(screen, "_refresh_layout"):
        screen._refresh_layout()
    target_y = max(0.0, float(widget.virtual_region.y) - desired_screen_y)
    if isinstance(list_view, ScrollNotifyListView):
        list_view.scroll_to_silent(target_y)
    else:
        list_view.scroll_to(y=target_y, animate=False, immediate=True, force=True)


def apply_list_selection(
    list_view: ListView,
    selected_index: int | None,
    *,
    ensure_visible: bool = False,
    scroll_to_selection: bool = False,
) -> None:
    """Sync ListView highlight & index without emitting user Highlighted events.

    When `scroll_to_selection` and `ensure_visible` are both False, updates the
    index silently without forcing the viewport to jump back to an off-screen item.
    """
    children = list(list_view.children)
    if selected_index is None or not (0 <= selected_index < len(children)):
        return
    should_scroll = scroll_to_selection or ensure_visible
    with list_view.prevent(ListView.Highlighted):
        for i, child in enumerate(children):
            if isinstance(child, ListItem):
                want = i == selected_index
                if child.highlighted != want:
                    child.highlighted = want
        if list_view.index != selected_index:
            if not should_scroll and isinstance(list_view, ScrollNotifyListView):
                list_view.set_index_without_scroll(selected_index)
            else:
                list_view.index = selected_index
        elif should_scroll:
            target_widget = children[selected_index]
            if target_widget.region:
                list_view.scroll_to_widget(target_widget, animate=False)
            else:
                list_view.call_after_refresh(
                    list_view.scroll_to_widget,
                    target_widget,
                    animate=False,
                )


async def sync_list_view_incremental(
    list_view: ListView,
    items: Sequence[_TItem],
    new_signatures: tuple[tuple[str, Hashable], ...],
    prev_signatures: tuple[tuple[str, Hashable], ...],
    *,
    make_widget: Callable[[_TItem], ListItem],
    selected_index: int | None,
    force_refresh_text: bool = False,
    follow_latest: bool = False,
) -> tuple[tuple[str, Hashable], ...]:
    """Patch a Textual ListView incrementally to eliminate full-list clear flicker.

    Preserves the viewport's exact scroll anchor whenever `follow_latest` is False
    so incoming notes never push the selected note downward or yank the user back
    to an off-screen selection.
    """
    if not list_view.is_attached:
        return prev_signatures

    children = list(list_view.children)
    old_ids = [sig[0] for sig in prev_signatures]
    new_ids = [sig[0] for sig in new_signatures]
    dom_aligned = len(children) == len(old_ids)
    prev_index = list_view.index

    # Case 1: Empty target list
    if not items:
        if children:
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                await list_view.clear()
        return ()

    # Case 2: Identical IDs in identical order -> pure in-place Static update (zero mount/unmount)
    if dom_aligned and new_ids == old_ids:
        if force_refresh_text or new_signatures != prev_signatures:
            with list_view.app.batch_update():
                for i, child in enumerate(children):
                    if force_refresh_text or new_signatures[i] != prev_signatures[i]:
                        child.update_item(items[i])  # type: ignore[attr-defined]
        apply_list_selection(list_view, selected_index, scroll_to_selection=False)
        return new_signatures

    # Case 3: Head prepend (e.g. live streaming arrivals at index 0)
    if (
        dom_aligned
        and len(old_ids) > 0
        and len(new_ids) > len(old_ids)
        and new_ids[len(new_ids) - len(old_ids) :] == old_ids
    ):
        k = len(new_ids) - len(old_ids)
        new_widgets = [make_widget(item) for item in items[:k]]
        anchor = (
            None
            if follow_latest
            else _capture_scroll_anchor(list_view, children, preferred_index=prev_index)
        )
        with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
            for j, child in enumerate(children):
                if force_refresh_text or new_signatures[k + j] != prev_signatures[j]:
                    child.update_item(items[k + j])  # type: ignore[attr-defined]
            await list_view.insert(0, new_widgets)
            if not list_view.is_attached:
                return prev_signatures
            apply_list_selection(
                list_view,
                selected_index,
                scroll_to_selection=follow_latest,
            )
            if follow_latest:
                if isinstance(list_view, ScrollNotifyListView):
                    list_view.scroll_to_silent(0.0)
                else:
                    list_view.scroll_to(y=0.0, animate=False, immediate=True)
            else:
                _restore_scroll_anchor(list_view, anchor)
        return new_signatures

    # Case 4: Tail append (e.g. infinite scroll / load_more)
    if (
        dom_aligned
        and len(old_ids) > 0
        and len(new_ids) > len(old_ids)
        and new_ids[: len(old_ids)] == old_ids
    ):
        old_len = len(old_ids)
        tail_widgets = [make_widget(item) for item in items[old_len:]]
        with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
            for i, child in enumerate(children):
                if force_refresh_text or new_signatures[i] != prev_signatures[i]:
                    child.update_item(items[i])  # type: ignore[attr-defined]
            await list_view.extend(tail_widgets)
            if not list_view.is_attached:
                return prev_signatures
            apply_list_selection(list_view, selected_index, scroll_to_selection=False)
        return new_signatures

    # Case 5: Ordered subsequence deletion (e.g. streaming note deletion or filter narrowing)
    if dom_aligned and 0 < len(new_ids) < len(old_ids):
        removed_indices: list[int] = []
        kept_pairs: list[tuple[int, int]] = []
        j = 0
        for i, oid in enumerate(old_ids):
            if j < len(new_ids) and oid == new_ids[j]:
                kept_pairs.append((i, j))
                j += 1
            else:
                removed_indices.append(i)
        if j == len(new_ids):
            surviving = [children[old_i] for old_i, _ in kept_pairs]
            anchor = (
                None
                if follow_latest
                else _capture_scroll_anchor(list_view, surviving, preferred_index=prev_index)
            )
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for old_i, new_j in kept_pairs:
                    if force_refresh_text or new_signatures[new_j] != prev_signatures[old_i]:
                        children[old_i].update_item(items[new_j])  # type: ignore[attr-defined]
                if isinstance(list_view, ScrollNotifyListView):
                    prev_sup = list_view._suppress_index_scroll
                    list_view._suppress_index_scroll = True
                    try:
                        await list_view.remove_items(removed_indices)
                    finally:
                        list_view._suppress_index_scroll = prev_sup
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
                    _restore_scroll_anchor(list_view, anchor)
            return new_signatures

    # Case 6a: Upward sliding window (head prepend + tail trim, e.g. streaming at 100-item cap / load_newer)
    if dom_aligned and old_ids and old_ids[0] in new_ids:
        head_add = new_ids.index(old_ids[0])
        overlap_len = len(new_ids) - head_add
        if 0 < head_add < len(new_ids) and overlap_len <= len(old_ids) and new_ids[head_add:] == old_ids[:overlap_len]:
            tail_drop_indices = list(range(overlap_len, len(old_ids)))
            new_widgets = [make_widget(item) for item in items[:head_add]]
            surviving = children[:overlap_len]
            anchor = (
                None
                if follow_latest
                else _capture_scroll_anchor(list_view, surviving, preferred_index=prev_index)
            )
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for idx in range(overlap_len):
                    if force_refresh_text or new_signatures[head_add + idx] != prev_signatures[idx]:
                        children[idx].update_item(items[head_add + idx])  # type: ignore[attr-defined]
                if tail_drop_indices:
                    if isinstance(list_view, ScrollNotifyListView):
                        prev_sup = list_view._suppress_index_scroll
                        list_view._suppress_index_scroll = True
                        try:
                            await list_view.remove_items(tail_drop_indices)
                        finally:
                            list_view._suppress_index_scroll = prev_sup
                    else:
                        await list_view.remove_items(tail_drop_indices)
                    if not list_view.is_attached:
                        return prev_signatures
                await list_view.insert(0, new_widgets)
                if not list_view.is_attached:
                    return prev_signatures
                apply_list_selection(
                    list_view,
                    selected_index,
                    scroll_to_selection=follow_latest,
                )
                if follow_latest:
                    if isinstance(list_view, ScrollNotifyListView):
                        list_view.scroll_to_silent(0.0)
                    else:
                        list_view.scroll_to(y=0.0, animate=False, immediate=True)
                else:
                    _restore_scroll_anchor(list_view, anchor)
            return new_signatures

    # Case 6b: Downward sliding window (head trim + tail append, e.g. load_more past 100-item cap)
    if dom_aligned and new_ids and new_ids[0] in old_ids:
        head_drop = old_ids.index(new_ids[0])
        overlap_len = len(old_ids) - head_drop
        if 0 < head_drop < len(old_ids) and overlap_len <= len(new_ids) and old_ids[head_drop:] == new_ids[:overlap_len]:
            head_drop_indices = list(range(head_drop))
            tail_widgets = [make_widget(item) for item in items[overlap_len:]]
            surviving = children[head_drop:]
            anchor = _capture_scroll_anchor(list_view, surviving, preferred_index=prev_index)
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for idx in range(overlap_len):
                    if force_refresh_text or new_signatures[idx] != prev_signatures[head_drop + idx]:
                        children[head_drop + idx].update_item(items[idx])  # type: ignore[attr-defined]
                if isinstance(list_view, ScrollNotifyListView):
                    prev_sup = list_view._suppress_index_scroll
                    list_view._suppress_index_scroll = True
                    try:
                        await list_view.remove_items(head_drop_indices)
                    finally:
                        list_view._suppress_index_scroll = prev_sup
                else:
                    await list_view.remove_items(head_drop_indices)
                if not list_view.is_attached:
                    return prev_signatures
                if tail_widgets:
                    await list_view.extend(tail_widgets)
                    if not list_view.is_attached:
                        return prev_signatures
                apply_list_selection(
                    list_view,
                    selected_index,
                    scroll_to_selection=(anchor is None),
                )
                _restore_scroll_anchor(list_view, anchor)
            return new_signatures

    # Case 7: Full replacement fallback (initial load, timeline/account switch, disjoint reorder)
    with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
        if children:
            await list_view.clear()
            if not list_view.is_attached:
                return prev_signatures
        await list_view.extend([make_widget(item) for item in items])
        if not list_view.is_attached:
            return prev_signatures
        apply_list_selection(list_view, selected_index, scroll_to_selection=True)
    return new_signatures

_VISIBILITY_STYLES: dict[Visibility, str] = {
    Visibility.HOME: "bold cyan",
    Visibility.FOLLOWERS: "bold yellow",
    Visibility.SPECIFIED: "bold magenta",
}


def _append_visibility_badge(
    out: Text,
    visibility: Visibility,
    translator: Translator,
) -> None:
    """Append a prominent color badge for non-public visibilities (home/followers/specified)."""
    style = _VISIBILITY_STYLES.get(visibility)
    if style is None:
        return
    label = translator.t(f"timeline.vis_badge.{visibility.value}")
    out.append(f"[{label}] ", style=style)


class NoteListItem(ListItem):
    """Single compact row representing a note in the timeline ListView."""

    DEFAULT_CSS = NOTE_LIST_ITEM_CSS

    def __init__(self, item: NoteViewItem, translator: Translator) -> None:
        super().__init__()
        self.note_id = item.note_id
        self._item = item
        self._translator = translator
        self._label: Static | None = None

    def compose(self) -> ComposeResult:
        self._label = Static(self._build_preview_text(), markup=False)
        yield self._label

    def update_item(self, item: NoteViewItem) -> None:
        self._item = item
        self.note_id = item.note_id
        if self._label is not None and self._label.is_mounted:
            self._label.update(self._build_preview_text())

    def _build_preview_text(self) -> Text:
        item = self._item
        target = item.renote if (item.is_pure_renote and item.renote is not None) else item
        text = Text()

        if item.is_pure_renote:
            _append_visibility_badge(text, item.visibility, self._translator)
            text.append(
                self._translator.t("timeline.renote_by", author=item.author_display_name) + "\n",
                style="bold cyan",
            )
            _append_visibility_badge(text, target.visibility, self._translator)
        else:
            _append_visibility_badge(text, target.visibility, self._translator)
            if item.is_quote:
                text.append(
                    self._translator.t("timeline.quote_by", author=item.author_display_name) + " ",
                    style="bold magenta",
                )
            elif item.is_reply:
                text.append(self._translator.t("timeline.reply_tag") + " ", style="bold blue")

        text.append(target.author_display_name, style="bold")
        text.append(f" {target.author_acct}", style="dim")
        if target.is_cat:
            text.append(" [CAT]", style="yellow")
        if target.is_bot:
            text.append(" [BOT]", style="green")
        text.append("\n")

        if target.cw:
            text.append(
                self._translator.t("timeline.cw_banner", cw=_one_line(target.cw, 70)),
                style="bold yellow",
            )
        elif target.text:
            text.append(_one_line(target.text, 90))
        elif target.file_count:
            text.append(
                self._translator.t("timeline.files_count", count=target.file_count),
                style="italic dim",
            )
        else:
            text.append("(empty)", style="dim")

        # Show stats for the displayed target note (for pure renotes, the renoted original note).
        if not item.is_pure_renote or item.renote is not None:
            total_reactions = sum(count for _, count in target.reactions)
            text.append(
                f"\nRN:{target.renote_count}  Re:{target.replies_count}  ★:{total_reactions}",
                style="dim",
            )
        return text


class NoteDetailPanel(VerticalScroll):
    """Right-hand detail pane displaying the currently selected NoteViewItem."""

    def __init__(self, translator: Translator, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._translator = translator
        self._current_item: NoteViewItem | None = None

    def compose(self) -> ComposeResult:
        yield Static(
            self._translator.t("timeline.select_prompt"),
            id="note-detail-body",
            markup=False,
        )

    def show_note(self, item: NoteViewItem | None, *, force: bool = False) -> None:
        if not force and item == self._current_item:
            return
        self._current_item = item
        body_widget = self.query_one("#note-detail-body", Static)
        if item is None:
            body_widget.update(self._translator.t("timeline.select_prompt"))
            return
        body_widget.update(self._format_note_tree(item))

    def refresh_translations(self) -> None:
        self.show_note(self._current_item, force=True)

    def _format_note_tree(self, item: NoteViewItem, *, header_prefix: str = "") -> Text:
        out = Text()
        if header_prefix:
            out.append(header_prefix + "\n", style="bold cyan")

        # Pure renotes cannot be reacted/renoted/replied to directly; show a concise
        # renote header without stats and render the original note below.
        if item.is_pure_renote:
            out.append(
                self._translator.t("timeline.renote_by", author=item.author_display_name),
                style="bold cyan",
            )
            out.append(f"  {item.author_acct}", style="dim")
            if item.visibility is not Visibility.PUBLIC:
                vis_label = self._translator.t(f"timeline.vis_badge.{item.visibility.value}")
                out.append(f"  [{vis_label}]", style="dim")
            if item.created_at:
                out.append(f"  ({item.created_at})", style="dim")
            out.append("\n")
            if item.renote is not None:
                out.append("─" * 40 + "\n", style="dim")
                out.append(self._format_note_tree(item.renote))
            return out

        out.append(item.author_display_name, style="bold")
        out.append(f"  {item.author_acct}\n", style="dim")

        vis_label = self._translator.t(f"timeline.vis_badge.{item.visibility.value}")
        meta_badges: list[str] = [f"id:{item.note_id}", vis_label]
        if item.created_at:
            meta_badges.append(item.created_at)
        if item.is_cat:
            meta_badges.append("isCat")
        if item.is_bot:
            meta_badges.append("isBot")
        if item.badge_roles:
            meta_badges.append("roles:[" + ", ".join(item.badge_roles) + "]")
        out.append(" | ".join(meta_badges) + "\n", style="dim")
        out.append("─" * 40 + "\n", style="dim")

        if item.cw:
            out.append(
                self._translator.t("timeline.cw_banner", cw=item.cw) + "\n",
                style="bold yellow",
            )
            out.append("~" * 40 + "\n", style="yellow")

        if item.text:
            out.append(item.text + "\n\n")
        else:
            out.append("\n")

        if item.file_count:
            out.append(
                self._translator.t("timeline.files_count", count=item.file_count) + "\n",
                style="italic",
            )

        total_reactions = sum(count for _, count in item.reactions)
        out.append(
            self._translator.t(
                "timeline.stats",
                renotes=item.renote_count,
                replies=item.replies_count,
                reactions=total_reactions,
            )
            + "\n",
            style="dim",
        )
        if item.reactions:
            reaction_line = "  ".join(f"{name}[{count}]" for name, count in item.reactions)
            out.append(reaction_line + "\n", style="cyan")

        if item.renote is not None:
            out.append("\n")
            out.append(
                self._format_note_tree(
                    item.renote,
                    header_prefix=self._translator.t(
                        "timeline.quote_by", author=item.author_display_name
                    ),
                )
            )

        if item.reply is not None:
            out.append("\n")
            out.append(
                self._format_note_tree(
                    item.reply,
                    header_prefix=self._translator.t("timeline.reply_tag"),
                )
            )

        return out


def _one_line(raw: str, max_len: int) -> str:
    compact = " ".join(raw.splitlines()).strip()
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 1] + "…"
