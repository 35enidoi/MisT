"""Reusable Textual widgets for rendering timeline note rows and note details."""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import ListItem, ListView, Static

from mist.i18n.translator import Translator
from mist.model.domain import Visibility
from mist.view.tui.css import NOTE_LIST_ITEM_CSS
from mist.viewmodel.timeline import NoteViewItem


class ScrollNotifyListView(ListView):
    """ListView that notifies its owner when scrolled near the bottom."""

    def __init__(
        self,
        *,
        on_near_bottom: Callable[[], None],
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._on_near_bottom = on_near_bottom

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if new_value > old_value and self.max_scroll_y > 0:
            if self.max_scroll_y - new_value <= 6:
                self._on_near_bottom()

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

    def compose(self) -> ComposeResult:
        yield Static(self._build_preview_text(), markup=False)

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

    def show_note(self, item: NoteViewItem | None) -> None:
        self._current_item = item
        body_widget = self.query_one("#note-detail-body", Static)
        if item is None:
            body_widget.update(self._translator.t("timeline.select_prompt"))
            return
        body_widget.update(self._format_note_tree(item))

    def refresh_translations(self) -> None:
        self.show_note(self._current_item)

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
