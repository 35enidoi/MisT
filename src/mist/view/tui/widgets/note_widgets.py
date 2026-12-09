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


def apply_list_selection(
    list_view: ListView,
    selected_index: int | None,
    *,
    ensure_visible: bool = False,
) -> None:
    """Sync ListView highlight & index without emitting user Highlighted events."""
    children = list(list_view.children)
    if selected_index is None or not (0 <= selected_index < len(children)):
        return
    with list_view.prevent(ListView.Highlighted):
        for i, child in enumerate(children):
            if isinstance(child, ListItem):
                want = i == selected_index
                if child.highlighted != want:
                    child.highlighted = want
        if list_view.index != selected_index:
            list_view.index = selected_index
        elif ensure_visible:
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
) -> tuple[tuple[str, Hashable], ...]:
    """Patch a Textual ListView incrementally to eliminate full-list clear flicker.

    Handles in-place updates, head prepends, tail appends, subsequence deletions,
    and sliding-window refreshes without clearing unchanged DOM nodes.
    """
    if not list_view.is_attached:
        return prev_signatures

    children = list(list_view.children)
    old_ids = [sig[0] for sig in prev_signatures]
    new_ids = [sig[0] for sig in new_signatures]
    dom_aligned = len(children) == len(old_ids)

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
        apply_list_selection(list_view, selected_index, ensure_visible=False)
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
        with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
            for j, child in enumerate(children):
                if force_refresh_text or new_signatures[k + j] != prev_signatures[j]:
                    child.update_item(items[k + j])  # type: ignore[attr-defined]
            await list_view.insert(0, new_widgets)
            if not list_view.is_attached:
                return prev_signatures
            apply_list_selection(list_view, selected_index, ensure_visible=(selected_index == 0))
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
            apply_list_selection(list_view, selected_index, ensure_visible=False)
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
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for old_i, new_j in kept_pairs:
                    if force_refresh_text or new_signatures[new_j] != prev_signatures[old_i]:
                        children[old_i].update_item(items[new_j])  # type: ignore[attr-defined]
                await list_view.remove_items(removed_indices)
                if not list_view.is_attached:
                    return prev_signatures
                apply_list_selection(list_view, selected_index, ensure_visible=False)
            return new_signatures

    # Case 6a: Upward sliding window (head prepend + tail trim, e.g. streaming at 100-item cap / load_newer)
    if dom_aligned and old_ids and old_ids[0] in new_ids:
        head_add = new_ids.index(old_ids[0])
        overlap_len = len(new_ids) - head_add
        if 0 < head_add < len(new_ids) and overlap_len <= len(old_ids) and new_ids[head_add:] == old_ids[:overlap_len]:
            tail_drop_indices = list(range(overlap_len, len(old_ids)))
            new_widgets = [make_widget(item) for item in items[:head_add]]
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for idx in range(overlap_len):
                    if force_refresh_text or new_signatures[head_add + idx] != prev_signatures[idx]:
                        children[idx].update_item(items[head_add + idx])  # type: ignore[attr-defined]
                if tail_drop_indices:
                    await list_view.remove_items(tail_drop_indices)
                    if not list_view.is_attached:
                        return prev_signatures
                await list_view.insert(0, new_widgets)
                if not list_view.is_attached:
                    return prev_signatures
                apply_list_selection(list_view, selected_index, ensure_visible=(selected_index == 0))
            return new_signatures

    # Case 6b: Downward sliding window (head trim + tail append, e.g. load_more past 100-item cap)
    if dom_aligned and new_ids and new_ids[0] in old_ids:
        head_drop = old_ids.index(new_ids[0])
        overlap_len = len(old_ids) - head_drop
        if 0 < head_drop < len(old_ids) and overlap_len <= len(new_ids) and old_ids[head_drop:] == new_ids[:overlap_len]:
            head_drop_indices = list(range(head_drop))
            tail_widgets = [make_widget(item) for item in items[overlap_len:]]
            with list_view.app.batch_update(), list_view.prevent(ListView.Highlighted):
                for idx in range(overlap_len):
                    if force_refresh_text or new_signatures[idx] != prev_signatures[head_drop + idx]:
                        children[head_drop + idx].update_item(items[idx])  # type: ignore[attr-defined]
                await list_view.remove_items(head_drop_indices)
                if not list_view.is_attached:
                    return prev_signatures
                if tail_widgets:
                    await list_view.extend(tail_widgets)
                    if not list_view.is_attached:
                        return prev_signatures
                apply_list_selection(list_view, selected_index, ensure_visible=True)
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
        apply_list_selection(list_view, selected_index, ensure_visible=True)
    return new_signatures


class ScrollNotifyListView(ListView):
    """ListView that notifies its owner when scrolled near the bottom or top."""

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

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if new_value > old_value and self.max_scroll_y > 0:
            if self.max_scroll_y - new_value <= 6:
                self._on_near_bottom()
        elif new_value < old_value and self._on_near_top is not None:
            if new_value <= 6:
                self._on_near_top()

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
